# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""探测蓝牙 NS 模式手柄：默认发什么报文，握手后是否开始发 0x30。

用法: python tools/bt_probe.py
会列出所有 057E:2009 设备（USB/蓝牙），对每个读 1 秒原始报文，
再发送 Pro 手柄的 0x30 握手序列，然后再读 1 秒对比。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries  # noqa: E402

INIT = [
    bytes([0x80, 0x01]) + b"\x00" * 62,
    bytes([0x80, 0x02]) + b"\x00" * 62,
    bytes([0x80, 0x03]) + b"\x00" * 62,
    bytes([0x80, 0x04]) + b"\x00" * 62,
    bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x03, 0x30]),
    bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x40, 0x01]),
]


def summarize(reports):
    if not reports:
        return "（没有数据）"
    ids = {}
    for r in reports:
        key = (r[0], len(r))
        ids[key] = ids.get(key, 0) + 1
    parts = [f"report 0x{k[0]:02x} len={k[1]} × {v}" for k, v in sorted(ids.items())]
    return "；".join(parts)


def read_for(dev, secs):
    out = []
    end = time.perf_counter() + secs
    while time.perf_counter() < end:
        try:
            r = dev.read(120)
        except OSError:
            break
        if r:
            out.append(r)
    return out


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    cands = []
    for path, _ids in find_hid_entries():
        low = path.lower()
        if "057e" in low and "2009" in low:
            cands.append(path)
    if not cands:
        print("没有 057E:2009 设备")
        return 1
    for path in cands:
        kind = "蓝牙" if "0001057e" in path.lower() else "USB"
        print(f"\n=== {kind} 设备 ===\n{path}")
        try:
            dev = HidDevice(path)
        except OSError as exc:
            print(f"  打不开: {exc}")
            continue
        try:
            before = read_for(dev, 1.0)
            print("  握手前: " + summarize(before))
            for pkt in INIT:
                try:
                    ok, err = dev.write(pkt)
                except OSError as exc:
                    print(f"  写入失败: {exc}")
                    break
                time.sleep(0.06)
            after = read_for(dev, 1.0)
            print("  握手后: " + summarize(after))
            if after:
                r = after[0]
                print("  首个报文前 16 字节: " + r[:16].hex(" "))
        finally:
            dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
