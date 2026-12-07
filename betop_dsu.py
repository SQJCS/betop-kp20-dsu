# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""北通鲲鹏20 (NS 模式) -> DSU(Cemuhook) 体感适配桥。

原理
----
鲲鹏20 在原生 Switch 模式下会把 IMU(陀螺仪+加速度计) 数据放进 HID 的
0x30 报文里(每帧 3 组采样)。Windows 上 SDL 能认出这只"假 Switch Pro"，
但各家模拟器/移植版经由 SDL 的 motion 通道读不稳(表现为体感完全没反应)。
旧版 yuzu 走的是原生 HID，所以能用。

本程序走同一层：直接读 0x30 原始报文解出 IMU，再按 DSU 协议
(127.0.0.1:26760, Cemuhook) 提供给游戏。SavageWind 的体感源里
"DSU server takes it first"，因此会优先使用这里的数据。

用法
----
  python betop_dsu.py                      # 被动读(游戏自己已初始化 IMU 时够用)
  python betop_dsu.py --init               # 主动发送 Switch 手柄初始化序列
  python betop_dsu.py --rate 180 --verbose
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import re
import socket
import struct
import sys
import threading
import time
import zlib

# --------------------------------------------------------------------------
# Win32 HID
# --------------------------------------------------------------------------
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_RW = 0x00000003
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
HID_GUID = "{4d1e55b2-f16f-11cf-88cb-001111000030}"

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CreateFileW.restype = wt.HANDLE
k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                         ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.ReadFile.restype = wt.BOOL
k32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                          ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.WriteFile.restype = wt.BOOL
k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                    ctypes.POINTER(wt.DWORD), wt.BOOL]
k32.GetOverlappedResult.restype = wt.BOOL
k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
k32.CreateEventW.restype = wt.HANDLE
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.WaitForSingleObject.restype = wt.DWORD
k32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]
k32.CancelIoEx.restype = wt.BOOL

hid_dll = ctypes.WinDLL("hid", use_last_error=True)
hid_dll.HidD_GetProductString.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.ULONG]
hid_dll.HidD_GetProductString.restype = wt.BOOL


def _hid_product_string(handle):
    """读设备的 USB 产品串，用于区分同 VID/PID 的不同手柄。"""
    buf = ctypes.create_unicode_buffer(128)
    try:
        ok = hid_dll.HidD_GetProductString(handle,
                                           ctypes.cast(buf, ctypes.c_void_p),
                                           ctypes.sizeof(buf))
    except Exception:
        return ""
    return buf.value.strip() if ok else ""


def _slug(s, limit=40):
    s = re.sub(r"[^0-9A-Za-z._-]+", "_", (s or "").strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:limit]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD),
                ("OffsetHigh", wt.DWORD),
                ("hEvent", wt.HANDLE)]


def _i16(buf, off):
    v = buf[off] | (buf[off + 1] << 8)
    return v - 65536 if v & 0x8000 else v


def probe_030(dev, seconds=0.45):
    """短时间读一下，看这个 HID 接口是否在发 Switch 的 0x30 报文。"""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        try:
            r = dev.read(80)
        except OSError:
            return False
        if r and len(r) >= 49 and r[0] == 0x30:
            return True
    return False


def list_devices():
    """打印当前在位的 HID 接口，并标出哪些能当 Switch 手柄用。"""
    entries = find_hid_entries()
    print(f"当前在位 HID 接口 {len(entries)} 个：\n")
    hit = 0
    for path, ids in entries:
        try:
            dev = HidDevice(path)
        except OSError:
            continue
        ok = probe_030(dev, 0.25)
        prod = dev.product
        dev.close()
        if ok:
            hit += 1
            print(f"  ★ Switch 体感可用  {ids}  [{prod or '?'}]")
            print(f"                      {path}")
        else:
            print(f"    非 Switch 手柄     {ids}  [{prod or '?'}]")
    print(f"\n可用手柄: {hit} 个")
    if not hit:
        print("提示：手柄要切到 Switch/NS 模式并连上（接收器插好）。")


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


_HID_GUID = _GUID(0x4D1E55B2, 0xF16F, 0x11CF,
                  (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00,
                                       0x00, 0x30))


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", _GUID),
                ("Flags", wt.DWORD), ("Reserved", ctypes.c_void_p)]


class _SP_DEVICE_INTERFACE_DETAIL_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("DevicePath", wt.WCHAR * 1)]


def enumerate_present_hid():
    """SetupAPI 枚举当前在位的 HID 接口（比注册表干净、快）。"""
    try:
        sa = ctypes.WinDLL("setupapi", use_last_error=True)
    except OSError:
        return None
    sa.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), wt.LPCWSTR,
                                        wt.HWND, wt.DWORD]
    sa.SetupDiGetClassDevsW.restype = wt.HANDLE
    sa.SetupDiEnumDeviceInterfaces.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                               ctypes.POINTER(_GUID), wt.DWORD,
                                               ctypes.c_void_p]
    sa.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
        ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    sa.SetupDiDestroyDeviceInfoList.argtypes = [wt.HANDLE]

    devs = sa.SetupDiGetClassDevsW(ctypes.byref(_HID_GUID), None, None,
                                   0x00000002 | 0x00000010)  # PRESENT|DEVICEINTERFACE
    if devs == wt.HANDLE(-1).value or not devs:
        return None
    out = []
    idx = 0
    try:
        while True:
            did = _SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not sa.SetupDiEnumDeviceInterfaces(devs, None,
                                                  ctypes.byref(_HID_GUID), idx,
                                                  ctypes.byref(did)):
                break
            idx += 1
            need = wt.DWORD(0)
            sa.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(did), None,
                                                0, ctypes.byref(need), None)
            if not need.value:
                continue
            buf = ctypes.create_string_buffer(need.value)
            ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = \
                ctypes.sizeof(_SP_DEVICE_INTERFACE_DETAIL_DATA)
            if not sa.SetupDiGetDeviceInterfaceDetailW(
                    devs, ctypes.byref(did), buf, need.value,
                    ctypes.byref(need), None):
                continue
            addr = ctypes.addressof(buf) + ctypes.sizeof(wt.DWORD)
            out.append(ctypes.wstring_at(addr))
    finally:
        sa.SetupDiDestroyDeviceInfoList(devs)
    return out


def _ids_from_path(path):
    m = re.search(r"vid_([0-9a-fA-F]{4})&pid_([0-9a-fA-F]{4})", path)
    if m:
        return f"VID_{m.group(1).upper()}&PID_{m.group(2).upper()}"
    return path


def find_hid_entries():
    """返回 [(path, "VID_xxxx&PID_yyyy"), ...]，只含当前在位的接口。

    Switch 模式手柄（含伪装成 Pro 手柄的第三方手柄）排在最前，
    其余 HID 设备也返回，由调用方用 0x30 报文探测筛选。
    """
    paths = enumerate_present_hid()
    if paths is None:  # SetupAPI 不可用时退回注册表
        paths = [p for p in _registry_hid_paths()]
    out = [(p, _ids_from_path(p)) for p in paths]

    def rank(item):
        n = item[1].upper()
        if n.startswith("VID_057E&PID_2009"):   # 任天堂 Pro / Switch 模式
            return 0
        if n.startswith("VID_20BC"):            # 北通
            return 1
        return 2

    out.sort(key=lambda it: rank(it))
    return out


def _registry_hid_paths():
    """注册表兜底枚举（可能包含历史残留，仅当 SetupAPI 失败时用）。"""
    import winreg
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                              r"SYSTEM\CurrentControlSet\Enum\HID")
    except OSError:
        return out
    i = 0
    while True:
        try:
            name = winreg.EnumKey(root, i)
        except OSError:
            break
        i += 1
        try:
            sub = winreg.OpenKey(root, name)
        except OSError:
            continue
        j = 0
        while True:
            try:
                inst = winreg.EnumKey(sub, j)
            except OSError:
                break
            j += 1
            if not inst.lower().startswith(("7&", "8&", "9&")):
                continue
            out.append("\\\\?\\hid#" + name.lower() + "#" + inst.lower() + "#" + HID_GUID)
        sub.Close()
    root.Close()
    return out


def find_hid_paths():
    """兼容旧接口：只需要路径列表时用。"""
    return [p for p, _ in find_hid_entries()]


class HidDevice:
    def __init__(self, path):
        self.path = path
        self.h = k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW,
                                 None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if self.h in (None, 0, wt.HANDLE(-1).value):
            raise OSError(f"打开失败 {path} err={ctypes.get_last_error()}")
        self.ev = k32.CreateEventW(None, True, False, None)
        self.ov = OVERLAPPED()
        self.ov.hEvent = self.ev
        # 缓冲区要 >= 设备输入报文长度：USB 手柄常是 64 字节，
        # 蓝牙 HID（如 Switch 手柄走蓝牙）可以是 362 字节，用小了会报 err=1784。
        self.buf = (ctypes.c_ubyte * 1024)()
        self.nref = wt.DWORD(0)
        self.product = _hid_product_string(self.h)

    def read(self, timeout_ms=200):
        k32.ResetEvent(self.ev)
        self.nref.value = 0
        ok = k32.ReadFile(self.h, self.buf, len(self.buf), ctypes.byref(self.nref),
                          ctypes.byref(self.ov))
        if ok:
            return bytes(self.buf[:self.nref.value])
        err = ctypes.get_last_error()
        if err != ERROR_IO_PENDING:
            raise OSError(f"ReadFile err={err}")
        if k32.WaitForSingleObject(self.ev, timeout_ms) != 0:
            k32.CancelIoEx(self.h, ctypes.byref(self.ov))
            k32.WaitForSingleObject(self.ev, timeout_ms)
            return None
        nn = wt.DWORD(0)
        if not k32.GetOverlappedResult(self.h, ctypes.byref(self.ov),
                                       ctypes.byref(nn), False):
            return None
        return bytes(self.buf[:nn.value])

    def write(self, data):
        n = wt.DWORD(0)
        buf = (ctypes.c_ubyte * len(data))(*data)
        ok = k32.WriteFile(self.h, buf, len(data), ctypes.byref(n), None)
        return ok, ctypes.get_last_error()

    def close(self):
        try:
            k32.CloseHandle(self.h)
        except Exception:
            pass


# --------------------------------------------------------------------------
# Switch 0x30 报文解码
# --------------------------------------------------------------------------
SW_ACCEL_G = 1.0 / 4096.0          # 4096 LSB ≈ 1 g
SW_GYRO_DPS = 2000.0 / 32767.0     # ±2000 °/s


def decode(report):
    if len(report) < 49 or report[0] != 0x30:
        return None
    b3, b4, b5 = report[3], report[4], report[5]
    lx = report[6] | ((report[8] & 0x0F) << 8)
    ly = report[7] | ((report[8] & 0xF0) << 4)
    rx = report[9] | ((report[11] & 0x0F) << 8)
    ry = report[10] | ((report[11] & 0xF0) << 4)
    imu = []
    for s in range(3):
        o = 13 + 12 * s
        imu.append((_i16(report, o), _i16(report, o + 2), _i16(report, o + 4),
                    _i16(report, o + 6), _i16(report, o + 8), _i16(report, o + 10)))
    return {
        "dpad_down": bool(b3 & 0x01), "dpad_right": bool(b3 & 0x02),
        "dpad_left": bool(b3 & 0x04), "dpad_up": bool(b3 & 0x08),
        "minus": bool(b4 & 0x01), "plus": bool(b4 & 0x02),
        "r3": bool(b4 & 0x04), "l3": bool(b4 & 0x08),
        "home": bool(b4 & 0x10), "capture": bool(b4 & 0x20),
        "y": bool(b5 & 0x01), "x": bool(b5 & 0x02),
        "b": bool(b5 & 0x04), "a": bool(b5 & 0x08),
        "zr": bool(b5 & 0x10), "zl": bool(b5 & 0x20),
        "r": bool(b5 & 0x40), "l": bool(b5 & 0x80),
        "lx": lx, "ly": ly, "rx": rx, "ry": ry,
        "imu": imu, "timer": report[1], "battery": report[2],
    }


# --------------------------------------------------------------------------
# DSU (Cemuhook) 服务端
# --------------------------------------------------------------------------
DSU_PORT = 26760
PROTO_VERSION = 1001
MSG_VERSION = 0x100000
MSG_PORTS = 0x100001
MSG_PAD = 0x100002


def crc32_packet(pkt):
    return zlib.crc32(pkt) & 0xFFFFFFFF


def put_header(buf, msg_type, server_id):
    buf[0:4] = b"DSUS"
    struct.pack_into("<H", buf, 4, PROTO_VERSION)
    struct.pack_into("<H", buf, 6, len(buf) - 16)
    struct.pack_into("<I", buf, 8, 0)
    struct.pack_into("<I", buf, 12, server_id)
    struct.pack_into("<I", buf, 16, msg_type)


def finalize(buf):
    struct.pack_into("<I", buf, 8, 0)
    struct.pack_into("<I", buf, 8, crc32_packet(bytes(buf)))
    return bytes(buf)


def stick8(v12):
    return max(0, min(255, int(round(v12 * 255.0 / 4095.0))))


class Bridge:
    def __init__(self, cfg, verbose=False, do_init=False, rate=180, cfg_path=None,
                 port=DSU_PORT, profile_override=None, bind="127.0.0.1"):
        self.bind = bind
        self.port = port
        self.cfg = cfg
        self.base_path = cfg_path
        self.base_mtime = (os.path.getmtime(cfg_path)
                           if cfg_path and os.path.exists(cfg_path) else 0)
        self.profile_override = profile_override
        self.profile_path = None
        self.profile_mtime = 0
        self.cfg_path = cfg_path
        self.cfg_mtime = self.base_mtime
        self.verbose = verbose
        self.log_sink = None
        self.device_ids = ""
        self.device_product = ""
        self._thread = None
        self._reader_thread = None
        self.do_init = do_init
        self.rate = max(20, min(500, rate))
        self.server_id = int.from_bytes(os.urandom(4), "little")
        self.lock = threading.Lock()
        self.state = None
        self.last_report = 0.0
        self.pkt = 0
        self.clients = {}
        self.sock = None
        self.running = True
        self.hid = None
        self.frames = 0

    # ---------------- HID 读取 ----------------
    def open_device(self):
        for path, ids in find_hid_entries():
            try:
                dev = HidDevice(path)
            except OSError:
                continue
            if probe_030(dev, 0.45):
                self.device_ids = ids
                self.device_product = dev.product or ""
                self.log(f"使用设备: {ids}  [{dev.product or '?'}]  {path}")
                self.select_profile(ids, dev.product)
                return dev
            dev.close()
        return None

    def select_profile(self, ids, product=""):
        """先找「VID_PID + 产品串」的专属配置，再退回同 ID 的通用配置。"""
        if self.profile_override:
            cands = [self.profile_override]
        else:
            cands = profile_candidates(ids, product, os.path.dirname(self.base_path))
        for path in cands:
            if path and os.path.exists(path):
                self.profile_path = path
                try:
                    self.profile_mtime = os.path.getmtime(path)
                except OSError:
                    self.profile_mtime = 0
                self.log(f"设备配置: {path}")
                self.refresh_cfg(log_it=False)
                return
        self.profile_path = None
        self.log(f"没有 {ids} [{product or '?'}] 的专用配置，"
                 f"用 betop_config.json（可跑校准体感.bat 生成）")
        self.refresh_cfg(log_it=False)

    def refresh_cfg(self, log_it=True):
        cfg = load_cfg(self.base_path)
        if self.profile_path and os.path.exists(self.profile_path):
            cfg.update(read_cfg(self.profile_path))
        self.cfg = cfg
        if log_it:
            self.log("配置已热加载: " + json.dumps(cfg, ensure_ascii=False))

    def log(self, msg):
        line = time.strftime("[%H:%M:%S] ") + msg
        sink = self.log_sink
        if sink:
            try:
                sink(line)
                return
            except Exception:
                pass
        print(line, flush=True)

    def send_init(self):
        """参考 yuzu 的 Switch 手柄初始化序列(仅 --init 时使用)。"""
        seq = [
            bytes([0x80, 0x01]) + b"\x00" * 62,          # handshake
            bytes([0x80, 0x02]) + b"\x00" * 62,          # high speed
            bytes([0x80, 0x03]) + b"\x00" * 62,          # force USB
            bytes([0x80, 0x04]) + b"\x00" * 62,          # enable timeout
            bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x03, 0x30]),
            bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x40, 0x01]),
        ]
        for pkt in seq:
            ok, err = self.hid.write(pkt)
            if self.verbose:
                self.log(f"init 0x{pkt[1]:02x} ok={ok} err={err}")
            time.sleep(0.05)

    def reader(self):
        while self.running:
            dev = self.hid
            if dev is None:
                dev = self.open_device()
                if dev is None:
                    if self.running:
                        self.log("未找到手柄，2 秒后重试…")
                        time.sleep(2)
                    continue
                self.hid = dev
                if self.do_init:
                    try:
                        self.send_init()
                    except Exception as exc:
                        self.log(f"初始化失败: {exc}")
            try:
                r = dev.read(300)
            except OSError as exc:
                if not self.running:
                    break
                self.log(f"读失败: {exc}")
                try:
                    dev.close()
                except Exception:
                    pass
                if self.hid is dev:
                    self.hid = None
                time.sleep(0.5)
                continue
            if not r:
                continue
            d = decode(r)
            if not d:
                continue
            with self.lock:
                self.state = d
                self.last_report = time.perf_counter()
                self.frames += 1

    # ---------------- DSU ----------------
    def controller_info(self):
        mac = bytes.fromhex(self.cfg.get("mac", "000000000000"))
        return mac

    def build_ports_reply(self, slot):
        buf = bytearray(16 + 4 + 12)
        put_header(buf, MSG_PORTS, self.server_id)
        o = 20
        buf[o + 0] = slot
        buf[o + 1] = 2 if self.state else 0
        buf[o + 2] = 2          # 完整陀螺仪
        buf[o + 3] = 2          # 蓝牙(接收器)
        buf[o + 4:o + 10] = self.controller_info()
        buf[o + 10] = 5         # 电量满
        buf[o + 11] = 0
        return finalize(buf)

    def build_version_reply(self):
        buf = bytearray(16 + 4 + 2)
        put_header(buf, MSG_VERSION, self.server_id)
        struct.pack_into("<H", buf, 20, PROTO_VERSION)
        return finalize(buf)

    def build_pad(self, slot):
        with self.lock:
            st = self.state
            self.pkt = (self.pkt + 1) & 0xFFFFFFFF
            pkt = self.pkt
            last = self.last_report
        if st is None:
            return None
        c = self.cfg
        ax, ay, az, gx, gy, gz = st["imu"][0]
        # 加速度 g
        accel = [ax * SW_ACCEL_G, ay * SW_ACCEL_G, az * SW_ACCEL_G]
        # 陀螺仪 °/s
        gyro = [gx * SW_GYRO_DPS, gy * SW_GYRO_DPS, gz * SW_GYRO_DPS]
        # 应用轴映射/符号
        accel = [accel[i] * c["accel_sign"][i] for i in range(3)]
        gyro = [gyro[i] * c["gyro_sign"][i] for i in range(3)]
        accel = [accel[i] for i in c["accel_order"]]
        gyro = [gyro[i] for i in c["gyro_order"]]

        # 水平转向增益：只放大直读的偏航通道(w1 -> 游戏 Z)，不动俯仰/侧倾
        gyro[1] *= float(c.get("yaw_gain", 1.0))

        # 模拟新版游戏的 "Lean to turn"：把侧倾(roll)换算成绕世界竖直轴的转向。
        # 0.7.0-beta.1 没有这个选项，这里自己补上。
        # 用重力方向把世界竖直轴换算到游戏体内坐标，再叠加到角速度上。
        lean = float(c.get("lean_gain", 0.0))
        if lean:
            # 游戏体内坐标: X=右, Y=前, Z=上；DSU 加速度 a 对应 (a0, -a2, a1)
            ux, uy, uz = -accel[0], accel[2], -accel[1]
            n = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
            ux, uy, uz = ux / n, uy / n, uz / n
            omega = -lean * gyro[2]          # 右倾(正) -> 右转(负)
            dx, dy, dz = omega * ux, omega * uy, omega * uz
            gyro[0] += dx
            gyro[1] -= dz
            gyro[2] += dy

        lx = stick8(st["lx"])
        ly = stick8(st["ly"])
        rx = stick8(st["rx"])
        ry = stick8(st["ry"])
        if c.get("invert_stick_y", True):
            ly = 255 - ly
            ry = 255 - ry

        btn = 0
        btn |= 0x01 if st["y"] else 0
        btn |= 0x02 if st["b"] else 0
        btn |= 0x04 if st["a"] else 0
        btn |= 0x08 if st["x"] else 0
        btn |= 0x10 if st["r"] else 0
        btn |= 0x20 if st["l"] else 0
        btn |= 0x40 if st["zr"] else 0
        btn |= 0x80 if st["zl"] else 0

        dpad = 0
        dpad |= 0x01 if st["dpad_left"] else 0
        dpad |= 0x02 if st["dpad_down"] else 0
        dpad |= 0x04 if st["dpad_right"] else 0
        dpad |= 0x08 if st["dpad_up"] else 0
        dpad |= 0x20 if st["r3"] else 0
        dpad |= 0x40 if st["l3"] else 0

        buf = bytearray(100)
        put_header(buf, MSG_PAD, self.server_id)
        o = 20
        buf[o + 0] = slot
        buf[o + 1] = 2
        buf[o + 2] = 2
        buf[o + 3] = 2
        buf[o + 4:o + 10] = self.controller_info()
        buf[o + 10] = 0x05
        buf[o + 11] = 1
        struct.pack_into("<I", buf, o + 12, pkt)
        buf[o + 16] = dpad
        buf[o + 17] = btn
        buf[o + 18] = 1 if st["home"] else 0
        buf[o + 19] = 0
        buf[o + 20] = lx
        buf[o + 21] = ly
        buf[o + 22] = rx
        buf[o + 23] = ry
        # 模拟量按键: Y B A X R1 L1 R2 L2
        ana = [255 if st["y"] else 0, 255 if st["b"] else 0,
               255 if st["a"] else 0, 255 if st["x"] else 0,
               255 if st["r"] else 0, 255 if st["l"] else 0,
               255 if st["zr"] else 0, 255 if st["zl"] else 0]
        struct.pack_into("<8B", buf, o + 24, *ana)
        struct.pack_into("<Q", buf, o + 48, int(time.perf_counter() * 1_000_000) & 0xFFFFFFFFFFFFFFFF)
        struct.pack_into("<3f", buf, o + 56, accel[0], accel[1], accel[2])
        struct.pack_into("<3f", buf, o + 68, gyro[0], gyro[1], gyro[2])
        return finalize(buf)

    def serve(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Windows: 客户端关闭后不要再把 ICMP 不可达变成 ConnectionReset
        try:
            sock.ioctl(getattr(socket, "SIO_UDP_CONNRESET", 0x9800000C), False)
        except Exception:
            pass
        sock.bind((self.bind, self.port))
        sock.settimeout(0.001)
        self.sock = sock
        self.log(f"DSU 服务已监听 {self.bind}:{self.port}")

        # Windows 默认计时器精度约 15.6ms，socket 的 1~2ms 超时会被向上取整，
        # 导致发送节奏被拖到 ~60Hz。提到 1ms 才能稳定跑满目标频率。
        timer_raised = False
        try:
            winmm = ctypes.WinDLL("winmm")
            winmm.timeBeginPeriod(1)
            timer_raised = True
        except Exception:
            pass

        period = 1.0 / self.rate
        next_send = time.perf_counter()
        last_stat = time.perf_counter()

        try:
            while self.running:
                try:
                    data, addr = sock.recvfrom(2048)
                except socket.timeout:
                    data = None
                except OSError:
                    # 客户端忽然消失 / socket 被关闭
                    data = None
                if self.sock is not sock or not self.running:
                    break
                if data and len(data) >= 20:
                    self.handle_request(data, addr)

                now = time.perf_counter()
                if now >= next_send:
                    # 落后太多时不要补发一串，直接对齐当前时间
                    if now - next_send > 0.1:
                        next_send = now
                    next_send += period
                    self.push_clients(now)
                    if now - last_stat > 5.0:
                        last_stat = now
                        with self.lock:
                            fr, lr = self.frames, self.last_report
                        age = (time.perf_counter() - lr) if lr else -1
                        self.log(f"帧={fr} 客户端={len(self.clients)} "
                             f"数据年龄={age:.2f}s")
                    changed = False
                    if self.base_path:
                        try:
                            m = os.path.getmtime(self.base_path)
                            if m != self.base_mtime:
                                self.base_mtime = m
                                changed = True
                        except OSError:
                            pass
                    if self.profile_path:
                        try:
                            m = os.path.getmtime(self.profile_path)
                            if m != self.profile_mtime:
                                self.profile_mtime = m
                                changed = True
                        except OSError:
                            pass
                    if changed:
                        self.refresh_cfg()
        finally:
            if timer_raised:
                try:
                    ctypes.WinDLL("winmm").timeEndPeriod(1)
                except Exception:
                    pass

    def push_clients(self, now):
        if not self.clients:
            return
        pkt = self.build_pad(0)
        if pkt is None:
            return
        dead = [a for a, t in self.clients.items() if now - t > 5.0]
        for a in dead:
            del self.clients[a]
        for a in list(self.clients):
            try:
                if self.sock is not None:
                    self.sock.sendto(pkt, a)
            except OSError:
                pass

    def handle_request(self, data, addr):
        if data[0:4] != b"DSUC":
            return
        if self.sock is None:
            return
        msg_type = struct.unpack_from("<I", data, 16)[0]
        if msg_type == MSG_VERSION:
            self.sock.sendto(self.build_version_reply(), addr)
            if self.verbose:
                self.log(f"版本请求 <- {addr}")
        elif msg_type == MSG_PORTS:
            count = struct.unpack_from("<I", data, 20)[0]
            for i in range(min(count, 4)):
                slot = data[24 + i]
                self.sock.sendto(self.build_ports_reply(slot), addr)
            if self.verbose:
                self.log(f"端口列表 <- {addr}")
        elif msg_type == MSG_PAD:
            self.clients[addr] = time.perf_counter()
            if self.verbose:
                self.log(f"订阅体感 <- {addr}")
        elif msg_type in (0x110001, 0x110002):
            pass

    def run(self):
        self._reader_thread = threading.Thread(target=self.reader, daemon=True)
        self._reader_thread.start()
        try:
            self.serve()
        except KeyboardInterrupt:
            pass
        finally:
            self.running = False
            if self.hid:
                try:
                    self.hid.close()
                except Exception:
                    pass
                self.hid = None

    # ---------------- GUI 用的生命周期接口 ----------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        if self._reader_thread and self._reader_thread.is_alive():
            self.stop()
        self.running = True
        self.state = None
        self.clients.clear()
        self.sock = None
        self.hid = None
        self._thread = threading.Thread(target=self._run_guarded, daemon=True)
        self._thread.start()

    def _run_guarded(self):
        try:
            self.run()
        except Exception as exc:  # 端口占用等
            self.running = False
            self.log(f"体感桥异常退出: {exc}")

    def stop(self):
        self.running = False
        sock = self.sock
        self.sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        hid = self.hid
        self.hid = None
        if hid is not None:
            try:
                hid.close()
            except Exception:
                pass
        for th in (self._thread, self._reader_thread):
            if th is not None and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=2.5)
        self.clients.clear()
        self.state = None
        self.last_report = 0.0

    def status(self):
        with self.lock:
            frames = self.frames
            last = self.last_report
        alive = self._thread is not None and self._thread.is_alive()
        return {
            "running": bool(alive),
            "port": self.port,
            "device": self.device_ids,
            "product": self.device_product,
            "profile": (os.path.basename(self.profile_path)
                        if self.profile_path else "(通用配置)"),
            "clients": len(self.clients),
            "frames": frames,
            "age": (time.perf_counter() - last) if last else None,
        }


DEFAULT_CFG = {
    # 默认按 Switch 规范轴向：X 右、Y 前、Z 上（多数正规 Switch 手柄如此）。
    # 游戏侧把包里的 (pitch,yaw,roll) 变成 (w0, w2, -w1)，
    # 所以发 (gx, -gz, gy) 后游戏拿到 (right, forward, up)。
    "gyro_sign": [1, 1, -1],
    "gyro_order": [0, 2, 1],
    # 加速度发“重力方向”，平放 = (0,-1,0)
    "accel_sign": [-1, 1, -1],
    "accel_order": [0, 2, 1],
    # 水平转向增益（规范的 Switch 手柄偏航幅度正常，保持 1.0）
    "yaw_gain": 1.0,
    # 新版游戏自带「倾斜转向」；只有旧版 SavageWind 需要桥来模拟
    "lean_gain": 0.0,
    "invert_stick_y": True,
    "mac": "000000000000",
}


def read_cfg(path):
    """读一个 JSON 配置；不存在或坏了就返回空 dict。"""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"[cfg] 读取配置失败 {path}: {exc}")
        return {}


def load_cfg(path):
    cfg = dict(DEFAULT_CFG)
    cfg.update(read_cfg(path))
    return cfg


def profile_candidates(ids, product, base_dir):
    """按「VID_PID + 产品串」→「VID_PID」的顺序给出候选 profile 路径。"""
    out = []
    if not ids or not ids.upper().startswith("VID_"):
        return out
    base = ids.replace("&", "_").replace(" ", "")
    if product:
        out.append(os.path.join(base_dir, "profiles", f"{base}__{_slug(product)}.json"))
    out.append(os.path.join(base_dir, "profiles", f"{base}.json"))
    return out


def profile_path_for(ids, base_dir):
    """兼容旧接口：只按 VID/PID 拼路径。"""
    cands = profile_candidates(ids, "", base_dir)
    return cands[0] if cands else None


def main():
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(
        description="把 Switch 模式手柄的原生 IMU 通过 DSU(Cemuhook) 提供给游戏/模拟器")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(
        os.path.abspath(__file__)), "betop_config.json"))
    ap.add_argument("--profile", default=None,
                    help="手动指定设备配置（默认按 VID/PID 自动找 profiles/）")
    ap.add_argument("--rate", type=int, default=180)
    ap.add_argument("--port", type=int, default=DSU_PORT, help="DSU 端口，默认 26760")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="监听地址，默认 127.0.0.1（仅本机）；需要局域网时用 0.0.0.0")
    ap.add_argument("--init", action="store_true", help="主动发送手柄初始化序列")
    ap.add_argument("--list", action="store_true", help="列出 HID 设备并标出可用的手柄")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if args.list:
        list_devices()
        return

    cfg = load_cfg(args.config)
    bridge = Bridge(cfg, verbose=args.verbose, do_init=args.init, rate=args.rate,
                    cfg_path=args.config, port=args.port,
                    profile_override=args.profile, bind=args.bind)
    print("Switch 手柄体感桥 (DSU) — Ctrl+C 退出")
    bridge.run()


if __name__ == "__main__":
    main()
