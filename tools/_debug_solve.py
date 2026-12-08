import json
import math
import sys

sys.path.insert(0, r"F:\agent_code\deepseek\北通鲲鹏20体感适配")
from betop_dsu import Bridge  # noqa: E402

rows = json.load(open(r"C:\Users\Public\axis_fit.json", encoding="utf-8"))
data = [(r["t"], *r["a"], *r["g"]) for r in rows]
pts = []
for r in data:
    _, ax, ay, az, gx, gy, gz = r
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if 3000 < n < 4500:
        pts.append((r[0], (ax / n, ay / n, az / n), (gx, gy, gz)))
print("pts", len(pts))
gs = []
for i in range(len(pts)):
    lo, hi = max(0, i - 2), min(len(pts), i + 3)
    sx = sum(p[1][0] for p in pts[lo:hi])
    sy = sum(p[1][1] for p in pts[lo:hi])
    sz = sum(p[1][2] for p in pts[lo:hi])
    n = math.sqrt(sx * sx + sy * sy + sz * sz) or 1
    gs.append((sx / n, sy / n, sz / n))
eqs = []
for i in range(3, len(pts) - 3):
    dt = pts[i + 3][0] - pts[i - 3][0]
    if dt <= 0:
        continue
    w = pts[i][2]
    if math.sqrt(sum(x * x for x in w)) > 15000:
        continue
    g = gs[i]
    dg = tuple((gs[i + 3][j] - gs[i - 3][j]) / dt for j in range(3))
    G = ((0, -g[2], g[1]), (g[2], 0, -g[0]), (-g[1], g[0], 0))
    eqs.append((G, w, dg))
print("eqs", len(eqs))
print("dg mean", [round(sum(e[2][j] for e in eqs) / len(eqs), 4) for j in range(3)])
print("result", Bridge._solve_gyro_scale(data))
