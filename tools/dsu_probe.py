# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""DSU 服务端自检客户端：验证版本/端口/体感数据包格式与 CRC。"""
import socket
import struct
import sys
import time
import zlib

PORT = 26760


def make(msg_type, payload=b""):
    total = 16 + 4 + len(payload)
    buf = bytearray(total)
    buf[0:4] = b"DSUC"
    struct.pack_into("<H", buf, 4, 1001)
    struct.pack_into("<H", buf, 6, total - 16)
    struct.pack_into("<I", buf, 8, 0)
    struct.pack_into("<I", buf, 12, 0x11223344)
    struct.pack_into("<I", buf, 16, msg_type)
    buf[20:20 + len(payload)] = payload
    struct.pack_into("<I", buf, 8, zlib.crc32(bytes(buf)) & 0xFFFFFFFF)
    return bytes(buf)


def check(pkt, label):
    magic = pkt[0:4]
    ver, length = struct.unpack_from("<HH", pkt, 4)
    crc = struct.unpack_from("<I", pkt, 8)[0]
    zeroed = bytearray(pkt)
    struct.pack_into("<I", zeroed, 8, 0)
    calc = zlib.crc32(bytes(zeroed)) & 0xFFFFFFFF
    ok = magic == b"DSUS" and ver == 1001 and length == len(pkt) - 16 and crc == calc
    print(f"{label}: magic={magic} ver={ver} len={length}/{len(pkt)-16} "
          f"crc={'OK' if crc==calc else 'BAD'} {'✓' if ok else '✗'}")
    return ok


def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(1.5)
    addr = ("127.0.0.1", PORT)

    s.sendto(make(0x100000), addr)
    pkt, _ = s.recvfrom(2048)
    check(pkt, "版本响应")
    print("  协议版本:", struct.unpack_from("<H", pkt, 20)[0])

    # 端口列表: count=1, slot=0
    s.sendto(make(0x100001, struct.pack("<I", 1) + bytes([0])), addr)
    pkt, _ = s.recvfrom(2048)
    check(pkt, "端口响应")
    print(f"  slot={pkt[20]} state={pkt[21]} model={pkt[22]} conn={pkt[23]}")

    # 订阅体感(flags=0 全部)
    s.sendto(make(0x100002, bytes([0, 0]) + b"\x00" * 6), addr)

    n = 0
    t0 = time.time()
    first = None
    gyro_max = 0.0
    while time.time() - t0 < 2.0 and n < 60:
        pkt, _ = s.recvfrom(2048)
        if len(pkt) != 100:
            print("  非 100 字节:", len(pkt))
            break
        if not check(pkt, "体感包"):
            break
        if first is None:
            first = pkt
        ax, ay, az = struct.unpack_from("<3f", pkt, 20 + 56)
        gx, gy, gz = struct.unpack_from("<3f", pkt, 20 + 68)
        gyro_max = max(gyro_max, abs(gx), abs(gy), abs(gz))
        r, p = struct.unpack_from("<HH", pkt, 20 + 44)
        n += 1
    if first is not None:
        ax, ay, az = struct.unpack_from("<3f", first, 20 + 56)
        gx, gy, gz = struct.unpack_from("<3f", first, 20 + 68)
        print(f"  收到 {n} 包/2s  首包 accel=({ax:.2f},{ay:.2f},{az:.2f}) g "
              f"gyro=({gx:.1f},{gy:.1f},{gz:.1f}) °/s")
        print(f"  gyro 峰值 {gyro_max:.1f} °/s")
    else:
        print("  没收到体感包 ✗")
    print("自检完成")


if __name__ == "__main__":
    sys.exit(main())
