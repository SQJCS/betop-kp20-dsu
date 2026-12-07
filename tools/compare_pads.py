# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""对比两只 Switch 手柄的体感数据：采样率、重复采样、角速度幅度、累计转角。

同时抓取所有 0x30 手柄，按屏幕提示分别做同一组动作，最后输出对比表。
用法: python tools/compare_pads.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, decode, find_hid_entries  # noqa: E402

RAW_TO_DPS = 2000.0 / 32767.0
PHASES = [
    ("两只手柄都放桌上，静止", 3.0, None),
    ("现在用【鲲鹏20】做：左右各转一次，重复 4 遍（另一只别碰）", 8.0, 0),
    ("停，两只都放回桌面", 3.0, None),
    ("现在用【莱仕达】做：同样的动作，重复 4 遍（另一只别碰）", 8.0, 1),
]


def open_pads():
    pads = []
    for path, _ids in find_hid_entries():
        low = path.lower()
        if "057e" not in low or "2009" not in low:
            continue
        try:
            dev = HidDevice(path)
        except OSError:
            continue
        ok = False
        end = time.perf_counter() + 0.5
        while time.perf_counter() < end:
            try:
                r = dev.read(80)
            except OSError:
                break
            if r and len(r) >= 49 and r[0] == 0x30:
                ok = True
                break
        if ok:
            pads.append(dev)
        else:
            dev.close()
    return pads


def record(dev, stop, out):
    while not stop.is_set():
        try:
            r = dev.read(60)
        except OSError:
            time.sleep(0.02)
            continue
        if not r:
            continue
        d = decode(r)
        if not d:
            continue
        imu = d["imu"]
        dup = 1 if imu[0] == imu[1] == imu[2] else 0
        gx, gy, gz = imu[0][3], imu[0][4], imu[0][5]
        out.append((time.perf_counter(), gx, gy, gz, dup))


def stats(samples, t0, t1):
    rows = [s for s in samples if t0 <= s[0] <= t1]
    if not rows:
        return None
    dur = max(1e-9, rows[-1][0] - rows[0][0])
    dps = [((s[1] ** 2 + s[2] ** 2 + s[3] ** 2) ** 0.5) * RAW_TO_DPS
           for s in rows]
    active = [d for d in dps if d > 5.0]
    angle = 0.0
    for i in range(1, len(rows)):
        dt = rows[i][0] - rows[i - 1][0]
        if dt < 0.2:
            angle += dps[i] * dt
    return {
        "frames": len(rows),
        "rate": len(rows) / dur,
        "dup": sum(s[4] for s in rows) / len(rows) * 100,
        "peak": max(dps),
        "mean_active": (sum(active) / len(active)) if active else 0.0,
        "angle": angle,
        "dur": dur,
    }


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    pads = open_pads()
    if len(pads) < 2:
        print(f"只找到 {len(pads)} 只 Switch 手柄，需要两只同时连接。")
        print("（鲲鹏20 用 NS 接收器，莱仕达走蓝牙，都连上再运行。）")
        return 1
    names = [p.product or f"手柄{i}" for i, p in enumerate(pads)]
    print("发现手柄：")
    for i, n in enumerate(names):
        print(f"  [{i}] {n}")

    stop = threading.Event()
    data = [[] for _ in pads]
    threads = []
    for i, dev in enumerate(pads):
        th = threading.Thread(target=record, args=(dev, stop, data[i]), daemon=True)
        th.start()
        threads.append(th)

    marks = []
    for title, secs, target in PHASES:
        print(f"\n>>> {title}")
        for k in range(3, 0, -1):
            print(f"    {k}…", end="", flush=True)
            time.sleep(0.6)
        print(" 开始")
        start = time.perf_counter()
        time.sleep(secs)
        marks.append((title, start, time.perf_counter(), target))

    stop.set()
    time.sleep(0.2)
    for dev in pads:
        dev.close()

    results = {}
    for title, a, b, target in marks:
        if target is None:
            continue
        s = stats(data[target], a, b)
        results[target] = (title, s)

    lines = ["两只手柄体感对比（同一组左右转动作）", ""]
    heads = ["指标"] + [names[i] for i in sorted(results)]
    rows = [("采样帧数", "frames", "{:.0f}"),
            ("采样率 Hz", "rate", "{:.1f}"),
            ("3 组重复占比", "dup", "{:.0f}%"),
            ("角速度峰值 °/s", "peak", "{:.0f}"),
            ("动作段平均 °/s", "mean_active", "{:.0f}"),
            ("累计转角 °", "angle", "{:.0f}")]
    lines.append("\t".join(heads))
    for label, key, fmt in rows:
        cells = [label]
        for i in sorted(results):
            s = results[i][1]
            cells.append(fmt.format(s[key]) if s else "-")
        lines.append("\t".join(cells))
    text = "\n".join(lines)
    print("\n" + "=" * 60)
    print(text)
    print("=" * 60)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "compare_result.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n已写入 compare_result.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
