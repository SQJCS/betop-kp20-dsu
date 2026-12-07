# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""蓝牙 Switch 手柄协议探针（实验性，按 SDL 的报文格式）。

输出报告 0x01 的布局（SDL / dekuNukem 文档）：
  [0]      报告 ID 0x01
  [1]      包计数器（0x0~0xF 循环）
  [2..9]   8 字节 Rumble（中性值）
  [10]     子命令 ID
  [11..]   子命令参数，其余零填充
蓝牙最长 49 字节、USB 64 字节；蓝牙包末尾 4 字节为 CRC32。

用法: python tools/bt_switch_init.py
"""
import ctypes
import os
import struct
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries  # noqa: E402

NEUTRAL = bytes([0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40])
SUBS = (
    ("0x02 请求设备信息", 0x02, b"\x00"),
    ("0x03 输入模式 -> 0x30", 0x03, b"\x30"),
    ("0x40 开启 IMU", 0x40, b"\x01"),
)


def build(sub, args=b"", length=49, crc=True, counter=0):
    buf = bytearray(length)
    buf[0] = 0x01
    buf[1] = counter & 0x0F
    buf[2:10] = NEUTRAL
    buf[10] = sub
    buf[11:11 + len(args)] = args
    if crc and length >= 12:
        struct.pack_into("<I", buf, length - 4,
                         zlib.crc32(bytes(buf[:length - 4])) & 0xFFFFFFFF)
    return bytes(buf)


def read_reports(dev, secs, limit=32):
    out = []
    end = time.perf_counter() + secs
    while time.perf_counter() < end and len(out) < limit:
        try:
            r = dev.read(80)
        except OSError as exc:
            out.append((b"", str(exc)))
            break
        if r:
            out.append((r, ""))
    return out


def summarize(reports):
    if not reports:
        return "（无数据）"
    buckets = {}
    for r, err in reports:
        if err:
            continue
        buckets[(r[0], len(r))] = buckets.get((r[0], len(r)), 0) + 1
    if not buckets:
        return "（只有错误）"
    return "；".join(f"0x{k[0]:02x} len={k[1]} ×{v}" for k, v in sorted(buckets.items()))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    paths = [(p, i) for p, i in find_hid_entries() if "057e" in p.lower() and "2009" in p]
    if not paths:
        print("没有 057E:2009 设备（先配对蓝牙 NS 档）")
        return 1
    for path, _ids in paths:
        is_bt = "0001057e" in path.lower()
        print(f"\n=== {'蓝牙' if is_bt else 'USB/2.4G'} ===")
        print("path:", path[-56:])
        try:
            dev = HidDevice(path)
        except OSError as exc:
            print("  打开失败:", exc)
            continue
        try:
            print(f"  caps: in={dev.in_len} out={dev.out_len} "
                  f"serial={dev.serial!r} product={dev.product!r}")
            print("  当前报文:", summarize(read_reports(dev, 0.5, limit=6)))

            lengths = [49] if is_bt else [64]
            if dev.out_len and dev.out_len not in lengths:
                lengths.append(dev.out_len)
            counter = 0
            for length in lengths:
                for crc in (True, False):
                    print(f"  -- length={length} crc={crc} --")
                    acked = False
                    for name, sub, args in SUBS:
                        pkt = build(sub, args, length, crc, counter)
                        counter = (counter + 1) & 0x0F
                        ok, err = dev.write(pkt)
                        print(f"    {name}: ok={ok} err={err} n={dev.last_write_len}")
                        reps = read_reports(dev, 0.45, limit=6)
                        for r, e in reps:
                            if e:
                                print("      读错误:", e)
                                continue
                            if r[0] == 0x21:
                                acked = True
                                print(f"      0x21 应答 len={len(r)}: {r[:20].hex(' ')}")
                            else:
                                print(f"      收到 0x{r[0]:02x} len={len(r)}")
                    after = read_reports(dev, 1.0, limit=20)
                    print("    初始化后:", summarize(after))
                    if any(r and r[0] == 0x30 for r, e in after):
                        print("  ✔ 收到 0x30 体感报文")
                        return 0
                    if acked:
                        print("  （已收到 0x21 应答，但还没看到 0x30）")
        finally:
            dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
