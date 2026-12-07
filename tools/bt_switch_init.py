# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""蓝牙 Switch 手柄协议探针（实验性）。

做三件事：
1. 打印 HID 描述符与报文长度（Input/Output/Feature）；
2. 按 SDL 的方式，用 0x01 输出报告发 Switch 子命令（0x02 设备信息、
   0x03 切 0x30、0x40 开 IMU），逐条读 0x21 应答；
3. 连续读取 2 秒，统计收到的报文 ID / 长度 / 频率。

读写都在同一线程内完成（SDL 提到过 Windows 需要这样）。

用法: python tools/bt_switch_init.py
"""
import ctypes
import io
import os
import struct
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import HidDevice, find_hid_entries, k32, wt  # noqa: E402

IOCTL_HID_GET_REPORT_DESCRIPTOR = 0x000B0000
NEUTRAL = bytes([0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40])


def dump_descriptor(dev):
    buf = (ctypes.c_ubyte * 512)()
    ret = wt.DWORD(0)
    ok = k32.DeviceIoControl(dev.h, IOCTL_HID_GET_REPORT_DESCRIPTOR,
                             None, 0, buf, len(buf),
                             ctypes.byref(ret), None)
    if not ok:
        return None
    return bytes(buf[:ret.value])


def build(sub, args=b"", length=49, crc=True):
    buf = bytearray(length)
    buf[0] = 0x01
    buf[1:9] = NEUTRAL
    buf[9] = sub
    buf[10:10 + len(args)] = args
    if crc:
        struct.pack_into("<I", buf, length - 4, zlib.crc32(bytes(buf[:length - 4])) & 0xFFFFFFFF)
    return bytes(buf)


def read_reports(dev, secs, limit=64):
    out = []
    end = time.perf_counter() + secs
    while time.perf_counter() < end and len(out) < limit:
        try:
            r = dev.read(80)
        except OSError as exc:
            out.append(("ERR", str(exc), b""))
            break
        if r:
            out.append(("OK", "", r))
    return out


def summarize(reports):
    if not reports:
        return "（无数据）"
    buckets = {}
    for kind, _err, r in reports:
        if kind == "ERR":
            continue
        buckets[(r[0], len(r))] = buckets.get((r[0], len(r)), 0) + 1
    return "；".join(f"0x{k[0]:02x} len={k[1]} ×{v}" for k, v in sorted(buckets.items()))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    paths = [(p, i) for p, i in find_hid_entries() if "057e" in p.lower() and "2009" in p]
    if not paths:
        print("没有 057E:2009 设备（先在 Windows 里配对蓝牙 NS 模式）")
        return 1
    for path, _ids in paths:
        is_bt = "0001057e" in path.lower() or "bth" in path.lower()
        print(f"\n=== {'蓝牙' if is_bt else 'USB/2.4G'} 设备 ===")
        print("path:", path[-60:])
        try:
            dev = HidDevice(path)
        except OSError as exc:
            print("  打开失败:", exc)
            continue
        try:
            print(f"  caps: in={dev.in_len} out={dev.out_len} serial={dev.serial!r} product={dev.product!r}")
            desc = dump_descriptor(dev)
            if desc:
                print(f"  描述符 {len(desc)} 字节: {desc[:96].hex(' ')}")
            else:
                print("  描述符读取失败")

            # 先看看当前在发什么
            before = read_reports(dev, 0.6, limit=8)
            print("  初始化前:", summarize(before))

            lengths = [49] if is_bt else [64]
            if dev.out_len and dev.out_len not in lengths:
                lengths.append(dev.out_len)
            for length in lengths:
                print(f"  -- 尝试输出长度 {length} --")
                for name, sub, args in (
                    ("0x02 设备信息", 0x02, b"\x00"),
                    ("0x03 输入模式 0x30", 0x03, b"\x30"),
                    ("0x40 开启 IMU", 0x40, b"\x01"),
                ):
                    pkt = build(sub, args, length)
                    ok, err = dev.write(pkt)
                    print(f"    {name}: write ok={ok} err={err}")
                    acks = read_reports(dev, 0.4, limit=4)
                    text = []
                    for kind, e, r in acks:
                        if kind == "ERR":
                            text.append(f"ERR {e}")
                        else:
                            text.append(f"0x{r[0]:02x} len={len(r)}")
                    print("      应答:", " / ".join(text) if text else "无")
                after = read_reports(dev, 1.2, limit=24)
                print("  初始化后:", summarize(after))
                if any(k == "OK" and r[0] == 0x30 for k, _e, r in after):
                    print("  ✔ 已收到 0x30 体感报文")
                    break
        finally:
            dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
