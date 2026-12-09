# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""SwitchBridge —— Switch 手柄体感桥（GUI + 托盘）。

把手柄的硬件 IMU 通过 DSU(Cemuhook) 协议提供给游戏/模拟器。
界面只负责开关和状态展示，真正的协议逻辑在 betop_dsu.py。
"""
import ctypes
import json
import logging
import logging.handlers
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import winreg
from tkinter import messagebox, scrolledtext, simpledialog, ttk

from PIL import Image, ImageTk

from betop_dsu import Bridge, DSU_PORT, load_cfg, mask_sensitive

APP_NAME = "SwitchBridge"
APP_VER = "0.8.6"
BG = "#10141f"
CARD = "#181d2b"
FG = "#e6ecf7"
MUTED = "#8d9ab3"
ACCENT = "#38d0ff"
PRESET_NEW = "＋ 新建方案…"
GOLD = "#ffd166"
DEVICE_FG = "#c9a3ff"
TRACK = "#3d4d6b"
SLOT_IDLE = "#2a3550"
GREEN = "#4ade80"
RED = "#f87171"


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def data_dir():
    """用户配置目录：%LOCALAPPDATA%\\SwitchBridge（升级/换 exe 不会丢）。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "SwitchBridge")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return app_dir()
    return path


def log_path():
    return os.path.join(data_dir(), "switchbridge.log")


_MUTEX = None


def acquire_single_instance():
    """创建命名互斥体；已有实例时返回 False。"""
    global _MUTEX
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        _MUTEX = k32.CreateMutexW(None, False, "Local\\SwitchBridge_SingleInstance")
        return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


class SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """轮转失败（文件被占用）时截断当前文件，避免无限增长。"""

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            try:
                if self.stream:
                    self.stream.close()
                    self.stream = None
                self.stream = open(self.baseFilename, "w", encoding=self.encoding)
                self.stream.write("[日志] 轮转失败，已截断\n")
                self.stream.flush()
            except OSError:
                pass


class ScrubbingFormatter(logging.Formatter):
    """写日志前抹掉设备 ID 与本机路径。"""

    def format(self, record):
        return mask_sensitive(super().format(record))


def setup_logging():
    try:
        if os.path.getsize(log_path()) > 8_000_000:
            open(log_path(), "w", encoding="utf-8").close()
    except OSError:
        pass
    handler = SafeRotatingFileHandler(
        log_path(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(ScrubbingFormatter("%(asctime)s [%(levelname)s] %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)

    def excepthook(exc_type, exc, tb):
        logging.error("未捕获异常", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    def thread_hook(args):
        logging.error("线程异常 (%s)", getattr(args.thread, "name", "?"),
                      exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook
    return root


def resource_path(rel):
    base = getattr(sys, "_MEIPASS", app_dir())
    return os.path.join(base, rel)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "SwitchBridge"


def autostart_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --autostart'
    script = os.path.abspath(__file__)
    return f'"{sys.executable}" "{script}" --autostart'


def autostart_enabled():
    return bool(current_autostart_command())


def current_autostart_command():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
            return value or ""
    except OSError:
        return ""


def set_autostart(enabled):
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ,
                                  autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


class IconButton(tk.Canvas):
    """圆形小图标按钮（带悬停高亮和提示）。"""

    def __init__(self, parent, text, command, tip="", size=24,
                 font=("Segoe UI", 11)):
        super().__init__(parent, width=size, height=size, bg=CARD,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._size = size
        self._text = text
        self._font = font
        self._command = command
        self.bind("<Enter>", lambda e: self._draw(True))
        self.bind("<Leave>", lambda e: self._draw(False))
        self.bind("<Button-1>", lambda e: self._command())
        self._draw(False)
        if tip:
            Tooltip(self, tip)

    def _draw(self, hover):
        self.delete("all")
        s = self._size
        outline = ACCENT if hover else "#5f7096"
        fill = "#31415f" if hover else "#232d42"
        color = "#eaf5ff" if hover else "#aab9d6"
        r = 4
        self.create_polygon(
            1 + r, 1, s - 1 - r, 1, s - 1, 1 + r, s - 1, s - 1 - r,
            s - 1 - r, s - 1, 1 + r, s - 1, 1, s - 1 - r, 1, 1 + r,
            fill=fill, outline=outline, width=1, smooth=False, joinstyle="round")
        self.create_text(s / 2, s / 2 + 1, text=self._text, fill=color,
                         font=self._font)


class Tooltip:
    """鼠标悬停显示说明。"""

    def __init__(self, widget, text, color=None, warn=None):
        self.widget = widget
        self.text = text
        self.color = color
        self.warn = warn
        self.tip = None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _event=None):
        if self.tip is not None:
            return
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        try:
            self.tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        box = tk.Frame(self.tip, bg="#1b2438", bd=1, relief="solid")
        box.pack()
        tk.Label(box, text=self.text, justify="left", bg="#1b2438",
                 fg=self.color or FG, bd=0, padx=8, pady=5,
                 font=("Segoe UI", 9), wraplength=540).pack(
                     anchor="w", pady=(0, 2) if self.warn else 0)
        if self.warn:
            tk.Label(box, text=self.warn, justify="left", bg="#1b2438",
                     fg="#ff6b6b", bd=0, padx=8, pady=5,
                     font=("Segoe UI", 9), wraplength=540).pack(anchor="w")

    def hide(self, _event=None):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class GainSlider(tk.Canvas):
    """Canvas 自绘的横向滑块：深色轨道 + 高亮滑块，拖拽实时同步输入框。"""

    MIN, MAX, STEP = 0.2, 3.0, 0.05

    def __init__(self, parent, value, var, on_commit=None, width=100, height=18,
                 minv=None, maxv=None, step=None):
        super().__init__(parent, width=width, height=height, bg=CARD,
                         highlightthickness=0, bd=0)
        self._cw, self._ch = width, height
        self.MIN = self.MIN if minv is None else float(minv)
        self.MAX = self.MAX if maxv is None else float(maxv)
        self.STEP = self.STEP if step is None else float(step)
        self._var = var
        self.on_commit = on_commit
        self._value = self._clamp(value)
        self._pad = 8
        self.dragging = False
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.redraw()

    def _clamp(self, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0.0 if self.MIN < 0 else 1.0
        v = max(self.MIN, min(self.MAX, v))
        return round(v / self.STEP) * self.STEP

    def _x_of(self, value):
        t = (value - self.MIN) / (self.MAX - self.MIN)
        return self._pad + t * (self._cw - 2 * self._pad)

    def _value_of(self, x):
        t = (x - self._pad) / (self._cw - 2 * self._pad)
        return self._clamp(self.MIN + max(0.0, min(1.0, t)) * (self.MAX - self.MIN))

    def redraw(self):
        self.delete("all")
        y = self._ch / 2
        x0, x1 = self._pad, self._cw - self._pad
        kx = self._x_of(self._value)
        self.create_line(x0, y, x1, y, fill=TRACK, width=7, capstyle="round")
        self.create_line(x0, y, max(x0, kx), y, fill=ACCENT, width=7, capstyle="round")
        self.create_oval(kx - 6, y - 6, kx + 6, y + 6, fill=GOLD,
                         outline="#b8860b", width=2)

    def set(self, value):
        value = self._clamp(value)
        if abs(value - self._value) < 1e-6:
            return
        self._value = value
        self.redraw()

    def _update(self, x):
        value = self._value_of(x)
        if abs(value - self._value) < 1e-6:
            return
        self._value = value
        self.redraw()
        self._var.set(f"{value:.2f}")

    def _press(self, event):
        self.dragging = True
        self._update(event.x)

    def _drag(self, event):
        self._update(event.x)

    def _release(self, event):
        self.dragging = False
        self._update(event.x)
        if self.on_commit:
            self.on_commit(self._value)


class App:
    def __init__(self, autostart=False):
        self.autostart = autostart
        self.root = tk.Tk()
        self.root.report_callback_exception = self._tk_error
        self.root.title(f"{APP_NAME} — Switch 手柄体感桥")
        self._restore_geometry()
        self.root.minsize(800, 820)
        self.root.configure(bg=BG)
        try:
            self.root.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass

        self.logq = queue.Queue()
        self._preset_dirty = False
        self.actions = queue.Queue()   # 托盘 → 主线程的动作队列（tkinter 不能跨线程调用）
        self._closing = False
        self.cfg_path = os.path.join(data_dir(), "betop_config.json")
        self.bridge = Bridge(load_cfg(self.cfg_path), cfg_path=self.cfg_path,
                             port=DSU_PORT)
        self.bridge.log_sink = self._on_log
        self.tray = None
        self._auto_state = autostart_enabled()
        # 程序被移动/换了打包方式后，把旧路径的自启项修正为当前路径
        if self._auto_state and current_autostart_command() != autostart_command():
            set_autostart(True)

        self.active_slot = 0
        self._build_ui()
        self.select_slot(0)
        self.reload_presets()
        self.root.protocol("WM_DELETE_WINDOW", self.on_window_close)
        self.root.after(300, self._poll)
        self._start_tray()
        if self.autostart:
            self.root.withdraw()
            self.root.after(300, self.start)

    # ---------------- UI ----------------
    def _build_ui(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 6))
        try:
            logo = Image.open(resource_path(os.path.join("assets", "icon_256.png")))
            logo = logo.resize((56, 56), Image.LANCZOS)
            self._icon_img = ImageTk.PhotoImage(logo)
            tk.Label(head, image=self._icon_img, bg=BG).pack(side="left")
        except Exception:
            self._icon_img = None
        box = tk.Frame(head, bg=BG)
        box.pack(side="left", padx=12)
        tk.Label(box, text=APP_NAME, font=("Segoe UI", 18, "bold"),
                 fg=FG, bg=BG).pack(anchor="w")
        tk.Label(box, text="Switch 手柄体感桥 · DSU/Cemuhook", font=("Segoe UI", 9),
                 fg=MUTED, bg=BG).pack(anchor="w")

        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", padx=20, pady=(4, 8))
        self.btn_start = self._button(btns, "启动", self.start, "#2563eb")
        self.btn_start.pack(side="left")
        self.btn_start.configure(relief="raised", bd=2, highlightthickness=1,
                                 highlightbackground="#93c5fd",
                                 bg="#2563eb", fg="#ffffff",
                                 activebackground="#1d4ed8",
                                 activeforeground="#ffffff")
        self.btn_stop = self._button(btns, "停止", self.stop, "#b91c1c")
        self.btn_stop.pack(side="left", padx=8)
        self.btn_stop.configure(relief="raised", bd=2, highlightthickness=1,
                                highlightbackground="#f19a9a")
        data_btn = self._button(btns, "数据目录", self.open_dir, "#3a4358")
        data_btn.pack(side="left")
        Tooltip(data_btn, "普通用户无需打开。\n用于备份配置，或反馈问题时查看 switchbridge.log。")

        self.auto_var = tk.BooleanVar(value=self._auto_state)
        tk.Checkbutton(
            btns, text="开机自启（开机运行自启后将在托盘运行，不显示窗口）",
            variable=self.auto_var, command=self.toggle_autostart,
            bg=BG, fg="#ffffff", activebackground=BG, activeforeground="#ffffff",
            selectcolor=BG, bd=0, highlightthickness=0,
            font=("Segoe UI", 9), cursor="hand2").pack(side="left", padx=(16, 0))

        topcard = tk.Frame(self.root, bg=CARD)
        topcard.pack(fill="x", padx=20, pady=(8, 0))
        self.state_lbl = tk.Label(topcard, text="● 已停止", font=("Segoe UI", 11, "bold"),
                                  fg=RED, bg=CARD, anchor="w")
        self.state_lbl.grid(row=0, column=0, columnspan=4, sticky="w",
                            padx=14, pady=(10, 4))
        tabs = tk.Frame(topcard, bg=CARD)
        tabs.grid(row=1, column=0, columnspan=4, sticky="w", padx=12, pady=(0, 8))
        self.slot_buttons = []
        for slot in range(4):
            b = tk.Button(tabs, text="①②③④"[slot], font=("Segoe UI", 10, "bold"),
                          bg=SLOT_IDLE, fg=FG, activebackground=ACCENT,
                          relief="flat", bd=0, padx=10, pady=2,
                          command=lambda s=slot: self.select_slot(s))
            b.pack(side="left", padx=(0, 4))
            self.slot_buttons.append(b)
        b2 = tk.Button(tabs, text="⟲  重置所有槽位的灵敏度/零点/平滑", font=("Segoe UI", 9, "bold"),
                       bg="#264653", fg="#d8f3ef", activebackground="#2f5a6b",
                       activeforeground="#ffffff", relief="solid", bd=1,
                       highlightthickness=1, highlightbackground="#3f7a8a",
                       padx=12, pady=3, cursor="hand2", command=self.reset_every_slot)
        b2.pack(side="left", padx=(18, 0))
        Tooltip(b2, "把所有已连接槽位的灵敏度、姿势零点和平滑恢复默认。")
        b3 = tk.Button(tabs, text="⟲  重置所有槽位的校准数据", font=("Segoe UI", 9, "bold"),
                       bg="#264653", fg="#d8f3ef", activebackground="#2f5a6b",
                       activeforeground="#ffffff", relief="solid", bd=1,
                       highlightthickness=1, highlightbackground="#3f7a8a",
                       padx=12, pady=3, cursor="hand2",
                       command=self.reset_all_calibration_all)
        b3.pack(side="left", padx=(8, 0))
        Tooltip(b3, "清除所有已连接槽位的轴向映射、侧倾/左右补偿和陀螺量程",
                    warn="如果已经调好了所有设备的校准数据，请谨慎点击，\n重置后可能会导致手柄体感出现错乱、不跟手、自动偏移等问题。")
        card = tk.Frame(self.root, bg=CARD)
        card.grid_columnconfigure(0, minsize=140)
        card.grid_columnconfigure(1, minsize=300)
        card.grid_columnconfigure(2, minsize=40)
        card.pack(fill="x", padx=20, pady=8)
        devrow = tk.Frame(topcard, bg=CARD)
        devrow.grid(row=2, column=0, columnspan=4, sticky="w",
                    padx=12, pady=(0, 10))
        self.slot_device = tk.Label(devrow, text="（空槽位）",
                                    font=("Segoe UI", 13, "bold"),
                                    fg=DEVICE_FG, bg=CARD, anchor="w")
        self.slot_device.pack(side="left")
        tk.Button(devrow, text="重命名", font=("Segoe UI", 8), bg=SLOT_IDLE,
                  fg=FG, activebackground="#37456b", activeforeground=FG,
                  relief="flat", bd=0, padx=10, pady=2, cursor="hand2",
                  command=self.rename_pad).pack(side="left", padx=(8, 0))

        self.setting_ui = {}
        tips = {
            "pitch_gain": "正面朝上水平放置，围绕左右方向【X轴】抬头低头的灵敏度(陀螺pitch轴)。",
            "yaw_gain": "正面朝上水平放置，围绕竖直方向【Z 轴】左右旋转的灵敏度（陀螺仪yaw轴）。",
            "pitch_zero_deg": "可以将手柄抬头或者低头一定的角度，使其设置为水平正面朝上的角度0°。\n"
                              "游戏若用重力判断上下，设置后可以在习惯的抬头或者低头的握持角度作为初始的水平角度，"
                              "然后开始手腕翻转触发抬头低头，而不需要必须将手柄水平放置。\n"
                              "范围 -90~90 度。",
            "smooth": "陀螺仪低通滤波，0 表示关闭。\n"
                      "数值越大，手柄静止或轻微抖动时，镜头不容易跟着抖，但跟随延迟越明显。\n"
                      "0：不滤波，最跟手，静止时可能轻微抖动；\n"
                      "0.2~0.4：轻度平滑，适合多数手柄；\n"
                      "0.5 以上：延迟和自动偏移风险明显增大，不建议。\n"
                      "调整后立即生效，可以边转边调。",
            "gyro_dps": "量程指手柄陀螺仪能测的最大转动速度，程序靠它把原始读数换算成真实转速，"
                         "填错会让所有转动按比例失真：\n"
                         "填大 - 转动被放大，容易转过头，停下后镜头可能还会自己偏移；\n"
                         "填小 - 转动被缩小，转半天画面才动一点。\n"
                         "所以体感能正常使用的情况下不用调节，只有出现了体感转不动不跟手"
                         "或者体感停止后镜头还会自己动等问题时才调节。\n"
                         "一般手柄默认是 2000，北通鲲鹏20绝尘白实测填 1000 比较合适，"
                         "软件已经预设了这款手柄的参数方案。\n"
                         "自动标定轴向的时候会自动调节陀螺量程，如果还出现了上述问题，可以点「自动校验量程」，但是结果也仅供参考，最终还是需要再按实际体验微调。",
        }
        specs = [
            ("pitch_gain", "上下 X 灵敏度", 0.2, 3.0, 0.05, 2),
            ("yaw_gain", "左右 Y 灵敏度", 0.2, 3.0, 0.05, 2),
            ("pitch_zero_deg", "姿势零点", -90.0, 90.0, 1.0, 0),
            ("smooth", "平滑", 0.0, 0.6, 0.05, 2),
        ]
        for i, (key, label, lo, hi, step, dec) in enumerate(specs):
            lf = tk.Frame(card, bg=CARD)
            lf.grid(row=0 + i, column=0, sticky="w", padx=(14, 6), pady=2)
            lf.configure(width=140, height=22)
            lf.grid_propagate(False)
            lf.pack_propagate(False)
            tk.Label(lf, text=label, font=("Segoe UI", 9), fg=MUTED,
                     bg=CARD).pack(side="left")
            if key in tips:
                badge = self._info_badge(lf, tips[key])
                badge.pack(side="left", padx=(6, 0))
            self.setting_ui[key] = self._gain_cell(
                card, 0 + i, 1, lambda v, k=key: self._apply_setting(k, v),
                slider_width=230, minv=lo, maxv=hi, step=step,
                entry_width=5, initial=0.0, decimals=dec)
            IconButton(card, "↺", lambda k=key: self.reset_setting(k),
                       tip="恢复这一项的默认值").grid(
                           row=0 + i, column=2, sticky="w", padx=(10, 0), pady=2)

        rbrow = tk.Frame(card, bg=CARD)
        rbrow.grid(row=6, column=0, columnspan=2, sticky="w",
                   padx=14, pady=(10, 2))
        b1 = tk.Button(rbrow, text="⟲  重置当前槽位的灵敏度/零点/平滑", font=("Segoe UI", 9, "bold"),
                       bg="#4a2b2b", fg="#ffd9d9", activebackground="#5f3737",
                       activeforeground="#fff0f0", relief="solid", bd=1,
                       highlightthickness=1, highlightbackground="#8a5a5a",
                       width=28, padx=2, pady=3, cursor="hand2", command=self.reset_all)
        b1.pack(side="left")
        Tooltip(b1, "把当前槽位的灵敏度、姿势零点和平滑恢复默认，不影响轴向、补偿和量程")

        axrow = tk.Frame(card, bg=CARD)
        tk.Label(card, text="以下选项仅在体感的运动有问题时调节，如果使用正常请不要乱动，否则反而会有问题。",
                 font=("Segoe UI", 9, "bold"), fg="#f5c542", bg=CARD,
                 anchor="w", justify="left", wraplength=720).grid(
                     row=7, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 2))
        axrow.grid(row=8, column=0, columnspan=3, sticky="w", padx=14, pady=(2, 6))
        ax1 = tk.Button(axrow, text="🎯  自动标定轴向", font=("Segoe UI", 10, "bold"),
                        bg="#2b3a4a", fg="#d9ecff", activebackground="#37495c",
                        activeforeground="#ffffff", relief="solid", bd=1,
                        highlightthickness=1, highlightbackground="#4a5f7a",
                        padx=13, pady=4, cursor="hand2", command=self.start_axis_calib)
        self.axis_btn = ax1
        ax1.grid(row=0, column=0, sticky="w")
        Tooltip(ax1, "按提示做六个动作，自动推算手柄轴向校准体感方向，并进行补偿，以及校验陀螺量程。")
        tk.Label(axrow, text="←如果体感方向完全错乱点击此按钮进行重定向", font=("Segoe UI", 9),
                 fg="#ffffff", bg=CARD).grid(row=0, column=1, sticky="w", padx=(10, 0))
        lf = tk.Frame(axrow, bg=CARD)
        lf.grid(row=1, column=0, sticky="w", pady=(6, 0))
        lf.configure(width=140, height=22)
        lf.grid_propagate(False)
        lf.pack_propagate(False)
        tk.Label(lf, text="轴向映射", font=("Segoe UI", 9), fg=MUTED,
                 bg=CARD).pack(side="left")
        self._info_badge(
            lf,
            "体感的 X，Y，Z 轴的六个方向").pack(side="left", padx=(5, 0))
        link = tk.Label(axrow, text="重置", font=("Segoe UI", 9, "underline"),
                        fg="#38bdf8", bg=CARD, cursor="hand2")
        link.grid(row=1, column=1, sticky="w", padx=(12, 0), pady=(6, 0))
        link.bind("<Button-1>", lambda _e: self.reset_axis())
        Tooltip(link, "只清除自动标定的轴向映射，也就是校准后的体感方向，恢复内置的轴映射；\n"
                      "不改变补偿和量程。")
        for i, (key, label, lo, hi, step, dec) in enumerate([
                ("lean_comp", "侧倾补偿", -1.5, 1.5, 0.01, 3),
                ("yaw_comp", "左右补偿", -0.5, 0.5, 0.01, 3),
                ("yaw_abs_comp", "转向补偿", -0.5, 0.5, 0.01, 3)]):
            lf = tk.Frame(card, bg=CARD)
            lf.grid(row=9 + i, column=0, sticky="w", padx=(14, 6), pady=2)
            lf.configure(width=140, height=22)
            lf.grid_propagate(False)
            lf.pack_propagate(False)
            tk.Label(lf, text=label, font=("Segoe UI", 9), fg=MUTED,
                     bg=CARD).pack(side="left")
            _tips = {
                "lean_comp": "正面朝上水平放置时，围绕前后方向【Y轴】左右侧倾时会轻微左右转，就调这里；\n自动标定会写入一个值，可在此微调。",
                "yaw_comp": "正面朝上水平放置时，围绕竖直方向【Z轴】左右旋转时会轻微上移，就调这里；\n自动标定会写入一个值，可在此微调。",
                "yaw_abs_comp": "左右转都会上移、且左右补偿无法同时修正时使用；数值越大，按压越强。",
            }
            self._info_badge(lf, _tips[key]).pack(side="left", padx=(5, 0))
            self.setting_ui[key] = self._gain_cell(
                card, 9 + i, 1, lambda v, k=key: self._apply_setting(k, v),
                slider_width=230, minv=lo, maxv=hi, step=step,
                entry_width=5, initial=0.0, decimals=dec)
            IconButton(card, "↺", lambda k=key: self.reset_setting(k),
                       tip="恢复这一项的默认值").grid(
                           row=9 + i, column=2, sticky="w", padx=(10, 0), pady=2)

        lf = tk.Frame(card, bg=CARD)
        lf.grid(row=13, column=0, sticky="w", padx=(14, 6), pady=2)
        lf.configure(width=140, height=22)
        lf.grid_propagate(False)
        lf.pack_propagate(False)
        tk.Label(lf, text="陀螺量程 °/s", font=("Segoe UI", 9), fg=MUTED,
                 bg=CARD).pack(side="left")
        self._info_badge(lf, tips["gyro_dps"]).pack(side="left", padx=(5, 0))
        self.setting_ui["gyro_dps"] = self._gain_cell(
            card, 13, 1, lambda v: self._apply_setting("gyro_dps", v),
            slider_width=230, minv=0.0, maxv=4000.0, step=100.0,
            entry_width=5, initial=0.0, decimals=0)
        IconButton(card, "↺", lambda: self.reset_setting("gyro_dps"),
                   tip="恢复这一项的默认值").grid(
                       row=13, column=2, sticky="w", padx=(10, 0), pady=2)
        self.calib_btn = tk.Button(card, text="🎯  自动校验量程", font=("Segoe UI", 8, "bold"),
                                   bg="#3a4358", fg=FG, activebackground="#4a566e",
                                   activeforeground=FG, relief="solid", bd=1,
                                   highlightthickness=1, highlightbackground="#5a6f8a",
                                   padx=8, pady=2, cursor="hand2",
                                   command=self.start_gyro_calib)
        self.calib_btn.grid(row=13, column=3, sticky="w", padx=(10, 0), pady=2)
        Tooltip(self.calib_btn, "按提示做三步测量，自动估算陀螺量程；\n如果经过自动标定轴向校准后还有问题，可以先试试这个自动校验量程，\n如果还有问题则只能根据实际情况微调左边的滑动条。")
        crow = tk.Frame(card, bg=CARD)
        crow.grid(row=14, column=0, columnspan=3, sticky="w", padx=14, pady=(8, 10))
        cb = tk.Button(crow, text="⟲  重置当前槽位校准数据", font=("Segoe UI", 9, "bold"),
                       bg="#4a2b2b", fg="#ffd9d9", activebackground="#5f3737",
                       activeforeground="#fff0f0", relief="solid", bd=1,
                       highlightthickness=1, highlightbackground="#7a3a3a",
                       width=20, padx=2, pady=3, cursor="hand2",
                       command=self.reset_all_calibration)
        cb.pack(side="left")
        Tooltip(cb, "清除自动标定轴向、侧倾/左右补偿和陀螺量程，恢复内置默认")

        prow = 13
        pcard = tk.Frame(self.root, bg=CARD)
        pcard.pack(fill="x", padx=20, pady=(0, 8))
        pframe = tk.Frame(pcard, bg=CARD)
        pframe.pack(anchor="w", padx=14, pady=10)
        tk.Label(pframe, text="方案：", font=("Segoe UI", 9, "bold"), fg=FG,
                 bg=CARD).pack(side="left", padx=(0, 6))
        self.preset_var = tk.StringVar(value="")
        style = ttk.Style()
        style.configure("Preset.TCombobox", padding=(4, 4, 4, 4))
        self.preset_box = ttk.Combobox(pframe, textvariable=self.preset_var,
                                       values=[], width=20, state="readonly",
                                       style="Preset.TCombobox",
                                       font=("Segoe UI", 9))
        self.preset_box.pack(side="left")
        self.preset_box.bind("<<ComboboxSelected>>", self._on_preset_selected)
        self._button(pframe, "保存", self.save_preset, "#3a4358").pack(
            side="left", padx=(6, 0))
        self._button(pframe, "另存为", self.save_preset_as, "#3a4358").pack(
            side="left", padx=(4, 0))
        self._button(pframe, "重命名", self.rename_preset, "#3a4358").pack(
            side="left", padx=(4, 0))
        self._button(pframe, "删除", self.delete_preset, "#3a4358").pack(
            side="left", padx=(4, 0))
        self.saved_lbl = tk.Label(pframe, text="", font=("Segoe UI", 9),
                                  fg=GREEN, bg=CARD, anchor="w")
        self.saved_lbl.pack(side="left", padx=(12, 0))
        self.pframe = pframe

        self.log = scrolledtext.ScrolledText(
            self.root, bg="#0b0f18", fg="#b9c6dc", insertbackground=FG,
            font=("Consolas", 9), relief="flat", wrap="word", height=12)
        self.log.pack(fill="both", expand=True, padx=20, pady=(0, 6))
        self.log.configure(state="disabled")

        tk.Label(self.root, text=f"v{APP_VER} · GPL-3.0 · 体感数据仅在本机回环传输",
                 font=("Segoe UI", 8), fg=MUTED, bg=BG).pack(pady=(0, 10))

    def _button(self, parent, text, cmd, color):
        return tk.Button(parent, text=text, command=cmd, bg=color,
                         fg="#0b0f18" if color == ACCENT else FG,
                         activebackground=color, activeforeground=FG,
                         relief="flat", bd=0, padx=14, pady=6,
                         font=("Segoe UI", 9, "bold"), cursor="hand2")

    # ---------------- 行为 ----------------
    def _on_log(self, line):
        logging.info(line)
        self._queue_log(line)

    def _tk_error(self, *args):
        logging.error("Tk 回调异常", exc_info=args)
        try:
            self._append("[系统] 界面异常，详情见 switchbridge.log")
        except Exception:
            pass

    def _mark_preset_dirty(self):
        self._preset_dirty = True

    def _confirm_save_preset(self):
        if not getattr(self, "_preset_dirty", False):
            return True
        res = messagebox.askyesnocancel(
            "保存方案",
            "当前方案有未保存的改动。\n\n"
            "是：保存\n否：不保存\n取消：不停止",
            parent=self.root)
        if res is None:
            return False
        if res:
            name = self.preset_var.get().strip()
            if not name or name == PRESET_NEW:
                self.save_preset_as()
                name = self.preset_var.get().strip()
                if not name:
                    return False
            else:
                self.bridge.save_preset(name)
            self._preset_dirty = False
        return True

    def start(self):
        self._calib_abort()
        if self.bridge.status()["running"]:
            return
        logging.info("启动体感桥")
        self.bridge.cfg = load_cfg(self.cfg_path)
        self.bridge.start()
        self._append("[系统] 正在启动…")

    def stop(self):
        if not self._confirm_save_preset():
            return
        self._calib_abort()
        logging.info("停止体感桥")
        self.bridge.stop()
        self._append("[系统] 已停止")

    def open_dir(self):
        try:
            os.startfile(data_dir())
        except Exception as exc:
            self._append(f"[系统] 打开目录失败: {exc}")

    def toggle_autostart(self):
        self.apply_autostart(self.auto_var.get())

    def apply_autostart(self, want):
        want = bool(want)
        if set_autostart(want):
            self._auto_state = want
            self.auto_var.set(want)
            if self.tray is not None:
                try:
                    self.tray.update_menu()
                except Exception:
                    pass
            self._append("[系统] 开机自启已" + ("开启" if want else "关闭"))
        else:
            self.auto_var.set(self._auto_state)
            self._append("[系统] 写入开机启动项失败（权限不足？）")

    def _ui_path(self):
        return os.path.join(data_dir(), "ui.json")

    def _restore_geometry(self):
        sh = self.root.winfo_screenheight()
        sw = self.root.winfo_screenwidth()
        work_h = sh
        try:
            import ctypes

            class _RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            _r = _RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                    0x0030, 0, ctypes.byref(_r), 0):
                work_h = max(600, _r.bottom - _r.top)
        except Exception:
            work_h = sh
        # 工作区高度再减标题栏/边框余量
        default = "800x%d+%d+0" % (max(820, work_h - 44),
                                   max(0, (sw - 800) // 2))
        g = default
        saved = None
        try:
            with open(self._ui_path(), encoding="utf-8") as f:
                saved = json.load(f).get("geometry")
        except Exception:
            saved = None
        if saved:
            g = saved
        else:
            try:
                self.root.state("zoomed")
                self.root.update_idletasks()
                max_h = self.root.winfo_height()
                self.root.state("normal")
                if max_h > 400:
                    self.root.update_idletasks()
                    deco = max(0, self.root.winfo_rooty() - self.root.winfo_y())
                    sw = self.root.winfo_screenwidth()
                    self.root.geometry("800x%d+%d+0" % (
                        max_h - deco, max(0, (sw - 800) // 2)))
                else:
                    self.root.geometry(default)
                return
            except Exception:
                pass
            g = default
        try:
            self.root.geometry(g)
            self.root.update_idletasks()
            # 扣除标题栏/边框，避免底部超出屏幕
            extra = max(0, self.root.winfo_rooty() - self.root.winfo_y())
            if extra and self.root.winfo_height() + extra > self.root.winfo_screenheight():
                self.root.geometry("%dx%d+%d+0" % (
                    self.root.winfo_width(),
                    self.root.winfo_screenheight() - extra,
                    self.root.winfo_x()))
                self.root.update_idletasks()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            if x < -w + 80 or y < -h + 80 or x > sw - 80 or y > sh - 80:
                self.root.geometry(default)
        except Exception:
            self.root.geometry(default)

    def _save_geometry(self):
        try:
            if self.root.state() != "normal":
                return
            w, h = self.root.winfo_width(), self.root.winfo_height()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            data = {}
            try:
                with open(self._ui_path(), encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            data["geometry"] = "%dx%d+%d+%d" % (w, h, x, y)
            tmp = self._ui_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._ui_path())
        except Exception:
            pass

    def _close_prefs(self):
        try:
            with open(self._ui_path(), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_close_prefs(self, action=None, ask=None):
        data = self._close_prefs()
        if action is not None:
            data["close_action"] = action
        if ask is not None:
            data["close_ask"] = bool(ask)
        try:
            tmp = self._ui_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._ui_path())
        except Exception:
            pass

    def on_window_close(self):
        prefs = self._close_prefs()
        action = prefs.get("close_action")
        ask = prefs.get("close_ask", True)
        if not ask and action in ("hide", "exit"):
            self.quit() if action == "exit" else self.hide_to_tray()
            return
        choice, remember = self._ask_close_action()
        if choice is None:
            return
        if remember:
            self._save_close_prefs(action=choice, ask=False)
        if choice == "exit":
            self.quit()
        else:
            self.hide_to_tray()

    def _ask_close_action(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("关闭 SwitchBridge")
        dlg.configure(bg="#243149", highlightbackground="#4a5f85", highlightthickness=2)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        tk.Label(dlg, text="关闭窗口时要怎么做？", bg="#243149", fg=FG,
                 font=("Segoe UI", 10, "bold")).pack(padx=22, pady=(18, 8))
        remember_var = tk.BooleanVar(value=False)
        tk.Checkbutton(dlg, text="不再提示（记住我的选择）", variable=remember_var,
                       bg="#243149", fg="#b9c6de", selectcolor=BG, activebackground="#243149",
                       activeforeground=FG).pack(anchor="w", padx=22)
        row = tk.Frame(dlg, bg="#243149")
        row.pack(padx=22, pady=(14, 18))
        result = {"choice": None}

        def pick(value):
            result["choice"] = value
            dlg.destroy()

        tk.Button(row, text="隐藏到托盘", font=("Segoe UI", 9, "bold"),
                  bg="#2b3a4a", fg="#d9ecff", activebackground="#37495c",
                  activeforeground="#ffffff", relief="solid", bd=1,
                  padx=14, pady=4, cursor="hand2",
                  command=lambda: pick("hide")).pack(side="left")
        tk.Button(row, text="直接关闭", font=("Segoe UI", 9, "bold"),
                  bg="#7a2b2b", fg="#ffd9d9", activebackground="#8f3535",
                  activeforeground="#ffffff", relief="solid", bd=1,
                  padx=14, pady=4, cursor="hand2",
                  command=lambda: pick("exit")).pack(side="left", padx=(8, 0))
        tk.Button(row, text="取消", font=("Segoe UI", 9),
                  bg="#3a4358", fg=FG, activebackground="#4a566e",
                  activeforeground=FG, relief="solid", bd=1,
                  padx=12, pady=4, cursor="hand2",
                  command=dlg.destroy).pack(side="left", padx=(8, 0))
        dlg.update_idletasks()
        _w = dlg.winfo_reqwidth()
        _h = dlg.winfo_reqheight()
        _x = self.root.winfo_rootx() + (self.root.winfo_width() - _w) // 2
        _y = self.root.winfo_rooty() + (self.root.winfo_height() - _h) // 2
        dlg.geometry("+%d+%d" % (max(0, _x), max(0, _y)))
        dlg.grab_set()
        self.root.wait_window(dlg)
        return result["choice"], remember_var.get()

    def hide_to_tray(self):
        self._save_geometry()
        self.root.withdraw()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _gain_cell(self, parent, row, col, on_apply, slider_width=96,
                   minv=None, maxv=None, step=None, entry_width=4,
                   initial=1.0, decimals=2):
        """滑块 + 输入框组合，拖拽/输入互相同步。"""
        frame = tk.Frame(parent, bg=CARD)
        frame.grid(row=row, column=col, padx=4, pady=2, sticky="w")
        var = tk.StringVar(value=f"{initial:.2f}")
        slider = GainSlider(frame, initial, var, width=slider_width, height=18,
                            minv=minv, maxv=maxv, step=step)
        slider.grid(row=0, column=0, padx=(0, 6))
        ent = tk.Entry(frame, textvariable=var, width=entry_width, justify="center",
                       bg="#0b0f18", fg=FG, insertbackground=FG, relief="flat",
                       highlightthickness=1, highlightbackground="#2a3550",
                       highlightcolor=ACCENT)
        ent.grid(row=0, column=1)

        def commit(value=None):
            try:
                v = float(var.get() if value is None else value)
            except ValueError:
                return
            got = on_apply(v)
            if got is not None:
                var.set(f"{got:.{decimals}f}")
                slider.set(got)

        slider.on_commit = commit
        ent.bind("<Return>", lambda ev: commit())
        ent.bind("<FocusOut>", lambda ev: commit())
        return {"slider": slider, "var": var, "ent": ent, "decimals": decimals}

    @staticmethod
    def _set_gain_ui(ui, value):
        ui["slider"].set(value)
        ui["var"].set(f"{value:.{ui.get('decimals', 2)}f}")

    def _apply_setting(self, key, value):
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return None
        self._mark_preset_dirty()
        return self.bridge.set_device_setting(dev, key, value)

    def select_slot(self, slot):
        self.active_slot = slot
        for i, b in enumerate(self.slot_buttons):
            b.configure(bg=ACCENT if i == slot else SLOT_IDLE,
                        fg="#08101c" if i == slot else FG)
        self.refresh_setting_ui()

    def _active_key(self):
        pad = getattr(self, "_pads_by_slot", {}).get(self.active_slot)
        return pad.get("key", "") if pad else ""

    def refresh_setting_ui(self):
        dev_key = self._active_key()
        conf = self.bridge.device_conf(dev_key) if dev_key else dict(Bridge.DEVICE_DEFAULTS)
        for key, ui in self.setting_ui.items():
            try:
                focused = self.root.focus_get() is ui["ent"]
            except Exception:
                focused = False
            if not focused and not ui["slider"].dragging:
                val = float(conf.get(key, 0.0))
                if key == "gyro_dps":
                    try:
                        val = float(self.bridge.effective_gyro_dps(dev_key))
                    except Exception:
                        pass
                elif key == "lean_comp":
                    try:
                        val = float(self.bridge.effective_lean_comp(dev_key))
                    except Exception:
                        pass
                self._set_gain_ui(ui, val)

    # ---------------- 方案 ----------------
    def reload_presets(self):
        names = self.bridge.list_presets()
        self.preset_box.configure(values=[PRESET_NEW] + names)
        active = self.bridge.active_preset_name()
        if active in names:
            self.preset_var.set(active)
        elif not names:
            self.preset_var.set("")

    def _on_preset_selected(self, _event=None):
        value = self.preset_var.get()
        if value == PRESET_NEW:
            if not (self.bridge.status().get("pads") or []):
                self._warn_no_pad()
                self.preset_var.set(self.bridge.active_preset_name() or "")
                return
            self.save_preset_as()
            return
        if value and self.bridge.load_preset(value):
            self.refresh_setting_ui()
            self._preset_dirty = False
            self._flash(f"已加载「{value}」")
            self._append(f"[系统] 已加载方案: {value}")

    def _warn_no_pad(self):
        messagebox.showwarning("没有检测到手柄",
                               "没有检测到手柄，请先连接手柄并启动。",
                               parent=self.root)

    def _flash(self, text, color=None):
        """在方案栏「删除」按钮后显示简短提示。"""
        try:
            self.saved_lbl.configure(text=text, fg=color or GREEN)
            if getattr(self, "_flash_job", None):
                try:
                    self.root.after_cancel(self._flash_job)
                except Exception:
                    pass
            self._flash_job = self.root.after(
                2500, lambda: self.saved_lbl.configure(text=""))
        except Exception:
            pass

    def save_preset(self):
        name = self.preset_var.get().strip()
        if not name or name == PRESET_NEW:
            self.save_preset_as()
            return
        if self.bridge.save_preset(name):
            self.reload_presets()
            self.preset_var.set(name)
            self._preset_dirty = False
            self._flash(f"已保存「{name}」")
            self._append(f"[系统] 方案已保存: {name}")
        else:
            self._warn_no_pad()

    def save_preset_as(self):
        if not (self.bridge.status().get("pads") or []):
            self._warn_no_pad()
            self.reload_presets()
            return
        name = simpledialog.askstring("新建方案", "给这套参数起个名字：",
                                      parent=self.root)
        if not name or not name.strip():
            self.reload_presets()
            return
        name = name.strip()
        # 新建方案：直接保存当前参数，不做任何重置
        if self.bridge.save_preset(name):
            self.reload_presets()
            self.preset_var.set(name)
            self._preset_dirty = False
            self._flash(f"已新建「{name}」")
            self._append(f"[系统] 新建方案: {name}（已保存当前参数）")
        else:
            self._warn_no_pad()

    def rename_pad(self):
        slot = self.active_slot
        st = self.bridge.status()
        by_slot = {p["slot"]: p for p in (st.get("pads") or [])}
        if slot not in by_slot:
            self._warn_no_pad()
            return
        key = by_slot[slot].get("key", "")
        cur = self.bridge.device_alias(key) or (by_slot[slot].get("product") or "")
        name = simpledialog.askstring("重命名手柄",
                                      "显示名称（留空恢复默认）：",
                                      initialvalue=cur, parent=self.root)
        if name is None:
            return
        self.bridge.set_device_alias(key, name)
        self._flash("已重命名" if name.strip() else "已恢复默认名")
        self._append(f"[系统] 设备已重命名: {name.strip() or '默认'}")

    def rename_preset(self):
        name = self.preset_var.get()
        if not name or name == PRESET_NEW:
            return
        new = simpledialog.askstring("重命名方案", "新名称：",
                                     initialvalue=name, parent=self.root)
        if not new or not new.strip() or new.strip() == name:
            return
        new = new.strip()
        if self.bridge.rename_preset(name, new):
            self.reload_presets()
            self.preset_var.set(new)
            self._flash(f"已重命名为「{new}」")
            self._append(f"[系统] 方案已重命名为: {new}")
        else:
            messagebox.showwarning("重命名失败", "名字已存在或方案不存在",
                                   parent=self.root)

    def delete_preset(self):
        name = self.preset_var.get()
        if not name or name == PRESET_NEW:
            return
        if messagebox.askyesno("删除方案", f"确定删除「{name}」？", parent=self.root):
            self.bridge.delete_preset(name)
            self.preset_var.set("")
            self.reload_presets()
            self._flash(f"已删除「{name}」")
            self._append(f"[系统] 方案已删除: {name}")

    def _info_badge(self, parent, text):
        c = tk.Canvas(parent, width=16, height=16, bg=CARD,
                      highlightthickness=0, bd=0)
        c.create_oval(1, 1, 15, 15, outline=ACCENT, width=1)
        c.create_text(8, 8, text="?", fill=ACCENT, font=("Segoe UI", 8, "bold"))
        Tooltip(c, text)
        return c

    def stop_axis_calib(self):
        self._calib_token = getattr(self, "_calib_token", 0) + 1
        try:
            self.bridge.cancel_gyro_calib()
        except Exception:
            pass
        self._restore_axis_btn()
        self._append_orange("[标定] 已停止轴向标定")

    def _restore_axis_btn(self):
        try:
            self.axis_btn.configure(text="🎯  自动标定轴向", bg="#2b3a4a",
                                    fg="#d9ecff", activebackground="#37495c",
                                    activeforeground="#ffffff",
                                    command=self.start_axis_calib)
        except Exception:
            pass

    def start_gyro_calib(self):
        dev = self._ensure_active_pad()
        if not dev:
            return
        ok = messagebox.askokcancel(
            "自动校验量程",
            "接下来分三步校验，每步 10 秒：\n\n"
            "① X轴：先让手柄正面朝上保持水平，然后围绕左右方向【X轴】来回缓慢旋转（将手柄抬头—低头）\n\n"
            "② Y轴：先让手柄正面朝上保持水平，然后围绕前后方向【Y轴】来回缓慢旋转（将手柄往左倾斜—往右倾斜）\n\n"
            "③ Z轴：先让手柄正面朝上保持水平，然后围绕竖直方向【Z轴】来回缓慢旋转（将手柄顺时针旋转—逆时针旋转）\n\n"
            "请跟着下面的日志输出栏的橙色文字操作。",
            parent=self.root)
        if not ok:
            return
        self._calib_token = getattr(self, "_calib_token", 0) + 1
        self._calib_run_token = self._calib_token
        self.bridge.start_gyro_calib(dev)
        self._calib_dev = dev
        try:
            self.calib_btn.configure(text="■  停止测量", bg="#ea580c", fg="#ffffff",
                                     activebackground="#c2410c",
                                     command=self.stop_gyro_calib)
        except Exception:
            pass
        self._calib_axes = [
            ("x", "X轴：先让手柄正面朝上保持水平，然后围绕左右方向【X轴】来回缓慢旋转（将手柄抬头—低头）。"),
            ("y", "Y轴：先让手柄正面朝上保持水平，然后围绕前后方向【Y轴】来回缓慢旋转（将手柄往左倾斜—往右倾斜）。"),
            ("z", "Z轴：先让手柄正面朝上保持水平，然后围绕竖直方向【Z轴】来回缓慢旋转（将手柄顺时针旋转—逆时针旋转）。"),
        ]
        self._calib_step(0)

    def stop_gyro_calib(self):
        self._calib_abort()
        self._append_orange("[校验] 已停止")
        self._flash("已停止校验")

    def _calib_abort(self):
        self._calib_token = getattr(self, "_calib_token", 0) + 1
        self._close_countdown()
        self._restore_axis_btn()
        try:
            self.bridge.cancel_gyro_calib()
        except Exception:
            pass
        try:
            self.calib_btn.configure(text="🎯  自动校验量程", bg="#3a4358",
                                     fg=FG, activebackground="#4a566e",
                                     command=self.start_gyro_calib)
        except Exception:
            pass

    def _calib_step(self, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if idx >= len(self._calib_axes):
            self._append_orange("[校验] 正在计算量程…")
            self.bridge.finish_gyro_calib(self._calib_dev, self._on_calib_done)
            return
        _axis, prompt = self._calib_axes[idx]
        if not prompt.endswith("。"):
            prompt += "。"
        self._append_orange("[校验] " + prompt, end="")
        self._cd_start("calib2", "秒后开始", replace=True)
        self._calib_wait(5, idx)

    def _close_countdown(self):
        if getattr(self, "_cd_active", False):
            try:
                self._cd_end()
            except Exception:
                self._cd_active = False

    def _cd_start(self, tag="calib", suffix="", replace=False):
        self._cd_tag = tag
        self._cd_suffix = suffix
        self._cd_replace = replace
        self._cd_active = True

    def _cd_clear(self):
        try:
            r = self.log.tag_ranges("cd_text")
            if r:
                self.log.delete(r[0], r[1])
        except Exception:
            pass

    def _cd_tick(self, n):
        self.log.configure(state="normal")
        if getattr(self, "_cd_replace", False):
            self._cd_clear()
            txt = " %d%s" % (n, getattr(self, "_cd_suffix", ""))
            self.log.insert("end-1c", txt,
                            ("orange", "cd_text"))
        else:
            self.log.insert("end", " %d" % n, (getattr(self, "_cd_tag", "calib"),))
        self.log.see("end")
        self.log.configure(state="disabled")

    def _cd_end(self):
        self._cd_active = False
        self.log.configure(state="normal")
        self._cd_clear()
        self.log.insert("end", "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _calib_wait(self, n, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._calib_wait(n - 1, idx))
        else:
            self._cd_end()
            self._calib_begin(idx)

    def _calib_begin(self, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        self._append_orange("[校验] 开始：", end="")
        self._cd_start("calib2")
        self.bridge.calib_capture(self._calib_dev, 10.0)
        self._calib_count(10, idx)

    def _calib_count(self, n, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._calib_count(n - 1, idx))
        else:
            self._cd_end()
            self._calib_step(idx + 1)

    def _on_calib_done(self, dps):
        tok = getattr(self, "_calib_run_token", None)
        def finish():
            if getattr(self, "_calib_token", 0) != tok:
                return
            try:
                self.calib_btn.configure(text="🎯  自动校验量程", bg="#3a4358",
                                         fg=FG, activebackground="#4a566e",
                                         command=self.start_gyro_calib)
            except Exception:
                pass
            if dps:
                self.refresh_setting_ui()
                self._mark_preset_dirty()
                self._append_orange("[校验] 自动校验量程结果：%d °/s（已保存）" % dps)
                self._flash("量程 ≈ %d °/s" % dps)
            else:
                self._append_orange("[校验] 失败：数据不足或与当前量程偏差过大，未修改")
                self._flash("校验失败")
        try:
            self.after(0, finish)
        except Exception:
            finish()

    def _append_orange(self, line, end="\n"):
        self._close_countdown()
        line = mask_sensitive(line)
        head = line.lstrip()
        if "失败" in head:
            tag = "error"
        elif head.startswith("[标定]"):
            tag = "calib"
        elif head.startswith("[校验]"):
            tag = "calib2"
        else:
            tag = "orange"
        self.log.configure(state="normal")
        self.log.insert("end", line + end, (tag,))
        self.log.tag_configure("orange", foreground="#f8fafc")
        self.log.tag_configure("calib", foreground="#38bdf8")
        self.log.tag_configure("calib2", foreground="#fb923c")
        self.log.tag_configure("error", foreground="#ff6b6b")
        self.log.tag_configure("cd_text")
        try:
            lines = int(self.log.index("end-1c").split(".")[0])
            if lines > 500:
                self.log.delete("1.0", "%d.0" % (lines - 500))
        except Exception:
            pass
        self.log.see("end")
        self.log.configure(state="disabled")

    def _ensure_active_pad(self):
        dev = self._active_key()
        if dev:
            return dev
        pads = getattr(self, "_pads_by_slot", {}) or {}
        if len(pads) == 1:
            slot = next(iter(pads))
            self.select_slot(slot)
            return self._active_key()
        if pads:
            messagebox.showwarning("没有检测到手柄", "当前槽位没有手柄，请先切到手柄所在槽位。", parent=self.root)
        else:
            self._warn_no_pad()
        return ""

    def start_axis_calib(self):
        dev = self._ensure_active_pad()
        if not dev:
            return
        ok = messagebox.askokcancel(
            "自动标定轴向",
            "接下来分六步，请按提示做：\n\n"
            "① 将手柄平放桌面正面朝上，保持静止（2秒）\n\n"
            "② 将手柄平放桌面正面朝上，然后快速往逆时针方向旋转，随后缓慢回正，重复此动作（6秒）\n\n"
            "③ 将手柄平放桌面正面朝上，然后快速往顺时针方向旋转，随后缓慢回正，重复此动作（6秒）\n\n"
            "④ 将手柄正面朝上保持水平，然后快速抬头【前端向上】，随后缓慢回正，重复此动作（5秒）\n\n"
            "⑤ 将手柄正面朝上保持水平，然后快速低头【前端向下】，随后缓慢回正，重复此动作（5秒）\n\n"
            "⑥ 将手柄正面朝上保持水平，然后缓慢围绕前后方向【y轴】往左握把与右握把方向来回倾斜转动，重复此动作（8秒)\n\n"
            "请跟着下面的日志输出栏的蓝色文字操作。",
            parent=self.root)
        if not ok:
            return
        self._calib_token = getattr(self, "_calib_token", 0) + 1
        self._calib_run_token = self._calib_token
        self.bridge.start_gyro_calib(dev)
        self._calib_dev = dev
        try:
            self.axis_btn.configure(text="■  停止标定", bg="#ea580c", fg="#ffffff",
                                    activebackground="#c2410c",
                                    command=self.stop_axis_calib)
        except Exception:
            pass
        self._axis_phases = [
            ("flat", "将手柄平放桌面正面朝上，保持静止。", 3, 2),
            ("left", "平放桌面，快速往逆时针方向旋转，随后缓慢回正，重复此动作。", 5, 6),
            ("right", "平放桌面，快速往顺时针方向旋转，随后缓慢回正，重复此动作。", 5, 6),
            ("up", "将手柄正面朝上保持水平，然后快速抬头【前端向上】，随后缓慢回正，重复此动作。", 5, 5),
            ("down", "将手柄正面朝上保持水平，然后快速低头【前端向下】，随后缓慢回正，重复此动作。", 5, 5),
            ("lean", "将手柄正面朝上保持水平，然后缓慢围绕前后方向【y轴】往左握把与右握把方向来回倾斜转动，重复此动作。", 5, 8),
        ]
        self._axis_step(0)

    def _axis_step(self, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if idx >= len(self._axis_phases):
            self._append_orange("[标定] 正在计算轴向…")
            self.bridge.finish_axis_calib(self._calib_dev, self._on_axis_done)
            return
        _k, prompt, prep, secs = self._axis_phases[idx]
        if not prompt.endswith("。"):
            prompt += "。"
        self._append_orange("[标定] " + prompt, end="")
        self._cd_start("calib", "秒后开始", replace=True)
        self._axis_wait(prep, idx)

    def _axis_wait(self, n, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._axis_wait(n - 1, idx))
        else:
            self._cd_end()
            self._append_orange("[标定] 开始：", end="")
            self._cd_start()
            secs = self._axis_phases[idx][3]
            self.bridge.calib_capture(self._calib_dev, float(secs))
            self._axis_count(secs, idx)

    def _axis_count(self, n, idx):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._axis_count(n - 1, idx))
        else:
            self._cd_end()
            self._axis_step(idx + 1)

    def _on_axis_done(self, ok):
        def finish():
            self._restore_axis_btn()
            if ok:
                self._mark_preset_dirty()
                self._append_orange("[标定] 轴向已应用。若方向不对，点「重置轴向映射」。")
                self._flash("轴向标定完成")
            else:
                self._append_orange("[标定] 失败：动作幅度不足或数据质量不够，未修改")
                self._flash("轴向标定失败", "#f59e0b")
        try:
            self.after(0, finish)
        except Exception:
            finish()

    def invert_yaw(self):
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return
        if self.bridge.invert_axis_yaw(dev):
            self._mark_preset_dirty()
            self._append_orange("[标定] 已反转左右方向")
            self._flash("已反转左右")
        else:
            self._flash("没有可反转的轴向", "#f59e0b")

    def start_lean_calib(self):
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return
        ok = messagebox.askokcancel(
            "侧倾补偿",
            "接下来 8 秒，请反复向左 / 右侧倾：\n\n"
            "不要转身，也不要抬头 / 低头，慢而稳。\n\n"
            "请跟着下面的日志输出栏的蓝色文字操作。",
            parent=self.root)
        if not ok:
            return
        self._calib_token = getattr(self, "_calib_token", 0) + 1
        self._calib_run_token = self._calib_token
        self.bridge.start_gyro_calib(dev)
        self._calib_dev = dev
        self._append_orange("[补偿] 请只做左右侧倾（不要转身 / 抬头）")
        self._cd_start()
        self._lean_wait(5)

    def _lean_wait(self, n):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._lean_wait(n - 1))
        else:
            self._cd_end()
            self._append_orange("[补偿] 开始：", end="")
            self._cd_start()
            self.bridge.calib_capture(self._calib_dev, 8.0)
            self._lean_count(8)

    def _lean_count(self, n):
        if getattr(self, "_calib_token", 0) != getattr(self, "_calib_run_token", None):
            return
        if n > 0:
            self._cd_tick(n)
            self.root.after(1000, lambda: self._lean_count(n - 1))
        else:
            self._cd_end()
            self.bridge.finish_lean_calib(self._calib_dev, self._on_lean_done)

    def _on_lean_done(self, k):
        def finish():
            if k is None:
                self._append_orange("[补偿] 失败：没有测到明显的侧倾，未修改")
                self._flash("侧倾补偿失败", "#f59e0b")
            else:
                self._mark_preset_dirty()
                self._refresh_axis_label()
                self._append_orange("[补偿] 已应用，侧倾补偿系数 %.2f" % k)
                self._flash("侧倾补偿完成")
        try:
            self.after(0, finish)
        except Exception:
            finish()

    def _refresh_axis_label(self):
        pass

    def _confirm_warning(self, title, message):
        """红色文字的确认框，返回 True/False。"""
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.configure(bg="white")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        tk.Label(dlg, text=message, fg="#ff6b6b", bg="white",
                 font=("Segoe UI", 11, "bold"), justify="left",
                 wraplength=430).pack(padx=22, pady=(20, 14))
        row = tk.Frame(dlg, bg="white")
        row.pack(pady=(0, 16))
        result = {"ok": False}

        def yes():
            result["ok"] = True
            dlg.destroy()

        tk.Button(row, text="是", width=10, font=("Segoe UI", 9),
                  command=yes).pack(side="left", padx=(0, 10))
        tk.Button(row, text="否", width=10, font=("Segoe UI", 9),
                  command=dlg.destroy).pack(side="left")
        dlg.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dlg.grab_set()
        self.root.wait_window(dlg)
        return result["ok"]

    def reset_all_calibration_all(self):
        ok = self._confirm_warning(
            "重置所有槽位校准数据",
            "点击此按钮会重置所有设备已经调节好的体感校准数据，\n\n"
            "可能会造成体感出现错乱、不跟手、自动偏移等问题，确定要重置吗？")
        if not ok:
            return
        n = self.bridge.reset_all_calibrations()
        if not n:
            self._warn_no_pad()
            return
        self._mark_preset_dirty()
        self.refresh_setting_ui()
        self._append_orange("[校准] 已重置 %d 台设备的轴向、补偿和量程" % n)

    def reset_all_calibration(self):
        dev = self._ensure_active_pad()
        if not dev:
            return
        if not messagebox.askyesno(
                "重置当前槽位校准数据",
                "将清除当前槽位的轴向映射、补偿和量程，并恢复内置预设，确定继续？",
                parent=self.root):
            return
        self.bridge.reset_device_calibration(dev)
        self._mark_preset_dirty()
        self.refresh_setting_ui()
        self._append_orange("[校准] 已重置本设备的轴向、补偿和量程")

    def reset_axis(self):
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return
        if not messagebox.askyesno(
                "重置轴向映射",
                "将清除自动标定的轴向映射，恢复内置轴映射，确定继续？",
                parent=self.root):
            return
        self.bridge.clear_axis(dev)
        self._mark_preset_dirty()
        self._append_orange("[标定] 已重置轴向映射，恢复内置配置")

    def reset_setting(self, key):
        default = Bridge.SLOT_DEFAULTS.get(key)
        if default is None:
            default = Bridge.DEVICE_DEFAULTS.get(key)
        if default is None:
            self._append_orange("[设置] 未知项，无法重置: %s" % key)
            return
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return
        val = self.bridge.set_device_setting(dev, key, default)
        self._mark_preset_dirty()
        self.refresh_setting_ui()

    def reset_all(self):
        dev = self._active_key()
        if not dev:
            self._warn_no_pad()
            return
        if not messagebox.askyesno(
                "重置当前槽位参数",
                "将把当前槽位的灵敏度、姿势零点和平滑恢复默认，确定继续？",
                parent=self.root):
            return
        self.bridge.reset_device_settings(dev)
        self._mark_preset_dirty()
        self.refresh_setting_ui()
        self._mark_preset_dirty()
        self._append(f"[系统] 已重置槽位{self.active_slot + 1} 的全部调节项")

    def _update_buttons(self, running):
        if running:
            self.btn_start.configure(state="disabled", bg="#2f3a52",
                                     disabledforeground="#6f7c95")
            self.btn_stop.configure(state="normal", bg="#b91c1c", fg="#ffffff",
                                    disabledforeground="#8a6a6a")
        else:
            self.btn_start.configure(state="normal", bg="#2563eb", fg="#ffffff")
            self.btn_stop.configure(state="disabled", bg="#5a3333",
                                    disabledforeground="#9a8080")

    def reset_every_slot(self):
        if not messagebox.askokcancel(
                "重置所有槽位",
                "将把所有已连接手柄的参数恢复默认，确定继续？",
                parent=self.root):
            return
        keys = self.bridge.reset_all_devices()
        self._mark_preset_dirty()
        self.refresh_setting_ui()
        if keys:
            self._append("[系统] 已重置 %d 台设备的灵敏度/零点/平滑" % keys)
        else:
            self._warn_no_pad()

    def _queue_log(self, line):
        q = self.logq
        try:
            if q.qsize() >= 2000:
                q.get_nowait()  # 队列满时丢弃最旧的一条，避免无限堆积
        except queue.Empty:
            pass
        try:
            q.put_nowait(line)
        except queue.Full:
            pass

    def _append(self, line):
        self._close_countdown()
        line = mask_sensitive(line)
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        try:
            lines = int(self.log.index("end-1c").split(".")[0])
            if lines > 500:
                self.log.delete("1.0", "%d.0" % (lines - 500))
        except Exception:
            pass
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self):
        if self._closing:
            return
        try:
            self._poll_inner()
        except tk.TclError:
            # 窗口已销毁（退出过程中 after 回调仍可能触发）
            return
        self.root.after(400, self._poll)

    def _poll_inner(self):
        while True:
            try:
                self._append(self.logq.get_nowait())
            except queue.Empty:
                break
        st = self.bridge.status()
        while True:
            try:
                self.actions.get_nowait()()
            except queue.Empty:
                break
            except Exception as exc:
                self._append(f"[系统] 托盘动作失败: {exc}")
        if st["running"]:
            self.state_lbl.configure(text=f"● 运行中 · 端口 {st['port']}", fg=GREEN)
        else:
            self.state_lbl.configure(text="● 已停止", fg=RED)
        self._update_buttons(bool(st["running"]))
        by_slot = {p["slot"]: p for p in (st.get("pads") or [])}
        self._pads_by_slot = by_slot
        try:
            present = {p.get("key") for p in by_slot.values() if p.get("key")}
            if hasattr(self, "_seen_pad_keys"):
                self._seen_pad_keys &= present
        except Exception:
            pass
        self._detect_builtin_pad(by_slot)
        for slot in range(4):
            b = self.slot_buttons[slot]
            mark = "①②③④"[slot]
            b.configure(text=(mark + "•") if slot in by_slot else mark)
        pad = by_slot.get(self.active_slot)
        if pad:
            name = pad.get("alias") or pad["product"] or pad["ids"]
            self.slot_device.configure(
                text=name if len(name) <= 34 else name[:33] + "…",
                fg=DEVICE_FG)
        else:
            self.slot_device.configure(text="（空槽位）", fg=MUTED)
        self.refresh_setting_ui()

    def _detect_builtin_pad(self, by_slot):
        if not hasattr(self, "_seen_pad_keys"):
            self._seen_pad_keys = set()
        active = ""
        try:
            active = self.bridge.active_preset_name() or ""
            if active and active not in self.bridge.list_presets():
                active = ""
        except Exception:
            active = ""
        for _slot, pad in by_slot.items():
            key = pad.get("key") or ""
            if not key or key in self._seen_pad_keys:
                continue
            self._seen_pad_keys.add(key)
            product = (pad.get("product") or "").upper()
            alias = pad.get("alias") or ""
            if "BTP-KP20D" in product or "鲲鹏20" in alias:
                if not active:
                    self._append_colored(
                        "[系统] 识别到北通鲲鹏20绝尘白，将加载预设参数", "#7ee2b8")

    def _append_colored(self, line, color):
        self._close_countdown()
        line = mask_sensitive(line)
        tag = "col_" + color.strip("#")
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n", (tag,))
        self.log.tag_configure(tag, foreground=color)
        try:
            lines = int(self.log.index("end-1c").split(".")[0])
            if lines > 500:
                self.log.delete("1.0", "%d.0" % (lines - 500))
        except Exception:
            pass
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------------- 托盘 ----------------
    def _start_tray(self):
        try:
            import pystray
        except Exception:
            return
        image = Image.open(resource_path(os.path.join("assets", "tray.png")))
        def act(fn):
            return lambda *_: self.actions.put(fn)
        menu = pystray.Menu(
            pystray.MenuItem("显示窗口", act(self.show), default=True),
            pystray.MenuItem("启动", act(self.start)),
            pystray.MenuItem("停止", act(self.stop)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "开机自启",
                act(lambda: self.apply_autostart(not self._auto_state)),
                checked=lambda item: self._auto_state),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", act(self.quit)),
        )
        self.tray = pystray.Icon(APP_NAME, image, f"{APP_NAME} · Switch 手柄体感桥",
                                 menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def quit(self):
        if not self._confirm_save_preset():
            return
        self._save_geometry()
        self._closing = True
        logging.info("退出程序")
        try:
            self.bridge.stop()
        finally:
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:
                    pass
            self.root.destroy()

    def run(self):
        self.root.mainloop()


def ensure_files():
    """把内置默认配置/profile 补到用户数据目录（只补缺失），并迁移旧位置的数据。"""
    base = data_dir()
    meipass = getattr(sys, "_MEIPASS", app_dir())
    for name in ("betop_config.json",):
        dst = os.path.join(base, name)
        if os.path.exists(dst):
            continue
        for src in (os.path.join(meipass, name), os.path.join(app_dir(), name)):
            if os.path.exists(src):
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass
                break
    for dname in ("profiles", "games"):
        dst = os.path.join(base, dname)
        if os.path.isdir(dst):
            continue
        for src in (os.path.join(meipass, dname), os.path.join(app_dir(), dname)):
            if os.path.isdir(src):
                try:
                    shutil.copytree(src, dst)
                except Exception:
                    pass
                break
        try:
            os.makedirs(dst, exist_ok=True)
        except OSError:
            pass
    # 旧版把用户数据放在 exe 旁边：一次性迁移过来
    old = app_dir()
    if os.path.abspath(old) == os.path.abspath(base):
        return
    for name in ("slot_gains.json", "betop_config.json"):
        src, dst = os.path.join(old, name), os.path.join(base, name)
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass
    src_g = os.path.join(old, "games")
    dst_g = os.path.join(base, "games")
    if os.path.isdir(src_g) and os.path.isdir(dst_g):
        for name in os.listdir(src_g):
            dst = os.path.join(dst_g, name)
            if name.endswith(".json") and not os.path.exists(dst):
                try:
                    shutil.copy2(os.path.join(src_g, name), dst)
                except Exception:
                    pass

def main():
    try:
        if sys.stdout and sys.stdout.encoding and \
                sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ensure_files()
    if not acquire_single_instance():
        if "--autostart" not in sys.argv:
            try:
                messagebox.showinfo(APP_NAME, "SwitchBridge 已经在运行（见托盘图标）。")
            except Exception:
                pass
        return
    setup_logging()
    logging.info("SwitchBridge %s 启动 (frozen=%s, python=%s)",
                 APP_VER, getattr(sys, "frozen", False), sys.version.split()[0])
    App(autostart=("--autostart" in sys.argv)).run()


if __name__ == "__main__":
    main()
