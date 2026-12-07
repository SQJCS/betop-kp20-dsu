# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""对 057E:2009 设备做纯读取探测：报文 ID/长度/频率。"""
import sys
import time
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries  # noqa: E402


def kind_of(path):
    low = path.lower()
    if "0001057e" in low:
        return "BT-Betop"
    if "0002057e" in low:
        return "BT-Lite"
    return "USB/dongle"


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    paths = [(p, i) for p, i in find_hid_entries() if "057e" in p.lower() and "2009" in p]
    print(f"候选 {len(paths)} 个")
    for path, _ids in paths:
        kind = kind_of(path)
        print(f"\n== {kind}")
        try:
            dev = HidDevice(path)
        except OSError as exc:
            print("  open fail:", exc)
            continue
        frames = 0
        ids = {}
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < secs:
            try:
                r = dev.read(250)
            except OSError as exc:
                print("  read err:", exc)
                break
            if not r:
                continue
            frames += 1
            key = (r[0], len(r))
            ids[key] = ids.get(key, 0) + 1
        print(f"  报文数={frames}  规格={ids}")
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
