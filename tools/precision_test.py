# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""同时测量多只 Switch 手柄的体感精细度。

指标：
  - 有效更新率（数值真正变化的次数/秒）
  - 重复采样占比
  - 静止噪声（陀螺仪模长的标准差）
  - 量化步长（相邻非零变化的中位数）
  - 采样间隔抖动

用法: python tools/precision_test.py [秒数]
测试期间请把手柄平放在桌上不要动（测静止噪声），
最后 3 秒再缓慢平移/转动，观察小信号响应。
"""
import os
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, decode, find_hid_entries  # noqa: E402

RAW_TO_DPS = 2000.0 / 32767.0


def open_pads():
    pads = []
    for path, ids in find_hid_entries():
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
        d = decode(r) if r else None
        if not d:
            continue
        g = d["imu"][0]
        out.append((time.perf_counter(),
                    (g[3] ** 2 + g[4] ** 2 + g[5] ** 2) ** 0.5 * RAW_TO_DPS))


def analyze(rows):
    if len(rows) < 3:
        return None
    dur = rows[-1][0] - rows[0][0]
    changes, steps, last = 0, [], None
    for _t, v in rows:
        if last is not None and abs(v - last) > 1e-9:
            changes += 1
            steps.append(abs(v - last))
        last = v
    vals = [v for _t, v in rows]
    gaps = [rows[i][0] - rows[i - 1][0] for i in range(1, len(rows))]
    gaps = [g for g in gaps if g < 0.2]
    return {
        "frames": len(rows),
        "rate": len(rows) / dur,
        "unique_rate": changes / dur,
        "dup": (1 - changes / max(1, len(rows) - 1)) * 100,
        "noise": statistics.pstdev(vals) if len(vals) > 2 else 0.0,
        "step": statistics.median(steps) if steps else 0.0,
        "jitter": statistics.pstdev(gaps) * 1000 if len(gaps) > 2 else 0.0,
    }


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 6.0
    pads = open_pads()
    if not pads:
        print("没找到 Switch 手柄")
        return 1
    print(f"发现 {len(pads)} 只手柄，采集 {secs:.0f} 秒（请保持静止）…")
    stop = threading.Event()
    data = [[] for _ in pads]
    threads = []
    for i, dev in enumerate(pads):
        th = threading.Thread(target=record, args=(dev, stop, data[i]), daemon=True)
        th.start()
        threads.append(th)
    for k in (3, 2, 1):
        print(f"  {k}…", end="", flush=True)
        time.sleep(0.6)
    print(" 开始")
    time.sleep(secs)
    stop.set()
    time.sleep(0.2)
    for dev in pads:
        dev.close()

    lines = []
    for dev, rows in zip(pads, data):
        res = analyze(rows)
        name = dev.product or "?"
        if not res:
            lines.append(f"{name}: 数据不足")
            continue
        lines.append(f"{name}")
        lines.append(f"  采样率      {res['rate']:.1f} Hz")
        lines.append(f"  有效更新率  {res['unique_rate']:.1f} Hz")
        lines.append(f"  重复采样    {res['dup']:.0f}%")
        lines.append(f"  静止噪声    {res['noise']:.3f} °/s (σ)")
        lines.append(f"  量化步长    {res['step']:.3f} °/s")
        lines.append(f"  间隔抖动    {res['jitter']:.2f} ms")
    text = "\n".join(lines)
    print("\n" + text)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "precision_result.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n已写入 precision_result.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
