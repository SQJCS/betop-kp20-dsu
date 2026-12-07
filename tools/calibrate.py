# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""北通鲲鹏20 体感轴标定。

按屏幕提示做 5 个动作，程序记录原始 IMU，算出每个动作对应哪根原始轴、哪个方向。
结果写入 calibration.txt，供生成 betop_config.json 用。

用法:
  python tools/calibrate.py            # 交互标定(约 30 秒)
  python tools/calibrate.py --selftest # 只验证能读到数据
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import find_hid_paths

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


def i16(buf, off):
    v = buf[off] | (buf[off + 1] << 8)
    return v - 65536 if v & 0x8000 else v


class Hid:
    def __init__(self, path):
        self.h = k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE,
                                 FILE_SHARE_RW, None, OPEN_EXISTING,
                                 FILE_FLAG_OVERLAPPED, None)
        if self.h in (None, 0, wt.HANDLE(-1).value):
            raise OSError(f"打开手柄失败 err={ctypes.get_last_error()}")
        self.ev = k32.CreateEventW(None, True, False, None)
        self.ov = OVERLAPPED()
        self.ov.hEvent = self.ev
        self.buf = (ctypes.c_ubyte * 64)()
        self.nref = wt.DWORD(0)

    def read(self, timeout_ms=300):
        k32.ResetEvent(self.ev)
        self.nref.value = 0
        ok = k32.ReadFile(self.h, self.buf, 64, ctypes.byref(self.nref),
                          ctypes.byref(self.ov))
        if ok:
            return bytes(self.buf[:self.nref.value])
        if ctypes.get_last_error() != ERROR_IO_PENDING:
            return None
        if k32.WaitForSingleObject(self.ev, timeout_ms) != 0:
            k32.CancelIoEx(self.h, ctypes.byref(self.ov))
            k32.WaitForSingleObject(self.ev, timeout_ms)
            return None
        nn = wt.DWORD(0)
        if not k32.GetOverlappedResult(self.h, ctypes.byref(self.ov),
                                       ctypes.byref(nn), False):
            return None
        return bytes(self.buf[:nn.value])

    def close(self):
        try:
            k32.CloseHandle(self.h)
        except Exception:
            pass


def sample(dev):
    r = dev.read(300)
    if not r or len(r) < 49 or r[0] != 0x30:
        return None
    ax, ay, az = i16(r, 13), i16(r, 15), i16(r, 17)
    gx, gy, gz = i16(r, 19), i16(r, 21), i16(r, 23)
    return (ax, ay, az, gx, gy, gz)


PHASES = [
    ("把手柄平放在桌面上（按键朝上），完全静止，别碰它", "accel", 4.0, False),
    ("保持平放、不要拿起来：像转盘子一样，原地反复向左转再回正", "left", 6.0, True),
    ("保持平放：原地反复向右转再回正", "right", 6.0, True),
    ("抬起手柄，像点头一样反复抬头（前端向上）再回正", "up", 5.0, False),
    ("像低头一样反复压下前端（前端向下）再回正", "down", 5.0, False),
]


def run_phase(dev, title, seconds, check_flat):
    print(f"\n>>> {title}")
    print(f"    开始后保持 {seconds:.0f} 秒…")
    for i in range(3, 0, -1):
        print(f"    {i}…", end="", flush=True)
        time.sleep(0.7)
    print(" 开始！")
    end = time.time() + seconds
    rows = []
    while time.time() < end:
        s = sample(dev)
        if s:
            rows.append(s)
    if not rows:
        print("    !! 这段时间没读到数据")
        return None
    n = len(rows)
    mean = [sum(r[i] for r in rows) / n for i in range(6)]
    print(f"    采到 {n} 帧")
    if check_flat:
        tilt = (mean[0] ** 2 + mean[1] ** 2) ** 0.5 / 4096.0
        if tilt > 0.25:
            print(f"    !! 警告：加速度 ax={mean[0]:.0f} ay={mean[1]:.0f}，"
                  f"手柄似乎没保持平放，这次测量可能不准")
        else:
            print(f"    平放检查通过 (ax={mean[0]:.0f} ay={mean[1]:.0f} az={mean[2]:.0f})")
    return mean


def main():
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if "--selftest" in sys.argv:
        dev = None
        for path in find_hid_paths():
            try:
                dev = Hid(path)
                break
            except OSError:
                continue
        if dev is None:
            print("selftest: 找不到手柄")
            return 1
        rows = []
        end = time.time() + 2
        while time.time() < end:
            s = sample(dev)
            if s:
                rows.append(s)
        print(f"selftest: {len(rows)} 帧, 最后一帧={rows[-1] if rows else None}")
        return 0

    print("=" * 62)
    print("北通鲲鹏20 体感轴标定")
    print("跟着屏幕提示做动作即可，全程约 30 秒。手柄保持 NS 模式连接。")
    print("=" * 62)
    dev = None
    for path in find_hid_paths():
        try:
            d = Hid(path)
            if sample(d):
                dev = d
                print(f"设备: {path}")
                break
            d.close()
        except OSError:
            continue
    if dev is None:
        print("找不到手柄：确认接收器插好、手柄已开机。")
        return 1

    results = {}
    for title, key, secs, flat in PHASES:
        r = run_phase(dev, title, secs, flat)
        if r is None:
            print("标定失败：读不到手柄数据。确认手柄已连接、接收器插好。")
            return 1
        results[key] = r

    def dom(vec, labels):
        i = max(range(3), key=lambda k: abs(vec[k]))
        return i, labels[i], vec[i]

    a = results["accel"]
    g_l, g_r = results["left"][3:], results["right"][3:]
    g_u, g_d = results["up"][3:], results["down"][3:]
    turn = [g_l[i] - g_r[i] for i in range(3)]   # 左 - 右
    nod = [g_u[i] - g_d[i] for i in range(3)]    # 上抬 - 下压
    up_i, up_c, up_v = dom(a, "XYZ")
    tu_i, tu_c, tu_v = dom(turn, "XYZ")
    no_i, no_c, no_v = dom(nod, "XYZ")

    lines = []
    lines.append("北通鲲鹏20 标定结果 (原始单位)")
    lines.append("轴顺序: X, Y, Z")
    lines.append("")
    lines.append("[静止平放] 加速度 (比力, +1g 指向上方):")
    lines.append(f"  ax={a[0]:+.0f}  ay={a[1]:+.0f}  az={a[2]:+.0f}")
    lines.append("")
    for key, name in (("left", "向左转"), ("right", "向右转"),
                      ("up", "前端上抬"), ("down", "前端下压")):
        g = results[key]
        lines.append(f"[{name}] 陀螺仪均值 (原始单位):")
        lines.append(f"  gx={g[3]:+.1f}  gy={g[4]:+.1f}  gz={g[5]:+.1f}")
    lines.append("")
    lines.append("[结论]")
    lines.append(f"  重力上方   = +{up_c}  ({up_v:+.0f})")
    lines.append(f"  转向(左右) = {tu_c} 轴  (左-右 差值 {tu_v:+.1f})")
    lines.append(f"  俯仰(上下) = {no_c} 轴  (上抬-下压 差值 {no_v:+.1f})")
    if tu_i == no_i:
        lines.append("  !! 转向轴和俯仰轴相同，说明动作混了，建议重测")
    if tu_i == up_i:
        lines.append("  !! 转向轴和竖直轴相同，左右动作不像在水平旋转，建议重测")

    text = "\n".join(lines)
    print("\n" + "=" * 62)
    print(text)
    print("=" * 62)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "calibration.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n已写入 calibration.txt —— 把结果告诉助手即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
