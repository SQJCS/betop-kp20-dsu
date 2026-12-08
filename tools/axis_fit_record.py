# -*- coding: utf-8 -*-
"""轴矩阵标定 - 记录：任意晃动 15 秒，保存原始 accel + gyro。"""
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries  # noqa: E402

OUT = r"C:\Users\Public\axis_fit.json"


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    paths = [(p, i) for p, i in find_hid_entries()
             if "057e" in p.lower() and "2009" in p.lower()]
    if not paths:
        print("没有找到 057E:2009 手柄")
        return 1
    dev = HidDevice(paths[0][0])
    print("设备:", dev.product)
    input("\n请拿好手柄，按 Enter 后【任意方向随意转动 15 秒】（各方向都来一点，不用慢）...")

    rows = []
    t0 = time.perf_counter()
    last_frame = None
    while time.perf_counter() - t0 < 15.0:
        r = dev.read(30)
        if not r or r[0] != 0x30 or len(r) < 49:
            continue
        now = time.perf_counter()
        if last_frame is not None and now - last_frame < 0.012:
            continue  # 同一帧的重复样本只用一次
        last_frame = now
        ax, ay, az, gx, gy, gz = struct.unpack_from("<6h", r, 13)
        rows.append({"t": now - t0,
                     "a": [ax, ay, az],
                     "g": [gx, gy, gz]})
    dev.close()
    json.dump(rows, open(OUT, "w", encoding="utf-8"))
    print("已保存 %d 帧 -> %s" % (len(rows), OUT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
