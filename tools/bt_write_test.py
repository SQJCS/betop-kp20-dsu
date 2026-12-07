# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""检测蓝牙设备是否可写：判断链路是否真正建立。"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries  # noqa: E402

TESTS = [
    ("handshake 0x80 0x01", bytes([0x80, 0x01]) + b"\x00" * 62),
    ("subcmd 0x03 0x30", bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40,
                                0x40, 0x03, 0x30])),
    ("rumble+subcmd 0x03 0x30", bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01,
                                       0x40, 0x40, 0x03, 0x30])),
]


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    paths = [(p, i) for p, i in find_hid_entries() if "057e" in p.lower() and "2009" in p]
    if not paths:
        print("没有 057E 设备")
        return 1
    for path, _ in paths:
        kind = "BT" if "0001057e" in path.lower() or "0002057e" in path.lower() else "USB"
        print(f"\n== {kind} {path[-40:]}")
        try:
            dev = HidDevice(path)
        except OSError as exc:
            print("  open fail:", exc)
            continue
        for name, pkt in TESTS:
            ok, err = dev.write(pkt)
            print(f"  write {name}: ok={ok} err={err}")
            time.sleep(0.1)
        for _ in range(5):
            try:
                r = dev.read(200)
            except OSError as exc:
                print("  read err:", exc)
                break
            if r:
                print("  read:", r[0], len(r))
                break
        else:
            print("  read: 无数据")
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
