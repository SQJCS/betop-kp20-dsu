import json
import math
import sys

rows = json.load(open(r"C:\Users\Public\axis_fit.json", encoding="utf-8"))
pts = []
for r in rows:
    ax, ay, az, gx, gy, gz = r["a"] + r["g"]
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if 3000 < n < 4500:
        pts.append((r["t"], (ax / n, ay / n, az / n), (gx, gy, gz)))
gs = []
for i in range(len(pts)):
    lo, hi = max(0, i - 2), min(len(pts), i + 3)
    s = [sum(p[1][j] for p in pts[lo:hi]) for j in range(3)]
    n = math.sqrt(sum(x * x for x in s)) or 1
    gs.append(tuple(x / n for x in s))
num = den = 0.0
for i in range(3, len(pts) - 3):
    dt = pts[i + 3][0] - pts[i - 3][0]
    if dt <= 0:
        continue
    g = gs[i]
    w = pts[i][2]
    dg = [(gs[i + 3][j] - gs[i - 3][j]) / dt for j in range(3)]
    gw = (g[1] * w[2] - g[2] * w[1], g[2] * w[0] - g[0] * w[2], g[0] * w[1] - g[1] * w[0])
    num += sum(gw[j] * dg[j] for j in range(3))
    den += sum(x * x for x in gw)
print("线性 s =", num / den, "-> 满量程", num / den * 32767)
