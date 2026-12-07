# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""测量 DSU 服务的实际发包频率与数值更新频率。

用法: python tools/rate_probe.py [秒数] [端口]
"""
import socket
import struct
import sys
import time
import zlib


def request(msg_type, payload=b""):
    total = 16 + 4 + len(payload)
    buf = bytearray(total)
    buf[0:4] = b"DSUC"
    struct.pack_into("<H", buf, 4, 1001)
    struct.pack_into("<H", buf, 6, total - 16)
    struct.pack_into("<I", buf, 12, 0x1234)
    struct.pack_into("<I", buf, 16, msg_type)
    buf[20:20 + len(payload)] = payload
    struct.pack_into("<I", buf, 8, zlib.crc32(bytes(buf)) & 0xFFFFFFFF)
    return bytes(buf)


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 26760
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.5)
    addr = ("127.0.0.1", port)
    sock.sendto(request(0x100002, bytes([0, 0]) + b"\x00" * 6), addr)

    packets, samples = 0, []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        try:
            pkt, _ = sock.recvfrom(2048)
        except socket.timeout:
            break
        if len(pkt) != 100:
            continue
        packets += 1
        g = struct.unpack_from("<3f", pkt, 20 + 68)
        samples.append((g, time.perf_counter()))

    if len(samples) < 2:
        print("没收到数据：确认体感桥已启动、端口正确")
        return 1
    dur = samples[-1][1] - samples[0][1]
    changes, last = 0, None
    for value, _ in samples:
        if last is None or any(abs(value[i] - last[i]) > 0.1 for i in range(3)):
            changes += 1
        last = value
    print(f"发包: {packets} 个 / {dur:.2f}s = {packets / dur:.1f} Hz")
    print(f"数值变化: {changes} 次 / {dur:.2f}s = {changes / dur:.1f} Hz"
          "（静止时偏低属正常，手柄的采样率才是上限）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
