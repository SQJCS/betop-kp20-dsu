# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""只读抓取北通鲲鹏20(NS模式) 的 HID 0x30 报文，解析 IMU，输出 CSV + 统计。

不向设备写入任何数据，不会改变手柄状态。
用法: python tools/imu_capture.py [秒数] [输出csv]
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import find_hid_entries

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_RW = 0x00000003
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CreateFileW.restype = wt.HANDLE
k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                         ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.ReadFile.restype = wt.BOOL
k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                    ctypes.POINTER(wt.DWORD), wt.BOOL]
k32.GetOverlappedResult.restype = wt.BOOL
k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
k32.CreateEventW.restype = wt.HANDLE
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.WaitForSingleObject.restype = wt.DWORD
k32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]
k32.CancelIoEx.restype = wt.BOOL


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD),
                ("OffsetHigh", wt.DWORD),
                ("hEvent", wt.HANDLE)]


def open_device(path):
    h = k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW,
                        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
    if h == wt.HANDLE(-1).value or not h:
        return None, ctypes.get_last_error()
    return h, 0


def i16(buf, off):
    v = buf[off] | (buf[off + 1] << 8)
    return v - 65536 if v & 0x8000 else v


def main():
    argv = sys.argv[1:]
    ids_filter = None
    if "--ids" in argv:
        i = argv.index("--ids")
        if i + 1 < len(argv):
            ids_filter = argv[i + 1].upper()
        argv = argv[:i] + argv[i + 2:]
    seconds = float(argv[0]) if len(argv) > 0 else 30.0
    out = argv[1] if len(argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "captures",
        time.strftime("imu_%Y%m%d_%H%M%S.csv"))

    entries = find_hid_entries()
    if ids_filter:
        entries = [e for e in entries if e[1].upper() == ids_filter]
    h = None
    err = 0
    used = None
    for path, ids in entries:
        h, err = open_device(path)
        if h:
            used = ids
            break
    if not h:
        print(f"OPEN FAILED：没有找到可用的 Switch 手柄 (err={err})")
        if ids_filter:
            print(f"（过滤条件: {ids_filter}）")
        return 1
    print(f"设备: {used}")

    ev = k32.CreateEventW(None, True, False, None)
    ov = OVERLAPPED()
    ov.hEvent = ev
    buf = (ctypes.c_ubyte * 64)()
    nref = wt.DWORD(0)

    os.makedirs(os.path.dirname(out), exist_ok=True)
    rows = []
    t0 = time.perf_counter()
    deadline = t0 + seconds
    frames = 0
    dup3 = 0
    timeouts = 0

    while time.perf_counter() < deadline:
        k32.ResetEvent(ev)
        nref.value = 0
        ok = k32.ReadFile(h, buf, 64, ctypes.byref(nref), ctypes.byref(ov))
        got = 0
        if ok:
            got = nref.value
        else:
            e = ctypes.get_last_error()
            if e == ERROR_IO_PENDING:
                r = k32.WaitForSingleObject(ev, 500)
                if r != 0:
                    k32.CancelIoEx(h, ctypes.byref(ov))
                    k32.WaitForSingleObject(ev, 500)
                    timeouts += 1
                    continue
                nn = wt.DWORD(0)
                if not k32.GetOverlappedResult(h, ctypes.byref(ov),
                                               ctypes.byref(nn), False):
                    timeouts += 1
                    continue
                got = nn.value
            else:
                print(f"READ error {e}")
                break

        if got < 49 or buf[0] != 0x30:
            continue

        data = bytes(buf[:got])
        frames += 1
        samples = []
        for s in range(3):
            o = 13 + 12 * s
            samples.append((i16(data, o), i16(data, o + 2), i16(data, o + 4),
                            i16(data, o + 6), i16(data, o + 8), i16(data, o + 10)))
        if samples[0] == samples[1] == samples[2]:
            dup3 += 1
        ax, ay, az, gx, gy, gz = samples[0]
        rows.append((time.perf_counter() - t0, data[1], ax, ay, az, gx, gy, gz))

    with open(out, "w", encoding="utf-8") as f:
        f.write("t,timer,ax,ay,az,gx,gy,gz\n")
        for r in rows:
            f.write("%.4f,%d,%d,%d,%d,%d,%d,%d\n" % r)

    # 只保留最近 20 个抓包文件，避免 captures/ 无限累积
    try:
        folder = os.path.dirname(os.path.abspath(out))
        olds = sorted(
            (os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".csv")),
            key=os.path.getmtime, reverse=True)
        for old in olds[20:]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass

    dur = max(1e-6, time.perf_counter() - t0)
    print(f"frames={frames}  rate={frames/dur:.1f} Hz  timeouts={timeouts}  dup3={dup3}")
    if rows:
        gx_m = max(abs(r[5]) for r in rows)
        gy_m = max(abs(r[6]) for r in rows)
        gz_m = max(abs(r[7]) for r in rows)
        az_min = min(r[4] for r in rows)
        az_max = max(r[4] for r in rows)
        print(f"gyro |max|: gx={gx_m} gy={gy_m} gz={gz_m}")
        print(f"accel z range: {az_min} .. {az_max}")
    print(f"csv={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
