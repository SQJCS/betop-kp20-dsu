# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""检测俯仰方向是否对称：统计正/负方向角速度的峰值与均值。

用法: python tools/pitch_check.py [秒数]
提示出现后，用手柄做上下对称的甩动（上、下幅度尽量一致）。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, decode, find_hid_entries, read_cfg  # noqa: E402

RAW_TO_DPS = 2000.0 / 32767.0


def find_pad():
    for path, ids in find_hid_entries():
        low = path.lower()
        if "057e" not in low or "2009" not in low:
            continue
        try:
            dev = HidDevice(path)
        except OSError:
            continue
        end = time.perf_counter() + 0.5
        ok = False
        while time.perf_counter() < end:
            try:
                r = dev.read(80)
            except OSError:
                break
            if r and len(r) >= 49 and r[0] == 0x30:
                ok = True
                break
        if ok:
            return dev, ids, dev.product
        dev.close()
    return None, "", ""


def load_profile(ids, product):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = read_cfg(os.path.join(root, "betop_config.json"))
    d = os.path.join(root, "profiles")
    if os.path.isdir(d):
        for name in os.listdir(d):
            if not name.endswith(".json"):
                continue
            cfg = read_cfg(os.path.join(d, name))
            if cfg.get("_device") and str(cfg["_device"]).lower() in ids.lower():
                base.update(cfg)
                break
    return base


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    dev, ids, product = find_pad()
    if dev is None:
        print("没找到 Switch 手柄")
        return 1
    cfg = load_profile(ids, product)
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 8.0
    print(f"手柄: {product or ids}")
    print(f"开始 {secs:.0f} 秒采集，请做上下对称甩动…")
    for k in (3, 2, 1):
        print(f"  {k}…", end="", flush=True)
        time.sleep(0.7)
    print(" 开始!")

    vals = []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < secs:
        try:
            r = dev.read(120)
        except OSError:
            break
        d = decode(r) if r else None
        if not d:
            continue
        ax, ay, az, gx, gy, gz = d["imu"][0]
        g = [gx * RAW_TO_DPS * cfg["gyro_sign"][i] for i in range(3)]
        g = [g[i] for i in cfg["gyro_order"]]
        g[0] *= float(cfg.get("pitch_gain", 1.0))
        vals.append(g[0])
    dev.close()
    if not vals:
        print("没采到数据")
        return 1
    pos = [v for v in vals if v > 0]
    neg = [-v for v in vals if v < 0]
    lines = [f"样本 {len(vals)} 个（约 {len(vals)/secs:.0f} Hz）",
             f"向上（正）: 峰值 {max(pos) if pos else 0:7.1f}  "
             f"均值 {sum(pos)/len(pos) if pos else 0:7.1f} °/s  样本 {len(pos)}",
             f"向下（负）: 峰值 {max(neg) if neg else 0:7.1f}  "
             f"均值 {sum(neg)/len(neg) if neg else 0:7.1f} °/s  样本 {len(neg)}"]
    if pos and neg:
        ratio = (max(pos) / max(neg)) if max(neg) else 0
        lines.append(f"峰值比 上/下 = {ratio:.2f}")
        lines.append("→ 基本对称：不对称感更可能来自游戏侧判定"
                     if 0.7 <= ratio <= 1.3 else
                     "→ 数据本身不对称：建议零偏校准或方向增益补偿")
    text = "\n".join(lines)
    print("\n" + text)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "pitch_result.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n已写入 pitch_result.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
