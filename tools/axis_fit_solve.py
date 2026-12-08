# -*- coding: utf-8 -*-
"""轴矩阵标定 - 旋转优化版（Gauss-Newton，参数：旋转向量 + 尺度）。"""
import json
import sys

import numpy as np

IN = r"C:\Users\Public\axis_fit.json"
OUT = r"C:\Users\Public\axis_matrix.json"


def rotmat(rv):
    th = np.linalg.norm(rv)
    if th < 1e-9:
        return np.eye(3)
    k = rv / th
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(th) * K + (1 - np.cos(th)) * (K @ K)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    rows = json.load(open(IN, encoding="utf-8"))
    t = np.array([r["t"] for r in rows])
    a = np.array([r["a"] for r in rows], dtype=float)
    w = np.array([r["g"] for r in rows], dtype=float)
    an = np.linalg.norm(a, axis=1)
    ok = an > 3000
    a, w, t = a[ok], w[ok], t[ok]
    g = a / np.linalg.norm(a, axis=1, keepdims=True)
    # 5 点滑动平均，压掉加速度噪声
    k = np.ones(5) / 5
    g = np.stack([np.convolve(g[:, j], k, mode='same') for j in range(3)], axis=1)
    g = g / np.linalg.norm(g, axis=1, keepdims=True)

    G, W, B = [], [], []
    for i in range(3, len(g) - 3):
        dt = t[i + 3] - t[i - 3]
        if np.linalg.norm(w[i]) > 15000:
            continue
        if dt <= 0:
            continue
        dg = (g[i + 3] - g[i - 3]) / dt
        gx = np.array([[0, -g[i][2], g[i][1]],
                       [g[i][2], 0, -g[i][0]],
                       [-g[i][1], g[i][0], 0]])
        G.append(gx)
        W.append(w[i])
        B.append(dg)
    G = np.array(G); W = np.array(W); B = np.array(B)
    print("方程数:", len(B))

    def residual(p):
        R = rotmat(p[:3]) * p[3]
        pred = np.einsum("nij,nj->ni", G, W @ R.T)
        return (pred - B).reshape(-1)

    p = np.array([0.0, 0.0, 0.0, 0.001])
    for it in range(30):
        r = residual(p)
        J = np.zeros((len(r), 4))
        for k in range(4):
            dp = np.zeros(4)
            dp[k] = 1e-6 if k < 3 else 1e-7
            J[:, k] = (residual(p + dp) - r) / dp[k]
        step = np.linalg.lstsq(J, -r, rcond=None)[0]
        p = p + step * 0.5
        if np.linalg.norm(step) < 1e-9:
            break

    r = residual(p)
    R = rotmat(p[:3])
    pred = np.einsum("nij,nj->ni", G, W @ (R * p[3]).T)
    rel = np.linalg.norm(pred - B) / (np.linalg.norm(B) or 1)
    ang = np.degrees(np.linalg.norm(p[:3]))
    print("迭代:", it + 1, " 旋转角: %.2f°" % ang, " 尺度: %.6f" % p[3])
    print("相对残差: %.3f" % rel)
    print("矩阵 R =")
    for row in R:
        print("  [%+8.4f %+8.4f %+8.4f]" % tuple(row))
    json.dump({"R": R.tolist(), "scale": float(p[3]), "residual": float(rel)},
              open(OUT, "w", encoding="utf-8"), indent=2)
    print("已保存 ->", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
