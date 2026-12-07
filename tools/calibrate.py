# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""Switch 手柄体感轴标定（自动生成 profiles/<VID>_<PID>.json）。

按屏幕提示做 5 个动作，程序记录原始 IMU，算出每个动作对应哪根原始轴、哪个方向。
结果写入 calibration.txt，供生成 betop_config.json 用。

用法:
  python tools/calibrate.py            # 交互标定(约 30 秒)
  python tools/calibrate.py --selftest # 只验证能读到数据
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from betop_dsu import find_hid_entries, profile_candidates, _hid_product_string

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
        self.buf = (ctypes.c_ubyte * 1024)()
        self.nref = wt.DWORD(0)
        self.product = _hid_product_string(self.h)

    def read(self, timeout_ms=300):
        k32.ResetEvent(self.ev)
        self.nref.value = 0
        ok = k32.ReadFile(self.h, self.buf, len(self.buf), ctypes.byref(self.nref),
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
    print("Switch 手柄体感轴标定")
    print("跟着屏幕提示做动作即可，全程约 30 秒。手柄保持 Switch/NS 模式连接。")
    print("=" * 62)
    dev = None
    dev_ids = None
    for path, ids in find_hid_entries():
        try:
            d = Hid(path)
            if sample(d):
                dev = d
                dev_ids = ids
                print(f"设备: {ids}  {path}")
                break
            d.close()
        except OSError:
            continue
    if dev is None:
        print("找不到手柄：确认接收器插好、手柄已开机、切到 Switch 模式。")
        return 1

    results = {}
    for title, key, secs, flat in PHASES:
        r = run_phase(dev, title, secs, flat)
        if r is None:
            print("标定失败：读不到手柄数据。确认手柄已连接、接收器插好。")
            return 1
        results[key] = r

    def argmax_abs(v):
        return max(range(3), key=lambda k: abs(v[k]))

    a = results["accel"][:3]
    u_i = argmax_abs(a)
    u_s = 1 if a[u_i] >= 0 else -1

    nod = [results["up"][3 + i] - results["down"][3 + i] for i in range(3)]
    n_i = argmax_abs(nod)
    n_s = 1 if nod[n_i] >= 0 else -1

    if n_i == u_i:
        print("\n标定失败：俯仰轴和竖直轴落在同一根轴上，说明动作做混了，请重测。")
        return 1

    U = [0.0, 0.0, 0.0]
    U[u_i] = u_s
    N = [0.0, 0.0, 0.0]
    N[n_i] = n_s
    F = [U[1] * N[2] - U[2] * N[1],
         U[2] * N[0] - U[0] * N[2],
         U[0] * N[1] - U[1] * N[0]]
    f_i = argmax_abs(F)
    f_s = 1 if F[f_i] >= 0 else -1

    # 已验证的符号规则：输出 = (+N, -U, +F)
    sign = [0, 0, 0]
    order = [0, 0, 0]
    for out_i, (coef, idx) in enumerate([(n_s, n_i), (-u_s, u_i), (f_s, f_i)]):
        sign[idx] = coef
        order[out_i] = idx

    lines = []
    lines.append("Switch 手柄体感标定结果 (原始单位)")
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
    lines.append(f"  竖直轴(up)    = {'XYZ'[u_i]}{'+' if u_s > 0 else '-'}")
    lines.append(f"  俯仰轴(nod)   = {'XYZ'[n_i]}{'+' if n_s > 0 else '-'}")
    lines.append(f"  横滚轴(roll)  = {'XYZ'[f_i]}{'+' if f_s > 0 else '-'}")
    lines.append("")
    lines.append("生成的轴映射:")
    lines.append(f"  gyro_sign  = {sign}   gyro_order  = {order}")
    lines.append(f"  accel_sign = {sign}   accel_order = {order}")

    text = "\n".join(lines)
    print("\n" + "=" * 62)
    print(text)
    print("=" * 62)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "calibration.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")

    # 直接写出该设备的 profile（VID_PID + 产品串，避免同 ID 设备互相覆盖）
    profile = {
        "gyro_sign": list(sign), "gyro_order": list(order),
        "accel_sign": list(sign), "accel_order": list(order),
        "yaw_gain": 1.0,
        "lean_gain": 0.0,
        "invert_stick_y": True,
        "mac": "000000000000",
        "_device": dev_ids,
        "_product": getattr(dev, "product", ""),
        "_note": "auto-generated by tools/calibrate.py",
    }
    prof_dir = os.path.join(root, "profiles")
    os.makedirs(prof_dir, exist_ok=True)
    cands = profile_candidates(dev_ids, getattr(dev, "product", ""), root)
    prof_path = cands[0] if cands else os.path.join(prof_dir, "unknown.json")
    if os.path.exists(prof_path):  # 保留手工调过的增益
        try:
            with open(prof_path, "r", encoding="utf-8") as f:
                old = json.load(f)
            for k in ("yaw_gain", "lean_gain", "invert_stick_y", "mac"):
                if k in old:
                    profile[k] = old[k]
        except Exception:
            pass
    with open(prof_path, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"\n已写入 calibration.txt")
    print(f"已生成设备配置: profiles\\{name}")
    print("重启体感桥（或重新插拔手柄）后自动加载。")
    print("如果游戏里方向不对，改 profile 里的对应 sign 取反即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
