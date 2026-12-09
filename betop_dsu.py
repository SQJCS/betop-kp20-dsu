# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""北通鲲鹏20 (NS 模式) -> DSU(Cemuhook) 体感适配桥。

原理
----
鲲鹏20 在 Switch（NS）模式下会把 IMU(陀螺仪+加速度计) 数据放进 HID 的
0x30 报文里(每帧 3 组采样)。Windows 上 SDL 能认出这只"假 Switch Pro"，
但各家模拟器/移植版经由 SDL 的 motion 通道读不稳(表现为体感完全没反应)。
旧版 yuzu 直接操作 HID（不经过 SDL），所以能用。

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
import hashlib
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
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.OpenProcess.restype = wt.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                           ctypes.POINTER(wt.DWORD)]
k32.QueryFullProcessImageNameW.restype = wt.BOOL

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


def _hid_serial(handle):
    """读设备序列号（很多 Switch 手柄返回蓝牙 MAC），作为唯一键。"""
    buf = ctypes.create_unicode_buffer(256)
    try:
        ok = hid_dll.HidD_GetSerialNumberString(
            handle, ctypes.cast(buf, ctypes.c_void_p), ctypes.sizeof(buf))
    except Exception:
        return ""
    return buf.value.strip() if ok else ""


def _slug(s, limit=40):
    s = re.sub(r"[^0-9A-Za-z._-]+", "_", (s or "").strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:limit]


# ---------------- DSU 客户端进程识别（按 UDP 端口反查） ----------------
class _UDPROW(ctypes.Structure):
    _fields_ = [("dwLocalAddr", wt.DWORD), ("dwLocalPort", wt.DWORD),
                ("dwOwningPid", wt.DWORD)]


def udp_port_owners():
    """返回 {本地UDP端口: PID}；失败时返回空 dict。"""
    try:
        iphlp = ctypes.WinDLL("iphlpapi")
    except OSError:
        return {}
    iphlp.GetExtendedUdpTable.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(wt.DWORD), wt.BOOL,
                                          wt.DWORD, wt.DWORD, wt.DWORD]
    iphlp.GetExtendedUdpTable.restype = wt.DWORD
    size = wt.DWORD(0)
    AF_INET, UDP_TABLE_OWNER_PID = 2, 1
    iphlp.GetExtendedUdpTable(None, ctypes.byref(size), False, AF_INET,
                              UDP_TABLE_OWNER_PID, 0)
    if not size.value:
        return {}
    buf = ctypes.create_string_buffer(size.value)
    if iphlp.GetExtendedUdpTable(buf, ctypes.byref(size), False, AF_INET,
                                 UDP_TABLE_OWNER_PID, 0) != 0:
        return {}
    count = ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0]
    base = ctypes.addressof(buf) + ctypes.sizeof(wt.DWORD)
    rows = ctypes.cast(base, ctypes.POINTER(_UDPROW))
    out = {}
    for i in range(count):
        raw = int(rows[i].dwLocalPort) & 0xFFFF
        port = ((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF)
        out[port] = int(rows[i].dwOwningPid)
    return out


def process_name(pid):
    """PID -> 进程名（不含路径）。"""
    if not pid:
        return ""
    try:
        hp = k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not hp:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            if k32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(hp)
    except Exception:
        pass
    return ""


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


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wt.USHORT), ("UsagePage", wt.USHORT),
        ("InputReportByteLength", wt.USHORT),
        ("OutputReportByteLength", wt.USHORT),
        ("FeatureReportByteLength", wt.USHORT),
        ("Reserved", wt.USHORT * 17),
        ("NumberLinkCollectionNodes", wt.USHORT),
        ("NumberInputButtonCaps", wt.USHORT), ("NumberInputValueCaps", wt.USHORT),
        ("NumberInputDataIndices", wt.USHORT),
        ("NumberOutputButtonCaps", wt.USHORT), ("NumberOutputValueCaps", wt.USHORT),
        ("NumberOutputDataIndices", wt.USHORT),
        ("NumberFeatureButtonCaps", wt.USHORT), ("NumberFeatureValueCaps", wt.USHORT),
        ("NumberFeatureDataIndices", wt.USHORT),
    ]


hid = ctypes.WinDLL("hid")
hid.HidD_GetPreparsedData.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid.HidD_GetPreparsedData.restype = wt.BOOL
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = wt.LONG
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidD_FreePreparsedData.restype = wt.BOOL
hid.HidD_GetSerialNumberString.argtypes = [wt.HANDLE, wt.LPWSTR, wt.ULONG]
hid.HidD_GetSerialNumberString.restype = wt.BOOL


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
        # 写操作单独一个 OVERLAPPED：FILE_FLAG_OVERLAPPED 句柄不能把 NULL 传给 WriteFile
        self.wev = k32.CreateEventW(None, True, False, None)
        self.wov = OVERLAPPED()
        self.wov.hEvent = self.wev
        self.last_write_len = 0
        # 按设备描述符取输入/输出报文长度：USB 常 64，蓝牙 49 或 362。
        # 写长度不匹配会直接 err=87（参数错误），所以必须对齐。
        self.in_len = 0
        self.out_len = 0
        try:
            pp = ctypes.c_void_p()
            if hid.HidD_GetPreparsedData(self.h, ctypes.byref(pp)):
                caps = HIDP_CAPS()
                if hid.HidP_GetCaps(pp, ctypes.byref(caps)) >= 0:
                    self.in_len = int(caps.InputReportByteLength)
                    self.out_len = int(caps.OutputReportByteLength)
                hid.HidD_FreePreparsedData(pp)
        except Exception:
            pass
        size = max(1024, self.in_len)
        self.buf = (ctypes.c_ubyte * size)()
        self.nref = wt.DWORD(0)
        self.product = _hid_product_string(self.h)
        self.serial = _hid_serial(self.h)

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

    def write(self, data, timeout_ms=500):
        out = bytes(data)
        if self.out_len:
            if len(out) > self.out_len:
                out = out[:self.out_len]
            elif len(out) < self.out_len:
                out = out + b"\x00" * (self.out_len - len(out))
        buf = (ctypes.c_ubyte * len(out))(*out)
        n = wt.DWORD(0)
        k32.ResetEvent(self.wev)
        self.wov.Offset = 0
        self.wov.OffsetHigh = 0
        ok = k32.WriteFile(self.h, buf, len(out), ctypes.byref(n),
                           ctypes.byref(self.wov))
        if ok:
            self.last_write_len = n.value
            return True, 0
        err = ctypes.get_last_error()
        if err != ERROR_IO_PENDING:
            return False, err
        if k32.WaitForSingleObject(self.wev, timeout_ms) != 0:
            k32.CancelIoEx(self.h, ctypes.byref(self.wov))
            k32.WaitForSingleObject(self.wev, timeout_ms)
            return False, 1460
        nn = wt.DWORD(0)
        if not k32.GetOverlappedResult(self.h, ctypes.byref(self.wov),
                                       ctypes.byref(nn), False):
            return False, ctypes.get_last_error()
        self.last_write_len = nn.value
        return True, 0

    def close(self):
        try:
            k32.CloseHandle(self.h)
        except Exception:
            pass
        try:
            k32.CloseHandle(self.wev)
        except Exception:
            pass


# --------------------------------------------------------------------------
# Switch 0x30 报文解码
# --------------------------------------------------------------------------
SW_ACCEL_G = 1.0 / 4096.0          # 4096 LSB ≈ 1 g
SW_GYRO_DPS = 2000.0 / 32767.0     # 默认 ±2000 °/s；per-profile 用 gyro_dps 覆盖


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


def _guid_str(g):
    d = list(g.Data4)
    return "{%08X-%04X-%04X-%02X%02X-%02X%02X%02X%02X%02X%02X}" % (
        g.Data1, g.Data2, g.Data3, d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7])


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", wt.DWORD)]


_CONTAINER_KEY = _DEVPROPKEY()
_CONTAINER_KEY.fmtid = _GUID(
    0x8C7ED206, 0x3F8A, 0x4827,
    (wt.BYTE * 8)(0xB3, 0xAB, 0xAE, 0x9E, 0x1F, 0xAE, 0xFC, 0x6C))
_CONTAINER_KEY.pid = 2

try:
    _cfg = ctypes.WinDLL("cfgmgr32")
    _cfg.CM_Get_Device_Interface_PropertyW.argtypes = [
        wt.LPCWSTR, ctypes.POINTER(_DEVPROPKEY), ctypes.POINTER(wt.ULONG),
        ctypes.c_void_p, ctypes.POINTER(wt.ULONG), wt.ULONG]
    _cfg.CM_Get_Device_Interface_PropertyW.restype = wt.ULONG
except OSError:
    _cfg = None


def device_container_id(path):
    """设备容器 ID（跨 USB 端口稳定），失败返回空串。"""
    if not _cfg or not path:
        return ""
    buf = (ctypes.c_ubyte * 16)()
    size = wt.ULONG(16)
    ptype = wt.ULONG(0)
    try:
        ret = _cfg.CM_Get_Device_Interface_PropertyW(
            path, ctypes.byref(_CONTAINER_KEY), ctypes.byref(ptype),
            buf, ctypes.byref(size), 0)
    except Exception:
        return ""
    if ret != 0 or size.value < 16:
        return ""
    return _guid_str(_GUID.from_buffer_copy(bytes(buf)))


_CID_RE = re.compile(r"CID:\{([0-9A-Fa-f-]{20,})\}")
_SN_RE = re.compile(r"SN:([0-9A-Za-z]{6,})")
_PATH_KEY_RE = re.compile(r"PATH:([0-9A-Za-z]{6,})")
_HID_PATH_RE = re.compile(r"\\\\\?\\hid#[^\s|]+", re.IGNORECASE)
_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'<>|]+")


def _short_hash(value):
    return hashlib.sha1(value.encode("utf-8", "ignore")).hexdigest()[:6]


def mask_sensitive(text):
    """把设备唯一标识与本机绝对路径替换成短哈希/占位符，供日志使用。"""
    text = str(text)
    text = _CID_RE.sub(lambda m: "CID:{#%s}" % _short_hash(m.group(1)), text)
    text = _SN_RE.sub(lambda m: "SN:#%s" % _short_hash(m.group(1)), text)
    text = _PATH_KEY_RE.sub(lambda m: "PATH:#%s" % _short_hash(m.group(1)), text)
    text = _HID_PATH_RE.sub("<hid-path>", text)
    text = _ABS_PATH_RE.sub("<path>", text)
    return text


def model_key(ids, product):
    """同型号键：VID/PID + 产品名（不含 CID/序列号）。"""
    return f"{ids}|{product or '?'}"


def device_key(ids, dev):
    """设备唯一键：优先序列号；没有序列号时用路径哈希兜底。

    ids 在某些设备上是完整路径，这里统一归一化成 VID_xxxx&PID_xxxx，
    避免把会变的实例路径写进键里。
    """
    import re
    path = getattr(dev, "path", "") or ""
    m = re.search(r"vid[&_]([0-9a-fA-F]+)[&_]pid[&_]([0-9a-fA-F]+)", path, re.I)
    if m:
        vid = m.group(1)[-4:].upper()
        pid = m.group(2)[-4:].upper()
        vidpid = f"VID_{vid}&PID_{pid}"
    else:
        vidpid = ids.split("|")[0]
    product = getattr(dev, "product", "") or ""
    serial = (getattr(dev, "serial", "") or "").strip()
    if serial:
        return f"{vidpid}|{product}|SN:{serial}"
    cid = device_container_id(path)
    if cid:
        return f"{vidpid}|{product}|CID:{cid}"
    h = hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]
    return f"{vidpid}|{product}|PATH:{h}"


class Pad:
    """一只 Switch 手柄，占用一个 DSU 槽位（0~3）。"""

    def __init__(self, slot, path, ids, product):
        self.slot = slot
        self.path = path
        self.ids = ids
        self.product = product or ""
        self.dev = None
        self.state = None
        self.last = 0.0
        self.frames = 0
        self.cfg = {}
        self.profile_path = None
        self.axis_matrix = None
        self.axis_order = None
        self.axis_sign = None
        self.profile_mtime = 0.0
        self.thread = None
        self.active = True
        self.born = time.perf_counter()
        self.smooth = None
        self.bias = None
        self.bias_sum = [0.0, 0.0, 0.0]
        self.bias_n = 0
        self.key = ""
        self.lock = threading.Lock()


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
        self.verbose = verbose
        self.log_sink = None
        self.rate = max(20, min(500, rate))
        self.server_id = int.from_bytes(os.urandom(4), "little")
        self.lock = threading.Lock()
        self.pads = []
        self.pads_lock = threading.Lock()
        self.clients = {}          # addr -> (slot, last_seen)
        self.pkt = 0
        self.sock = None
        self.running = False
        self._thread = None
        self._manager_thread = None
        self.seen = {}             # path -> (is_switch, last_probe)
        self.do_init = do_init
        self.game_dir = os.path.join(os.path.dirname(cfg_path), "games") if cfg_path else ""
        self.games = {}            # 游戏名 -> (cfg, mtime)
        self.pid_cache = {}        # 客户端端口 -> (游戏名, 时间)
        self.gains_path = (os.path.join(os.path.dirname(cfg_path), "slot_gains.json")
                           if cfg_path else "")
        self.aliases_path = (os.path.join(os.path.dirname(cfg_path), "aliases.json")
                             if cfg_path else "")
        self.aliases = read_cfg(self.aliases_path) if self.aliases_path else {}
        self.devices_path = (os.path.join(os.path.dirname(cfg_path), "devices.json")
                             if cfg_path else "")
        self.devices = read_cfg(self.devices_path) if self.devices_path else {}
        self.axis_models_path = (os.path.join(os.path.dirname(cfg_path), "axis_models.json")
                                 if cfg_path else "")
        self.axis_models = read_cfg(self.axis_models_path) if self.axis_models_path else {}
        self.calibrations = {}   # key -> 自动量程校验采集状态
        # 清掉早期版本用完整设备路径做键的条目
        bad = [k for k in list(self.devices) if k.startswith("\\\\?\\hid")]
        for k in bad:
            self.devices.pop(k, None)
        if bad:
            self._save_devices()
        self.prune_devices()
        self._migrated = False
        self.slot_gains = read_cfg(self.gains_path) if self.gains_path else {}

    # ---------------- 日志 ----------------
    def log(self, msg):
        line = time.strftime("[%H:%M:%S] ") + mask_sensitive(msg)
        sink = self.log_sink
        if sink:
            try:
                sink(line)
                return
            except Exception:
                pass
        print(line, flush=True)

    # ---------------- 设备管理 ----------------
    def pad_cfg_for(self, ids, product):
        """通用配置 + 该设备 profile（VID/PID + 产品串）。"""
        cfg = dict(self.cfg)
        prof = None
        for cand in profile_candidates(ids, product, os.path.dirname(self.base_path)):
            if cand and os.path.exists(cand):
                prof = cand
                cfg.update(read_cfg(cand))
                break
        return cfg, prof

    def pad_by_slot(self, slot):
        with self.pads_lock:
            for pad in self.pads:
                if pad.slot == slot:
                    return pad
        return None

    def add_pad(self, path, ids, dev):
        with self.pads_lock:
            used = {p.slot for p in self.pads}
            slot = next((s for s in range(4) if s not in used), None)
            if slot is None:
                dev.close()
                return
            cfg, prof = self.pad_cfg_for(ids, dev.product)
            pad = Pad(slot, path, ids, dev.product)
            pad.key = device_key(ids, dev)
            pad.dev = dev
            pad.cfg = cfg
            pad.profile_path = prof
            _e = (self.devices.get(pad.key) or {}) if self.devices else {}
            pad.axis_matrix = _e.get("axis_matrix")
            pad.axis_order = _e.get("axis_order")
            pad.axis_sign = _e.get("axis_sign")
            st = dict(_e.get("settings") or {})
            if "lean_comp" not in st:
                st["lean_comp"] = float(cfg.get("lean_comp", 0.0))
            if "yaw_comp" not in st:
                st["yaw_comp"] = float(cfg.get("yaw_comp", 0.0))
            if "yaw_abs_comp" not in st:
                st["yaw_abs_comp"] = float(cfg.get("yaw_abs_comp", 0.0))
            if "gyro_dps" not in st:
                st["gyro_dps"] = float(cfg.get("gyro_dps", 2000.0))
            if "smooth" not in st:
                st["smooth"] = float(cfg.get("smooth", 0.0))
            if st != (_e.get("settings") or {}):
                _e = dict(_e)
                _e["settings"] = st
                self.devices[pad.key] = _e
            if prof:
                try:
                    pad.profile_mtime = os.path.getmtime(prof)
                except OSError:
                    pass
            self.pads.append(pad)
            pad.thread = threading.Thread(target=self.pad_reader, args=(pad,),
                                          daemon=True)
            pad.thread.start()
            try:
                self.adopt_device(pad)
            except Exception:
                pass
        self.log(f"手柄{slot + 1}: {pad.product or ids}  key={pad.key}" +
                 (f"  配置: {os.path.basename(prof)}" if prof else "  配置: 通用"))

    def drop_pad(self, pad):
        pad.active = False
        with self.pads_lock:
            if pad in self.pads:
                self.pads.remove(pad)
        dev = pad.dev
        pad.dev = None
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
        if (pad.thread is not None and pad.thread.is_alive()
                and pad.thread is not threading.current_thread()):
            pad.thread.join(timeout=1.5)
        self.log(f"手柄{pad.slot + 1} 已断开")

    def manager(self):
        while self.running:
            try:
                entries = find_hid_entries()
            except Exception:
                entries = []
            present = {path for path, _ in entries}
            with self.pads_lock:
                pads = list(self.pads)
            now = time.perf_counter()
            for pad in pads:
                if pad.path not in present:
                    self.drop_pad(pad)
                    continue
                ref = pad.last or pad.born
                if now - ref > 5.0:
                    self.log(f"手柄{pad.slot + 1} 已 5 秒无数据，释放槽位")
                    self.drop_pad(pad)
            for path, ids in entries:
                if not self.running:
                    break
                with self.pads_lock:
                    if len(self.pads) >= 4:
                        break
                    if any(p.path == path for p in self.pads):
                        continue
                now = time.perf_counter()
                ok, ts = self.seen.get(path, (False, 0.0))
                if not ok and now - ts < 3.0:
                    continue
                try:
                    dev = HidDevice(path)
                except OSError:
                    self.seen[path] = (False, now)
                    continue
                if not probe_030(dev, 0.25):
                    dev.close()
                    self.seen[path] = (False, now)
                    continue
                self.seen[path] = (True, now)
                if self.do_init:
                    try:
                        self.send_init(dev)
                    except Exception as exc:
                        self.log(f"初始化失败: {exc}")
                self.add_pad(path, ids, dev)
            time.sleep(0.8)

    def pad_reader(self, pad):
        while self.running and pad.active:
            dev = pad.dev
            if dev is None:
                try:
                    dev = HidDevice(pad.path)
                except OSError:
                    time.sleep(1.0)
                    continue
                pad.dev = dev
            try:
                r = dev.read(300)
            except OSError as exc:
                if not pad.active or not self.running:
                    break
                self.log(f"手柄{pad.slot + 1} 读失败: {exc}")
                try:
                    dev.close()
                except Exception:
                    pass
                if pad.dev is dev:
                    pad.dev = None
                time.sleep(0.5)
                continue
            if not r:
                continue
            d = decode(r)
            if not d:
                continue
            with pad.lock:
                pad.state = d
                pad.last = time.perf_counter()
                pad.frames += 1
            if getattr(pad, "key", "") in self.calibrations:
                self._calib_feed(pad, d)

    def send_init(self, dev):
        """参考 yuzu 的 Switch 手柄初始化序列(仅 --init 时使用)。"""
        seq = [
            bytes([0x80, 0x01]) + b"\x00" * 62,
            bytes([0x80, 0x02]) + b"\x00" * 62,
            bytes([0x80, 0x03]) + b"\x00" * 62,
            bytes([0x80, 0x04]) + b"\x00" * 62,
            bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x03, 0x30]),
            bytes([0x01, 0x00, 0x01, 0x40, 0x40, 0x00, 0x01, 0x40, 0x40, 0x40, 0x01]),
        ]
        for pkt in seq:
            ok, err = dev.write(pkt)
            if self.verbose:
                self.log(f"init 0x{pkt[1]:02x} ok={ok} err={err}")
            time.sleep(0.05)

    DEVICE_DEFAULTS = {
        "pitch_gain": 1.0, "yaw_gain": 1.0,
        "pitch_up_gain": 1.0, "pitch_down_gain": 1.0,
        "pitch_zero_deg": 0.0, "smooth": 0.0,
        "gyro_dps": 2000.0, "lean_comp": 0.0, "yaw_comp": 0.0, "yaw_abs_comp": 0.0,
    }
    DEVICE_RANGES = {
        "pitch_gain": (0.2, 3.0), "yaw_gain": (0.2, 3.0),
        "pitch_up_gain": (0.2, 3.0), "pitch_down_gain": (0.2, 3.0),
        "pitch_zero_deg": (-90.0, 90.0), "smooth": (0.0, 0.95),
        "gyro_dps": (0.0, 4000.0), "lean_comp": (-1.5, 1.5), "yaw_comp": (-0.5, 0.5), "yaw_abs_comp": (-0.5, 0.5),
    }
    # 兼容旧名
    SLOT_DEFAULTS = DEVICE_DEFAULTS
    SLOT_RANGES = DEVICE_RANGES

    # ---------------- 设备配置（按设备唯一键，而不是槽位） ----------------
    def device_conf(self, key):
        cfg = dict(self.DEVICE_DEFAULTS)
        saved = ((self.devices.get(key) or {}).get("settings") or {}) if key else {}
        for k in self.DEVICE_DEFAULTS:
            if k in saved:
                try:
                    cfg[k] = float(saved[k])
                except (TypeError, ValueError):
                    pass
        return cfg

    def device_alias(self, key):
        return str((self.devices.get(key) or {}).get("alias", "")) if key else ""

    def prune_devices(self, days=90):
        """为旧条目补 last_seen，并清理长期未使用的设备记录。"""
        if not isinstance(self.devices, dict):
            return
        now = time.time()
        changed = False
        removed = 0
        for key in list(self.devices):
            entry = self.devices.get(key)
            if not isinstance(entry, dict):
                self.devices.pop(key, None)
                changed = True
                continue
            seen = entry.get("last_seen")
            if not isinstance(seen, (int, float)):
                entry["last_seen"] = now
                changed = True
            elif now - seen > days * 86400:
                self.devices.pop(key, None)
                changed = True
                removed += 1
        if changed:
            self._save_devices()
        if removed:
            self.log(f"已清理 {removed} 台超过 {days} 天未使用的设备")

    def _save_devices(self):
        if not self.devices_path or not self.devices:
            return
        tmp = self.devices_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.devices, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, self.devices_path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def reset_device_calibration(self, key):
        """清除轴向标定、两个补偿和量程，恢复内置默认。"""
        entry = dict(self.devices.get(key) or {})
        for k in ("axis_matrix", "axis_order", "axis_sign"):
            entry.pop(k, None)
        st = dict(entry.get("settings") or {})
        st["lean_comp"] = 0.0
        st["yaw_comp"] = 0.0
        st["gyro_dps"] = 0.0
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    st["lean_comp"] = float(pad.cfg.get("lean_comp", 0.0))
                    st["yaw_comp"] = float(pad.cfg.get("yaw_comp", 0.0))
                    st["gyro_dps"] = float(pad.cfg.get("gyro_dps", 2000.0))
                    break
        entry["settings"] = st
        self.devices[key] = entry
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    pad.axis_matrix = None
                    pad.axis_order = None
                    pad.axis_sign = None
                    break
        return True

    def reset_all_calibrations(self):
        keys = self.connected_keys()
        for key in keys:
            self.reset_device_calibration(key)
        return len(keys)

    def reseed_device_defaults(self, key):
        entry = dict(self.devices.get(key) or {})
        st = dict(entry.get("settings") or {})
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    st["lean_comp"] = float(pad.cfg.get("lean_comp", 0.0))
                    st["gyro_dps"] = float(pad.cfg.get("gyro_dps", 2000.0))
                    break
        entry["settings"] = st
        self.devices[key] = entry

    def effective_lean_comp(self, key):
        return float(((self.devices.get(key) or {}).get("settings") or {}).get("lean_comp") or 0.0)

    def effective_gyro_dps(self, key):
        val = float(((self.devices.get(key) or {}).get("settings") or {}).get("gyro_dps") or 0.0)
        if val > 0:
            return val
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    return float(pad.cfg.get("gyro_dps", 2000.0))
        return 2000.0

    def set_device_setting(self, key, name, value, save=False):
        if not key or name not in self.DEVICE_RANGES:
            return None
        lo, hi = self.DEVICE_RANGES[name]
        try:
            value = max(lo, min(hi, float(value)))
        except (TypeError, ValueError):
            return None
        value = round(value, 1) if name == "pitch_zero_deg" else round(value, 2)
        entry = dict(self.devices.get(key) or {})
        settings = dict(entry.get("settings") or {})
        settings[name] = value
        entry["settings"] = settings
        self.devices[key] = entry
        if save:
            self._save_devices()
        return value

    def reset_device_settings(self, key):
        """把滑动条参数恢复为内置预设（没有预设时用程序默认）。"""
        st = dict(self.DEVICE_DEFAULTS)
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    for k in st:
                        if k in pad.cfg:
                            st[k] = pad.cfg[k]
                    break
        entry = dict(self.devices.get(key) or {})
        entry["settings"] = st
        self.devices[key] = entry
        return st

    def reset_all_devices(self):
        """把当前所有已连接设备的参数恢复默认（新建方案时用）。"""
        keys = self.connected_keys()
        for key in keys:
            self.reset_device_settings(key)
        if keys:
            self.log(f"已重置 {len(keys)} 台设备的参数（保存方案后生效）")
        return keys

    # ---------------------------------------------------------------- 自动量程校验
    def cancel_gyro_calib(self, key=None):
        if key is None:
            self.calibrations.clear()
        else:
            self.calibrations.pop(key, None)

    def start_gyro_calib(self, key):
        """开始一次量程校验：先清空缓冲，随后用 calib_capture 分轴采集。"""
        self.calibrations[key] = {
            "t0": time.perf_counter(), "rows": [], "last": 0.0,
            "active": False, "end": 0.0, "done": None,
        }

    def calib_capture(self, key, seconds=10.0):
        c = self.calibrations.get(key)
        if not c:
            return
        c["active"] = True
        c["end"] = time.perf_counter() + float(seconds)
        c.setdefault("segments", []).append([])

    def finish_gyro_calib(self, key, done=None):
        c = self.calibrations.pop(key, None)
        if not c:
            return
        dps = None
        try:
            dps = self._solve_gyro_scale(c["rows"])
        except Exception:
            dps = None
        if dps:
            # 合理性保护：与当前有效量程偏差过大则不采用
            base = float(((self.devices.get(key) or {}).get("settings") or {}).get("gyro_dps") or 0.0)
            if base <= 0:
                with self.pads_lock:
                    for p in self.pads:
                        if getattr(p, "key", "") == key:
                            base = float(p.cfg.get("gyro_dps", 0.0))
                            break
            if base and not (0.75 * base <= dps <= 1.33 * base):
                dps = None
        if dps:
            self.set_device_setting(key, "gyro_dps", dps, save=False)
        if done:
            try:
                done(dps)
            except Exception:
                pass

    def _calib_feed(self, pad, d):
        key = getattr(pad, "key", "")
        c = self.calibrations.get(key)
        if not c or not c.get("active"):
            return
        now = time.perf_counter()
        if now >= c["end"]:
            c["active"] = False
            return
        if c["last"] and now - c["last"] < 0.012:
            return
        c["last"] = now
        ax, ay, az, gx, gy, gz = d["imu"][0]
        row = (now - c["t0"], ax, ay, az, gx, gy, gz)
        c["rows"].append(row)
        if c.get("segments"):
            c["segments"][-1].append(row)

    @staticmethod
    def _solve_gyro_scale(rows):
        """解 dg/dt = g x (s*R*w)，返回满量程 °/s（取整到 50）。"""
        pts = []
        for r in rows:
            _, ax, ay, az, gx, gy, gz = r
            n = math.sqrt(ax * ax + ay * ay + az * az)
            if not (3000.0 < n < 4500.0):
                continue
            pts.append((r[0], (ax / n, ay / n, az / n), (gx, gy, gz)))
        if len(pts) < 100:
            return None
        # 5 点平滑重力方向
        gs = []
        for i in range(len(pts)):
            lo, hi = max(0, i - 2), min(len(pts), i + 3)
            sx = sum(p[1][0] for p in pts[lo:hi])
            sy = sum(p[1][1] for p in pts[lo:hi])
            sz = sum(p[1][2] for p in pts[lo:hi])
            n = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
            gs.append((sx / n, sy / n, sz / n))
        eqs = []
        for i in range(3, len(pts) - 3):
            dt = pts[i + 3][0] - pts[i - 3][0]
            if dt <= 0 or dt > 0.15:
                continue  # 跳过跨采集空档的样本
            w = pts[i][2]
            if math.sqrt(w[0] ** 2 + w[1] ** 2 + w[2] ** 2) > 15000:
                continue
            g = gs[i]
            dg = ((gs[i + 3][0] - gs[i - 3][0]) / dt,
                  (gs[i + 3][1] - gs[i - 3][1]) / dt,
                  (gs[i + 3][2] - gs[i - 3][2]) / dt)
            if math.sqrt(dg[0] ** 2 + dg[1] ** 2 + dg[2] ** 2) < 0.15:
                continue  # 重力几乎没变（例如纯转身），对求解无用
            G = ((0.0, -g[2], g[1]), (g[2], 0.0, -g[0]), (-g[1], g[0], 0.0))
            eqs.append((G, w, dg))
        if len(eqs) < 60:
            return None

        def rotmat(rv):
            th = math.sqrt(rv[0] ** 2 + rv[1] ** 2 + rv[2] ** 2)
            if th < 1e-9:
                return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
            k = (rv[0] / th, rv[1] / th, rv[2] / th)
            c, s = math.cos(th), math.sin(th)
            v = 1 - c
            return ((c + k[0] * k[0] * v, k[0] * k[1] * v - k[2] * s, k[0] * k[2] * v + k[1] * s),
                    (k[1] * k[0] * v + k[2] * s, c + k[1] * k[1] * v, k[1] * k[2] * v - k[0] * s),
                    (k[2] * k[0] * v - k[1] * s, k[2] * k[1] * v + k[0] * s, c + k[2] * k[2] * v))

        def residual(p):
            R = rotmat(p[:3])
            out = []
            for G, w, dg in eqs:
                rw = [sum(R[i][j] * w[j] for j in range(3)) * p[3] for i in range(3)]
                for i in range(3):
                    pred = sum(G[i][k] * rw[k] for k in range(3))
                    out.append(pred - dg[i])
            return out

        def solve4(A, b):
            m = [row[:] + [b[i]] for i, row in enumerate(A)]
            for col in range(4):
                piv = max(range(col, 4), key=lambda r: abs(m[r][col]))
                if abs(m[piv][col]) < 1e-12:
                    return None
                m[col], m[piv] = m[piv], m[col]
                for r in range(col + 1, 4):
                    f = m[r][col] / m[col][col]
                    for cc in range(col, 5):
                        m[r][cc] -= f * m[col][cc]
            x = [0.0] * 4
            for r in range(3, -1, -1):
                x[r] = (m[r][4] - sum(m[r][cc] * x[cc] for cc in range(r + 1, 4))) / m[r][r]
            return x

        p = [0.0, 0.0, 0.0, 0.001]
        for _ in range(25):
            r0 = residual(p)
            J = []
            for k in range(4):
                dp = [0.0] * 4
                dp[k] = 1e-6 if k < 3 else 1e-7
                r1 = residual([p[i] + dp[i] for i in range(4)])
                J.append([(r1[i] - r0[i]) / dp[k] for i in range(len(r0))])
            A = [[sum(J[a][i] * J[b][i] for i in range(len(r0))) for b in range(4)] for a in range(4)]
            rhs = [-sum(J[a][i] * r0[i] for i in range(len(r0))) for a in range(4)]
            step = solve4(A, rhs)
            if not step:
                break
            p = [p[i] + 0.5 * step[i] for i in range(4)]
            if sum(abs(s) for s in step) < 1e-9:
                break
        dps = p[3] * 32767.0 * (180.0 / math.pi)
        if not (300.0 < dps < 6000.0):
            return None
        return float(int(round(dps / 50.0)) * 50)

    def finish_axis_calib(self, key, done=None):
        """结束三轴标定：解出 3x3 映射矩阵并保存到该设备。"""
        c = self.calibrations.pop(key, None)
        if not c:
            return
        res = None
        try:
            segs = c.get("segments") or []
            try:
                sizes = [len(x) for x in segs]
                self.log("[标定] 分段样本数: " + str(sizes))
                if not any(sizes):
                    self.log("[标定] 没有收到手柄数据：请确认手柄已连接、桥已启动")
            except Exception:
                pass
            if len(segs) >= 5:
                res = self._solve_axis_pairs(segs)
        except Exception:
            res = None
        ok = False
        if res:
            order, sign = res
            entry = dict(self.devices.get(key) or {})
            entry["axis_order"] = [int(v) for v in order]
            entry["axis_sign"] = [int(v) for v in sign]
            entry.pop("axis_matrix", None)
            self.devices[key] = entry
            with self.pads_lock:
                for pad in self.pads:
                    if getattr(pad, "key", "") == key:
                        pad.axis_order = [int(v) for v in order]
                        pad.axis_sign = [int(v) for v in sign]
                        pad.axis_matrix = None
                        break
            ok = True
            self.log("[标定] axis_order=%s axis_sign=%s" % (order, sign))
            try:
                info = self._solve_scale_for_mapping(c.get("rows") or [], order, sign)
                if info:
                    raw_dps, den, npts = info
                    self.log("[标定] 量程解算: %.0f °/s (样本 %d, den=%.3g)"
                             % (raw_dps, npts, den))
                    if 200.0 < raw_dps < 5000.0:
                        dps = int(round(raw_dps / 50.0) * 50)
                        self.set_device_setting(key, "gyro_dps", float(dps), save=False)
                        self.log("[标定] 量程约 %d °/s，已写入" % dps)
                    else:
                        self.log("[标定] 量程超出合理范围，保持当前值")
                else:
                    self.log("[标定] 量程解算失败：样本不足或转动太小")
            except Exception as e:
                self.log("[标定] 量程解算出错: %r" % (e,))
            # 第 6 段：纯侧倾，估算 roll 漏到 yaw 的比例
            try:
                if len(c.get("segments") or []) >= 6:
                    vals = [r for r in c["segments"][5] if len(r) >= 7]
                    if len(vals) >= 20:
                        mean = [sum(r[4 + i] for r in vals) / len(vals) for i in range(3)]
                        out = [sign[i] * mean[i] for i in range(3)]
                        out = [out[order[i]] for i in range(3)]
                        if abs(out[2]) > 1e-3:
                            k = max(-1.5, min(1.5, out[1] / out[2]))
                            gain = 1.0
                            with self.pads_lock:
                                for pad in self.pads:
                                    if getattr(pad, "key", "") == key:
                                        gain = float(pad.cfg.get("yaw_gain", 1.0))
                                        break
                            gain *= float(self.device_conf(key).get("yaw_gain", 1.0))
                            self.set_device_setting(key, "lean_comp", round(k * gain, 3), save=False)
                            self.log("[标定] 侧倾补偿 %.3f" % (k * gain))
                    # 第 2 段（左转）估算 yaw 漏到 pitch
                    vals2 = [r for r in c["segments"][1] if len(r) >= 7]
                    if len(vals2) >= 20:
                        mean2 = [sum(r[4 + i] for r in vals2) / len(vals2) for i in range(3)]
                        o2 = [sign[i] * mean2[i] for i in range(3)]
                        o2 = [o2[order[i]] for i in range(3)]
                        if abs(o2[1]) > 1e-3:
                            k2 = max(-0.5, min(0.5, o2[0] / o2[1]))
                            gain2 = 1.0
                            with self.pads_lock:
                                for pad in self.pads:
                                    if getattr(pad, "key", "") == key:
                                        gain2 = float(pad.cfg.get("pitch_gain", 1.0))
                                        break
                            gain2 *= float(self.device_conf(key).get("pitch_gain", 1.0))
                            self.set_device_setting(key, "yaw_comp", round(k2 * gain2, 3), save=False)
                            self.log("[标定] 左右补偿 %.3f" % (k2 * gain2))
                    # 左右转都存在的固定上抬：用 |yaw| 估算
                    vals_lr = []
                    for seg in (c["segments"][1], c["segments"][2]):
                        vals_lr.extend([r for r in seg if len(r) >= 7])
                    if len(vals_lr) >= 40:
                        outs = []
                        for r in vals_lr:
                            m = [sign[i] * r[4 + i] for i in range(3)]
                            outs.append([m[order[i]] for i in range(3)])
                        m0 = sum(o[0] for o in outs) / len(outs)
                        m1 = sum(abs(o[1]) for o in outs) / len(outs)
                        if m1 > 50.0:
                            yac = max(-0.5, min(0.5, m0 / m1))
                            self.set_device_setting(key, "yaw_abs_comp", round(yac, 3), save=False)
                            self.log("[标定] 转向补偿 %.3f" % yac)
            except Exception:
                pass
        if done:
            try:
                done(ok)
            except Exception:
                pass

    @staticmethod
    def _solve_axis_pairs(segs):
        """成对动作法：平放定 U、左-右定竖直、抬-低定 N，F=U×N。"""
        if len(segs) < 5:
            return None

        def mean(seg):
            vals = [r for r in seg if len(r) >= 7]
            if len(vals) < 10:
                return None
            return [sum(r[i] for r in vals) / len(vals) for i in range(7)]

        flat, left, right, up, down = (mean(segs[i]) for i in range(5))
        if not all((flat, left, right, up, down)):
            return None

        def pick(vec, used):
            for idx in sorted(range(3), key=lambda k: abs(vec[k]), reverse=True):
                if idx in used:
                    continue
                if abs(vec[idx]) < 20.0:      # 几乎没幅度才算不足
                    return None
                return idx, (1 if vec[idx] >= 0 else -1)
            return None

        u = pick(flat[1:4], set())
        n = pick([up[4 + i] - down[4 + i] for i in range(3)], {u[0]} if u else set())
        if not u or not n:
            return None
        u_i, u_s = u
        n_i, n_s = n
        U = [0.0, 0.0, 0.0]; U[u_i] = u_s
        N = [0.0, 0.0, 0.0]; N[n_i] = n_s
        F = [U[1] * N[2] - U[2] * N[1],
             U[2] * N[0] - U[0] * N[2],
             U[0] * N[1] - U[1] * N[0]]
        f_i = max(range(3), key=lambda k: abs(F[k]))
        if f_i in (u_i, n_i):
            return None
        f_s = 1 if F[f_i] >= 0 else -1
        sign = [0, 0, 0]
        order = [0, 0, 0]
        for out_i, (coef, idx) in enumerate([(n_s, n_i), (-u_s, u_i), (f_s, f_i)]):
            sign[idx] = coef
            order[out_i] = idx
        return order, sign

    @staticmethod
    def _solve_scale_for_mapping(rows, order, sign):
        """已知轴向映射，用重力导数方程求比例系数 s（rad/s 每 LSB）。"""
        pts = [r for r in rows if len(r) >= 7]
        if len(pts) < 20 or not order:
            return None
        def mapped(vec):
            out = [0.0, 0.0, 0.0]
            for out_i, idx in enumerate(order):
                out[out_i] = sign[idx] * vec[idx]
            return out

        num = 0.0
        den = 0.0
        for i in range(3, len(pts) - 3):
            dt = pts[i + 3][0] - pts[i - 3][0]
            if dt <= 0 or dt > 0.15:
                continue
            a = mapped(pts[i][1:4])
            n = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
            if n < 1e-6:
                continue
            g = [a[0] / n, a[1] / n, a[2] / n]
            a3 = mapped(pts[i + 3][1:4])
            a0 = mapped(pts[i - 3][1:4])
            n3 = math.sqrt(a3[0] ** 2 + a3[1] ** 2 + a3[2] ** 2) or 1.0
            n0 = math.sqrt(a0[0] ** 2 + a0[1] ** 2 + a0[2] ** 2) or 1.0
            dg = [(a3[k] / n3 - a0[k] / n0) / dt for k in range(3)]
            w = mapped(pts[i][4:7])
            pv = [g[1] * w[2] - g[2] * w[1],
                  g[2] * w[0] - g[0] * w[2],
                  g[0] * w[1] - g[1] * w[0]]
            num += dg[0] * pv[0] + dg[1] * pv[1] + dg[2] * pv[2]
            den += pv[0] ** 2 + pv[1] ** 2 + pv[2] ** 2
        if den <= 1e-9:
            return None
        s_rad = abs(num) / den      # 映射可能带镜像，取幅值
        if s_rad <= 0:
            return None
        return s_rad * 180.0 / math.pi * 32768.0, den, len(pts)

    @staticmethod
    def _solve_axis_matrix(rows):
        """用重力变化反解 3x3 映射矩阵（旋转，行列式 +1）与量程。"""
        pts = []
        for r in rows:
            _, ax, ay, az, gx, gy, gz = r
            n = math.sqrt(ax * ax + ay * ay + az * az)
            if 3000.0 < n < 4500.0:
                pts.append((r[0], (ax / n, ay / n, az / n), (gx, gy, gz)))
        if len(pts) < 100:
            return None
        gs = []
        for i in range(len(pts)):
            lo, hi = max(0, i - 2), min(len(pts), i + 3)
            sx = sum(p[1][0] for p in pts[lo:hi])
            sy = sum(p[1][1] for p in pts[lo:hi])
            sz = sum(p[1][2] for p in pts[lo:hi])
            n = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
            gs.append((sx / n, sy / n, sz / n))
        eqs = []
        for i in range(3, len(pts) - 3):
            dt = pts[i + 3][0] - pts[i - 3][0]
            if dt <= 0:
                continue
            w = pts[i][2]
            if math.sqrt(w[0] ** 2 + w[1] ** 2 + w[2] ** 2) > 15000:
                continue
            g = gs[i]
            dg = ((gs[i + 3][0] - gs[i - 3][0]) / dt,
                  (gs[i + 3][1] - gs[i - 3][1]) / dt,
                  (gs[i + 3][2] - gs[i - 3][2]) / dt)
            if math.sqrt(dg[0] ** 2 + dg[1] ** 2 + dg[2] ** 2) < 0.15:
                continue
            eqs.append((g, w, dg))
        if len(eqs) < 60:
            return None

        def cross(a, b):
            return (a[1] * b[2] - a[2] * b[1],
                    a[2] * b[0] - a[0] * b[2],
                    a[0] * b[1] - a[1] * b[0])

        best = None
        for perm in ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)):
            for sx in (-1.0, 1.0):
                for sy in (-1.0, 1.0):
                    for sz in (-1.0, 1.0):
                        M = [[0.0, 0.0, 0.0] for _ in range(3)]
                        for i in range(3):
                            M[i][perm[i]] = (sx, sy, sz)[i]
                        det = (M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1])
                               - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0])
                               + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]))
                        if det < 0:
                            continue
                        num = den = dg2 = 0.0
                        for g, w, dg in eqs:
                            mw = [sum(M[i][j] * w[j] for j in range(3)) for i in range(3)]
                            gw = cross(g, mw)
                            num += gw[0] * dg[0] + gw[1] * dg[1] + gw[2] * dg[2]
                            den += gw[0] * gw[0] + gw[1] * gw[1] + gw[2] * gw[2]
                            dg2 += dg[0] * dg[0] + dg[1] * dg[1] + dg[2] * dg[2]
                        if den <= 0 or dg2 <= 0:
                            continue
                        s = num / den
                        resid = (dg2 - num * num / den) / dg2
                        if best is None or resid < best[0]:
                            best = (resid, M, s)
        if not best or best[0] > 0.7:
            return None
        resid, M, s = best
        return M, s * 32767.0 * (180.0 / math.pi)

    def clear_axis(self, key):
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    pad.axis_matrix = None
                    break
        entry = dict(self.devices.get(key) or {})
        changed = False
        for k in ("axis_matrix", "axis_order", "axis_sign"):
            if k in entry:
                entry.pop(k, None)
                changed = True
        if changed:
            self.devices[key] = entry
            self._save_devices()

    def invert_axis_yaw(self, key):
        """左右反了时翻转 yaw 行，并按右手系重算 roll。"""
        entry = dict(self.devices.get(key) or {})
        order = entry.get("axis_order")
        sign = entry.get("axis_sign")
        if order and sign:
            idx = order[1]
            sign = list(sign)
            sign[idx] = -sign[idx]
            entry["axis_sign"] = sign
            self.devices[key] = entry
            with self.pads_lock:
                for pad in self.pads:
                    if getattr(pad, "key", "") == key:
                        pad.axis_sign = sign
                        break
            return True
        m = entry.get("axis_matrix")
        if not m:
            return False
        X = list(m[0])
        Z = [-v for v in m[2]]
        Y = [Z[1] * X[2] - Z[2] * X[1],
             Z[2] * X[0] - Z[0] * X[2],
             Z[0] * X[1] - Z[1] * X[0]]
        entry["axis_matrix"] = [X, Y, Z]
        self.devices[key] = entry
        with self.pads_lock:
            for pad in self.pads:
                if getattr(pad, "key", "") == key:
                    pad.axis_matrix = entry["axis_matrix"]
                    break
        return True

    def finish_lean_calib(self, key, done=None):
        """用一段纯侧倾动作估算 roll 漏到 yaw 的比例并保存。"""
        c = self.calibrations.pop(key, None)
        segs = (c or {}).get("segments") or []
        k = None
        if segs and segs[0]:
            vals = [r for r in segs[0] if len(r) >= 7]
            if len(vals) >= 20:
                mean = [sum(r[4 + i] for r in vals) / len(vals) for i in range(3)]
                entry = dict(self.devices.get(key) or {})
                order = entry.get("axis_order")
                sign = entry.get("axis_sign")
                if not order:
                    with self.pads_lock:
                        for pad in self.pads:
                            if getattr(pad, "key", "") == key:
                                order = getattr(pad, "axis_order", None)
                                sign = getattr(pad, "axis_sign", None)
                                if not order:
                                    order = pad.cfg.get("gyro_order")
                                    sign = pad.cfg.get("gyro_sign")
                                break
                if order and sign:
                    out = [sign[i] * mean[i] for i in range(3)]
                    out = [out[order[i]] for i in range(3)]
                    if abs(out[2]) > 1e-3:
                        k = max(-1.5, min(1.5, out[1] / out[2]))
        if k is not None:
            self.set_device_setting(key, "lean_comp", round(k, 3), save=False)
        if done:
            try:
                done(k)
            except Exception:
                pass

    def set_device_alias(self, key, alias):
        if not key:
            return ""
        alias = (alias or "").strip()
        entry = dict(self.devices.get(key) or {})
        if alias:
            entry["alias"] = alias
        else:
            entry.pop("alias", None)
        self.devices[key] = entry
        self._save_devices()
        self.log(f"{key} 名称 = {alias or '（默认）'}")
        return alias

    def connected_keys(self):
        with self.pads_lock:
            return [p.key for p in self.pads if getattr(p, "key", "")]

    def apply_active_preset_entry(self, key, pad):
        """把当前方案里属于这台设备的条目应用到 devices。"""
        name = self.active_preset_name()
        if not name or not key:
            return
        path = os.path.join(self.presets_dir(), name + ".json")
        if not os.path.exists(path):
            return
        data = read_cfg(path)
        devs = data.get("devices")
        entry = None
        if devs is None:
            conf = (data.get("slots") or {}).get(str(pad.slot))
            if conf:
                entry = {"settings": conf}
        else:
            entry = devs.get(key)
        if not entry:
            return
        cur = dict(self.devices.get(key) or {})
        cur["settings"] = dict(entry.get("settings") or {})
        if entry.get("alias"):
            cur["alias"] = entry["alias"]
        self.devices[key] = cur
        self._save_devices()
        self.log(f"按方案恢复设备: {key}")

    def adopt_device(self, pad):
        """设备接入时：应用当前方案；未知设备再尝试旧槽位配置。"""
        key = getattr(pad, "key", "")
        if not key:
            return
        applied = getattr(self, "_session_applied", None)
        if applied is None:
            applied = self._session_applied = set()
        if key not in applied:
            applied.add(key)
            try:
                self.apply_active_preset_entry(key, pad)
            except Exception as exc:
                self.log(f"应用方案失败: {exc}")
        if key in self.devices:
            entry = self.devices[key]
            if isinstance(entry, dict):
                entry["last_seen"] = time.time()
                self._save_devices()
            return
        entry = {}
        settings = dict(self.slot_gains.get(str(pad.slot)) or {})
        alias = str(self.aliases.get(str(pad.slot), ""))
        if settings or alias:
            entry = {"settings": settings, "last_seen": time.time()}
            if alias:
                entry["alias"] = alias
        if entry:
            self.devices[key] = entry
            self._save_devices()
            self.log(f"采纳旧槽位配置: {key}")

    def migrate_slots(self):
        """旧的按槽位配置 -> 当前槽位上设备的配置（只做一次）。"""
        if self.devices_path and os.path.exists(self.devices_path):
            return
        with self.pads_lock:
            pads = list(self.pads)
        changed = False
        for pad in pads:
            key = getattr(pad, "key", "")
            if not key:
                continue
            settings = dict(self.slot_gains.get(str(pad.slot)) or {})
            alias = str(self.aliases.get(str(pad.slot), ""))
            if settings or alias:
                self.devices[key] = {"settings": settings, "alias": alias}
                changed = True
                self.log(f"迁移槽位{pad.slot + 1} 配置 -> {key}")
        if changed:
            self._save_devices()

    # ---------------- 命名方案（按设备键保存） ----------------
    def presets_dir(self):
        if not self.gains_path:
            return ""
        return os.path.join(os.path.dirname(self.gains_path), "presets")

    def preset_state_path(self):
        if not self.gains_path:
            return ""
        return os.path.join(os.path.dirname(self.gains_path), "preset_state.json")

    def list_presets(self):
        d = self.presets_dir()
        if not d or not os.path.isdir(d):
            return []
        return sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))

    def active_preset_name(self):
        path = self.preset_state_path()
        if not path or not os.path.exists(path):
            return ""
        return str((read_cfg(path) or {}).get("active", ""))

    def set_active_preset(self, name):
        path = self.preset_state_path()
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"active": name}, f, ensure_ascii=False)
                f.write("\n")
        except OSError:
            pass

    def save_preset(self, name):
        d = self.presets_dir()
        name = (name or "").strip()
        if not d or not name:
            return False
        keys = self.connected_keys()
        if not keys:
            self.log("没有连接的手柄，方案未保存")
            return False
        data = {"devices": {k: {"alias": self.device_alias(k),
                                "settings": self.device_conf(k),
                                "axis_matrix": (self.devices.get(k) or {}).get("axis_matrix")}
                            for k in keys}}
        try:
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
        except OSError:
            return False
        self._save_devices()
        self.set_active_preset(name)
        self.log(f"已保存方案: {name}（{len(keys)} 台设备）")
        return True

    def load_preset(self, name):
        d = self.presets_dir()
        if not d:
            return False
        path = os.path.join(d, name + ".json")
        if not os.path.exists(path):
            return False
        data = read_cfg(path) or {}
        devs = data.get("devices")
        if not devs:
            # 兼容旧格式（按槽位保存）：映射到当前该槽位上设备的 key
            slots = data.get("slots") or {}
            devs = {}
            with self.pads_lock:
                pads = list(self.pads)
            for pad in pads:
                key = getattr(pad, "key", "")
                conf = slots.get(str(pad.slot))
                if key and conf:
                    devs[key] = {"settings": conf}
        connected = set(self.connected_keys())
        applied = 0
        for key, entry in devs.items():
            if key not in connected:
                continue
            cur = dict(self.devices.get(key) or {})
            cur["settings"] = dict(entry.get("settings") or {})
            if entry.get("alias"):
                cur["alias"] = entry["alias"]
            if entry.get("axis_matrix"):
                cur["axis_matrix"] = entry["axis_matrix"]
            self.devices[key] = cur
            applied += 1
        if applied:
            self._save_devices()
            with self.pads_lock:
                for pad in self.pads:
                    entry = devs.get(getattr(pad, "key", "")) or {}
                    if entry.get("axis_matrix"):
                        pad.axis_matrix = entry["axis_matrix"]
        self.set_active_preset(name)
        self.log(f"已加载方案: {name}（匹配 {applied} 台设备）")
        return True

    def delete_preset(self, name):
        d = self.presets_dir()
        if not d:
            return False
        try:
            os.remove(os.path.join(d, name + ".json"))
        except OSError:
            return False
        if self.active_preset_name() == name:
            self.set_active_preset("")
        self.log(f"已删除方案: {name}")
        return True

    def rename_preset(self, old, new):
        d = self.presets_dir()
        new = (new or "").strip()
        if not d or not old or not new or old == new:
            return False
        src = os.path.join(d, old + ".json")
        dst = os.path.join(d, new + ".json")
        if not os.path.exists(src) or os.path.exists(dst):
            return False
        try:
            os.rename(src, dst)
        except OSError:
            return False
        if self.active_preset_name() == old:
            self.set_active_preset(new)
        self.log(f"方案已重命名: {old} -> {new}")
        return True


    def set_game_gain(self, game, axis, value, lo=0.2, hi=3.0):
        """把某个游戏的增益写进 games/<游戏exe>.json（保留其它键）。"""
        if not self.game_dir or not game:
            return None
        try:
            value = max(lo, min(hi, float(value)))
        except (TypeError, ValueError):
            return None
        stem = os.path.splitext(game)[0]
        path = os.path.join(self.game_dir, stem + ".json")
        cfg = read_cfg(path)
        cfg[axis] = round(value, 2) if hi <= 10 else round(value, 1)
        cfg.setdefault("_note", "saved by SwitchBridge")
        try:
            os.makedirs(self.game_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
                f.write("\n")
        except OSError:
            return None
        self.games.pop(game, None)   # 清缓存，下次重新读
        self.log(f"游戏 {game} {axis} = {value:.2f}")
        return cfg[axis]

    def game_cfg_for(self, name):
        """按游戏 exe 名加载 games/<名字>.json（带 mtime 缓存）。"""
        if not name:
            return {}
        stem = os.path.splitext(name)[0]
        path = os.path.join(self.game_dir, stem + ".json") if self.game_dir else ""
        if not path or not os.path.exists(path):
            self.games.pop(name, None)
            return {}
        try:
            m = os.path.getmtime(path)
        except OSError:
            return {}
        cached = self.games.get(name)
        if cached and cached[1] == m:
            return cached[0]
        cfg = read_cfg(path)
        self.games[name] = (cfg, m)
        self.log(f"游戏配置: {os.path.basename(path)} -> "
                 f"{json.dumps(cfg, ensure_ascii=False)}")
        return cfg

    def client_game(self, addr):
        """按客户端 UDP 端口反查是哪个游戏进程（缓存 10 秒）。"""
        port = addr[1]
        now = time.perf_counter()
        hit = self.pid_cache.get(port)
        if hit and now - hit[1] < 10.0:
            return hit[0]
        owners = udp_port_owners()
        pid = owners.get(port, 0)
        name = process_name(pid) if pid else ""
        self.pid_cache[port] = (name, now)
        return name

    # ---------------- DSU ----------------
    def build_version_reply(self):
        buf = bytearray(16 + 4 + 2)
        put_header(buf, MSG_VERSION, self.server_id)
        struct.pack_into("<H", buf, 20, PROTO_VERSION)
        return finalize(buf)

    def build_ports_reply(self, slot):
        pad = self.pad_by_slot(slot)
        buf = bytearray(16 + 4 + 12)
        put_header(buf, MSG_PORTS, self.server_id)
        o = 20
        buf[o + 0] = slot
        buf[o + 1] = 2 if (pad and pad.state) else 0
        buf[o + 2] = 2
        buf[o + 3] = 2
        mac = b"\x00" * 6
        if pad:
            try:
                mac = bytes.fromhex(pad.cfg.get("mac", "000000000000"))
            except ValueError:
                mac = b"\x00" * 6
        buf[o + 4:o + 10] = mac
        buf[o + 10] = 0x05
        buf[o + 11] = 0
        return finalize(buf)

    def build_pad(self, slot, game_cfg=None, pad=None):
        pad = pad or self.pad_by_slot(slot)
        if pad is None:
            return None
        with pad.lock:
            st = pad.state
            pad.frames = pad.frames
        with self.lock:
            self.pkt = (self.pkt + 1) & 0xFFFFFFFF
            pkt = self.pkt
        if st is None:
            return None
        c = pad.cfg
        sc = self.device_conf(getattr(pad, "key", ""))
        ax, ay, az, gx, gy, gz = st["imu"][0]
        dps_setting = float(sc.get("gyro_dps", 0.0))
        if dps_setting <= 0:
            dps_setting = float(c.get("gyro_dps", 2000.0))
        dps = dps_setting / 32767.0
        matrix = getattr(pad, "axis_matrix", None)
        if matrix:
            # 自动标定结果：直接把原始轴映射到 Switch/ DSU 轴
            araw = [ax * SW_ACCEL_G, ay * SW_ACCEL_G, az * SW_ACCEL_G]
            graw = [gx * dps, gy * dps, gz * dps]
            # 加速度计测的是“向上的支撑力”，游戏需要重力方向 -> 取负
            accel = [-sum(matrix[i][j] * araw[j] for j in range(3)) for i in range(3)]
            gyro = [sum(matrix[i][j] * graw[j] for j in range(3)) for i in range(3)]
            accel = [accel[0], accel[2], -accel[1]]   # Switch -> DSU
        else:
            accel = [ax * SW_ACCEL_G, ay * SW_ACCEL_G, az * SW_ACCEL_G]
            gyro = [gx * dps, gy * dps, gz * dps]
            o = getattr(pad, "axis_order", None) or c["accel_order"]
            g = getattr(pad, "axis_order", None) or c["gyro_order"]
            so = getattr(pad, "axis_sign", None) or c["accel_sign"]
            sg = getattr(pad, "axis_sign", None) or c["gyro_sign"]
            accel = [accel[i] * so[i] for i in range(3)]
            gyro = [gyro[i] * sg[i] for i in range(3)]
            accel = [accel[i] for i in o]
            gyro = [gyro[i] for i in g]

        # 陀螺仪零偏：先用连续静止帧求平均，之后只在很慢时才微调
        acc_mag = math.sqrt(accel[0] ** 2 + accel[1] ** 2 + accel[2] ** 2)
        g_mag = math.sqrt(gyro[0] ** 2 + gyro[1] ** 2 + gyro[2] ** 2)
        if 0.8 < acc_mag < 1.2:
            with pad.lock:
                if pad.bias is None:
                    if g_mag < 8.0:
                        pad.bias_sum = [pad.bias_sum[i] + gyro[i] for i in range(3)]
                        pad.bias_n += 1
                        if pad.bias_n >= 60:
                            pad.bias = [pad.bias_sum[i] / pad.bias_n for i in range(3)]
                elif g_mag < 2.0:
                    pad.bias = [pad.bias[i] * 0.995 + gyro[i] * 0.005
                                for i in range(3)]
                bias = pad.bias
        else:
            bias = pad.bias
        if bias is not None:
            gyro = [gyro[i] - bias[i] for i in range(3)]

        # 姿势零点：加速度和陀螺仪必须一起旋转，否则两个参考系不一致
        zero = float(sc["pitch_zero_deg"])
        if zero:
            th = math.radians(zero)
            cz, sz = math.cos(th), math.sin(th)
            ay, az = accel[1], accel[2]
            accel[1] = ay * cz - az * sz
            accel[2] = ay * sz + az * cz
            gy, gz = gyro[1], gyro[2]
            gyro[1] = gy * cz - gz * sz
            gyro[2] = gy * sz + gz * cz

        yaw_idx = 1
        gyro[yaw_idx] *= float(c.get("yaw_gain", 1.0))
        gyro[0] *= float(c.get("pitch_gain", 1.0))

        lc = float(sc.get("lean_comp", 0.0))
        yc = float(sc.get("yaw_comp", 0.0))
        yac = float(sc.get("yaw_abs_comp", 0.0))
        if lc or yc or yac:
            g0, g1, g2 = gyro[0], gyro[1], gyro[2]
            if yc:
                g0 -= yc * g1
            if yac:
                g0 -= yac * abs(g1)
            if lc:
                g1 -= lc * g2
            gyro[0], gyro[1] = g0, g1

        lean = float(c.get("lean_gain", 0.0))
        if lean:
            ux, uy, uz = -accel[0], accel[2], -accel[1]
            n = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
            ux, uy, uz = ux / n, uy / n, uz / n
            omega = -lean * gyro[2]
            dx, dy, dz = omega * ux, omega * uy, omega * uz
            gyro[0] += dx
            gyro[1] -= dz
            gyro[2] += dy

        # 槽位参数：灵敏度、上下分开增益、平滑（全部按槽位保存）
        gyro[0] *= float(sc["pitch_gain"])
        gyro[yaw_idx] *= float(sc["yaw_gain"])


        smooth = max(float(c.get("smooth", 0.0)), float(sc["smooth"]))
        if smooth > 0.0:
            alpha = max(0.05, min(0.95, smooth))
            with pad.lock:
                if pad.smooth is None:
                    pad.smooth = gyro[:]
                else:
                    pad.smooth = [alpha * gyro[i] + (1 - alpha) * pad.smooth[i]
                                  for i in range(3)]
                gyro = pad.smooth[:]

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
        try:
            buf[o + 4:o + 10] = bytes.fromhex(c.get("mac", "000000000000"))
        except ValueError:
            buf[o + 4:o + 10] = b"\x00" * 6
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
        ana = [255 if st["y"] else 0, 255 if st["b"] else 0,
               255 if st["a"] else 0, 255 if st["x"] else 0,
               255 if st["r"] else 0, 255 if st["l"] else 0,
               255 if st["zr"] else 0, 255 if st["zl"] else 0]
        struct.pack_into("<8B", buf, o + 24, *ana)
        struct.pack_into("<Q", buf, o + 48,
                         int(time.perf_counter() * 1_000_000) & 0xFFFFFFFFFFFFFFFF)
        struct.pack_into("<3f", buf, o + 56, accel[0], accel[1], accel[2])
        struct.pack_into("<3f", buf, o + 68, gyro[0], gyro[1], gyro[2])
        return finalize(buf)

    def serve(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.ioctl(getattr(socket, "SIO_UDP_CONNRESET", 0x9800000C), False)
        except Exception:
            pass
        sock.bind((self.bind, self.port))
        sock.settimeout(0.001)
        self.sock = sock
        self.log(f"DSU 服务已监听 {self.bind}:{self.port}")

        # Windows 默认计时器精度约 15.6ms，短超时会被向上取整，发送节奏会被拖慢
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
                    data = None
                if self.sock is not sock or not self.running:
                    break
                if data and len(data) >= 20:
                    self.handle_request(data, addr)

                now = time.perf_counter()
                if now >= next_send:
                    if now - next_send > 0.1:
                        next_send = now
                    next_send += period
                    self.push_clients(now)
                    if now - last_stat > 5.0:
                        last_stat = now
                        self.reload_cfg()
        finally:
            if timer_raised:
                try:
                    ctypes.WinDLL("winmm").timeEndPeriod(1)
                except Exception:
                    pass

    def reload_cfg(self):
        changed = False
        if self.base_path:
            try:
                m = os.path.getmtime(self.base_path)
                if m != self.base_mtime:
                    self.base_mtime = m
                    self.cfg = load_cfg(self.base_path)
                    changed = True
            except OSError:
                pass
        with self.pads_lock:
            pads = list(self.pads)
        for pad in pads:
            try:
                if pad.profile_path:
                    m = os.path.getmtime(pad.profile_path)
                    if m != pad.profile_mtime:
                        pad.profile_mtime = m
                        pad.cfg, _ = self.pad_cfg_for(pad.ids, pad.product)
                        changed = True
                elif changed:
                    pad.cfg, _ = self.pad_cfg_for(pad.ids, pad.product)
            except OSError:
                pass
        if changed:
            self.log("配置已热加载")

    def push_clients(self, now):
        if not self.clients:
            return
        dead = [a for a, v in self.clients.items() if now - v[1] > 5.0]
        for a in dead:
            del self.clients[a]
        groups = {}
        for addr, (slot, _t, game) in self.clients.items():
            groups.setdefault((slot, game), []).append(addr)
        for (slot, game), addrs in groups.items():
            gcfg = self.game_cfg_for(game)
            pkt = self.build_pad(slot, gcfg)
            if pkt is None:
                # 该槽位没有手柄（例如先连的那只断开了，其余手柄留在更高槽位）：
                # 用第一只可用手柄顶上，包内仍写客户端请求的 slot，游戏端无感。
                with self.pads_lock:
                    pads = sorted(self.pads, key=lambda p: p.slot)
                if pads:
                    pkt = self.build_pad(slot, gcfg, pad=pads[0])
            if pkt is None:
                continue
            for addr in addrs:
                try:
                    if self.sock is not None:
                        self.sock.sendto(pkt, addr)
                except OSError:
                    pass

    def handle_request(self, data, addr):
        if data[0:4] != b"DSUC" or self.sock is None:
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
            slot = data[21] if len(data) >= 22 else 0
            slot = min(max(slot, 0), 3)
            game = self.client_game(addr)
            prev = self.clients.get(addr)
            self.clients[addr] = (slot, time.perf_counter(), game)
            if self.verbose:
                self.log(f"订阅体感 <- {addr} slot={slot} 游戏={game or '?'}")

    # ---------------- 生命周期 ----------------
    def run(self):
        self.running = True
        self._manager_thread = threading.Thread(target=self.manager, daemon=True)
        self._manager_thread.start()
        try:
            self.serve()
        except KeyboardInterrupt:
            pass
        finally:
            self.running = False

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        if self._manager_thread and self._manager_thread.is_alive():
            self.stop()
        name = self.active_preset_name()
        if name and name in self.list_presets():
            self.load_preset(name)
        self.running = True
        self.clients.clear()
        self.sock = None
        self.seen.clear()
        self._thread = threading.Thread(target=self._run_guarded, daemon=True)
        self._thread.start()

    def _run_guarded(self):
        try:
            self.run()
        except Exception as exc:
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
        with self.pads_lock:
            pads = list(self.pads)
            self.pads.clear()
        for pad in pads:
            pad.active = False
            dev = pad.dev
            pad.dev = None
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        for th in (self._thread, self._manager_thread) + tuple(
                p.thread for p in pads if p.thread):
            if th is not None and th.is_alive() and th is not threading.current_thread():
                th.join(timeout=2.0)
        self.clients.clear()

    def status(self):
        with self.pads_lock:
            pads = sorted(self.pads, key=lambda p: p.slot)
        now = time.perf_counter()
        info = []
        for p in pads:
            with p.lock:
                frames = p.frames
                age = (now - p.last) if p.last else None
            info.append({
                "slot": p.slot,
                "key": getattr(p, "key", ""),
                "ids": p.ids,
                "product": p.product,
                "alias": self.device_alias(getattr(p, "key", "")),
                "profile": (os.path.basename(p.profile_path)
                            if p.profile_path else "(通用配置)"),
                "frames": frames,
                "age": age,
                "settings": self.device_conf(getattr(p, "key", "")),
            })
        alive = self._thread is not None and self._thread.is_alive()
        games = sorted({v[2] for v in self.clients.values() if v[2]})
        game_gains = {}
        for g in games:
            cfg = self.game_cfg_for(g)
            try:
                game_gains[g] = {
                    "pitch_gain": float(cfg.get("pitch_gain", 1.0)),
                    "yaw_gain": float(cfg.get("yaw_gain", 1.0)),
                    "pitch_up_gain": float(cfg.get("pitch_up_gain", 1.0)),
                    "pitch_down_gain": float(cfg.get("pitch_down_gain", 1.0)),
                    "pitch_zero_deg": float(cfg.get("pitch_zero_deg", 0.0)),
                    "smooth": float(cfg.get("smooth", 0.0)),
                }
            except (TypeError, ValueError):
                game_gains[g] = {"pitch_gain": 1.0, "yaw_gain": 1.0,
                                 "pitch_up_gain": 1.0, "pitch_down_gain": 1.0,
                                 "pitch_zero_deg": 0.0, "smooth": 0.0}
        return {
            "running": bool(alive),
            "port": self.port,
            "pads": info,
            "games": games,
            "game_gains": game_gains,
            "device": f"{len(info)} 个手柄" if info else "",
            "product": " / ".join(p["product"] or "?" for p in info),
            "profile": " / ".join(p["profile"] for p in info),
            "clients": len(self.clients),
            "frames": sum(p["frames"] for p in info),
            "age": min((p["age"] for p in info if p["age"] is not None),
                       default=None),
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
        description="把手柄的硬件 IMU 通过 DSU(Cemuhook) 提供给游戏/模拟器")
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
