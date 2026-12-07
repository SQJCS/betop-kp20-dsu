# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""SwitchBridge —— Switch 手柄体感桥（GUI + 托盘）。

把手柄的硬件 IMU 通过 DSU(Cemuhook) 协议提供给游戏/模拟器。
界面只负责开关和状态展示，真正的协议逻辑在 betop_dsu.py。
"""
import logging
import logging.handlers
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import winreg
from tkinter import scrolledtext

from PIL import Image, ImageTk

from betop_dsu import Bridge, DSU_PORT, load_cfg

APP_NAME = "SwitchBridge"
APP_VER = "0.8.0"
BG = "#10141f"
CARD = "#181d2b"
FG = "#e6ecf7"
MUTED = "#8d9ab3"
ACCENT = "#38d0ff"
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


def setup_logging():
    handler = logging.handlers.RotatingFileHandler(
        log_path(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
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
        self.create_line(x0, y, x1, y, fill="#1b2438", width=7, capstyle="round")
        self.create_line(x0, y, max(x0, kx), y, fill=ACCENT, width=7, capstyle="round")
        self.create_oval(kx - 6, y - 6, kx + 6, y + 6, fill="#e8f0ff",
                         outline=ACCENT, width=2)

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
        self.root.geometry("900x860")
        self.root.minsize(840, 800)
        self.root.configure(bg=BG)
        try:
            self.root.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass

        self.logq = queue.Queue()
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

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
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

        card = tk.Frame(self.root, bg=CARD)
        card.pack(fill="x", padx=20, pady=8)
        self.state_lbl = tk.Label(card, text="● 已停止", font=("Segoe UI", 11, "bold"),
                                  fg=RED, bg=CARD, anchor="w")
        self.state_lbl.grid(row=0, column=0, columnspan=4, sticky="w",
                            padx=14, pady=(12, 4))

        headers = ["槽位", "手柄", "上下 X", "左右 Y", "上↑", "下↓"]
        for c, h in enumerate(headers):
            tk.Label(card, text=h, font=("Segoe UI", 8), fg=MUTED, bg=CARD,
                     anchor="w").grid(row=1, column=c, sticky="w",
                                      padx=(14 if c == 0 else 8, 6), pady=(0, 2))
        self.slot_labels = {}
        self.gain_ui = {}
        for slot in range(4):
            r = 2 + slot
            tk.Label(card, text="①②③④"[slot], font=("Segoe UI", 10, "bold"),
                     fg=ACCENT, bg=CARD).grid(row=r, column=0, sticky="w",
                                              padx=(14, 6), pady=2)
            lbl = tk.Label(card, text="—", font=("Segoe UI", 9), fg=FG, bg=CARD,
                           anchor="w", width=21)
            lbl.grid(row=r, column=1, sticky="w", padx=(0, 6), pady=2)
            self.slot_labels[slot] = lbl
            for c, axis in ((2, "pitch_gain"), (3, "yaw_gain")):
                self.gain_ui[(slot, axis)] = self._gain_cell(
                    card, r, c, lambda v, s=slot, a=axis: self._apply_gain(s, a, v))

        tk.Label(card, text="游戏预设", font=("Segoe UI", 8), fg=MUTED, bg=CARD,
                 anchor="w").grid(row=6, column=0, sticky="w", padx=(14, 6), pady=(4, 2))
        self.game_label = tk.Label(card, text="—", font=("Segoe UI", 9), fg=ACCENT,
                                   bg=CARD, anchor="w", width=21)
        self.game_label.grid(row=6, column=1, sticky="w", padx=(0, 6), pady=(4, 2))
        self.game_gain_ui = {}
        for c, axis in ((2, "pitch_gain"), (3, "yaw_gain"),
                        (4, "pitch_up_gain"), (5, "pitch_down_gain")):
            self.game_gain_ui[axis] = self._gain_cell(
                card, 6, c, lambda v, a=axis: self._apply_game_gain(a, v),
                slider_width=76 if c >= 4 else 96)
        self._current_games = []

        tk.Label(card, text="姿势零点", font=("Segoe UI", 8), fg=MUTED, bg=CARD,
                 anchor="w").grid(row=7, column=0, sticky="w", padx=(14, 6), pady=(4, 2))
        tk.Label(card, text="把当前握持角度当水平（度，-90~90）",
                 font=("Segoe UI", 8), fg=MUTED, bg=CARD, anchor="w").grid(
                     row=7, column=1, sticky="w", padx=(0, 6), pady=(4, 2))
        self.zero_ui = self._gain_cell(card, 7, 2, self._apply_zero,
                                       slider_width=130, minv=-90, maxv=90,
                                       step=1, entry_width=5, initial=0.0)
        tk.Label(card, text="平滑", font=("Segoe UI", 8), fg=MUTED, bg=CARD,
                 anchor="w").grid(row=7, column=3, sticky="w", padx=(8, 4), pady=(4, 2))
        self.smooth_ui = self._gain_cell(card, 7, 4, self._apply_smooth,
                                         slider_width=90, minv=0.0, maxv=0.95,
                                         step=0.05, initial=0.0)

        self.vals = {}
        info = [("game", "游戏"), ("clients", "DSU 客户端"),
                ("frames", "已读帧数"), ("age", "数据年龄")]
        for i, (key, label) in enumerate(info):
            r, c = 8 + i // 2, (i % 2) * 2
            tk.Label(card, text=label, font=("Segoe UI", 9), fg=MUTED,
                     bg=CARD, anchor="w").grid(row=r, column=c, sticky="w",
                                               padx=(14, 6), pady=3)
            v = tk.Label(card, text="—", font=("Segoe UI", 9, "bold"), fg=FG,
                         bg=CARD, anchor="w", justify="left", wraplength=260)
            v.grid(row=r, column=c + 1, sticky="w", padx=(0, 14), pady=3)
            self.vals[key] = v

        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", padx=20, pady=(4, 8))
        self.btn_start = self._button(btns, "启动", self.start, ACCENT)
        self.btn_start.pack(side="left")
        self.btn_stop = self._button(btns, "停止", self.stop, "#3a4358")
        self.btn_stop.pack(side="left", padx=8)
        self._button(btns, "打开配置目录", self.open_dir, "#3a4358").pack(side="left")
        self._button(btns, "隐藏到托盘", self.hide_to_tray, "#3a4358").pack(side="right")

        opts = tk.Frame(self.root, bg=BG)
        opts.pack(fill="x", padx=20, pady=(0, 4))
        self.auto_var = tk.BooleanVar(value=self._auto_state)
        tk.Checkbutton(
            opts, text="开机自动启动（托盘运行，不显示窗口）",
            variable=self.auto_var, command=self.toggle_autostart,
            bg=BG, fg=MUTED, activebackground=BG, activeforeground=FG,
            selectcolor=CARD, bd=0, highlightthickness=0,
            font=("Segoe UI", 9), cursor="hand2").pack(side="left")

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
        self.logq.put(line)

    def _tk_error(self, *args):
        logging.error("Tk 回调异常", exc_info=args)
        try:
            self._append("[系统] 界面异常，详情见 switchbridge.log")
        except Exception:
            pass

    def start(self):
        if self.bridge.status()["running"]:
            return
        logging.info("启动体感桥")
        self.bridge.cfg = load_cfg(self.cfg_path)
        self.bridge.start()
        self._append("[系统] 正在启动…")

    def stop(self):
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

    def hide_to_tray(self):
        self.root.withdraw()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _gain_cell(self, parent, row, col, on_apply, slider_width=96,
                   minv=None, maxv=None, step=None, entry_width=4, initial=1.0):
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
                var.set(f"{got:.2f}")
                slider.set(got)

        slider.on_commit = commit
        ent.bind("<Return>", lambda ev: commit())
        ent.bind("<FocusOut>", lambda ev: commit())
        return {"slider": slider, "var": var, "ent": ent}

    @staticmethod
    def _set_gain_ui(ui, value):
        ui["slider"].set(value)
        ui["var"].set(f"{value:.2f}")

    def _apply_gain(self, slot, axis, value):
        return self.bridge.set_slot_gain(slot, axis, value)

    def _apply_game_gain(self, axis, value):
        if not self._current_games:
            return None
        return self.bridge.set_game_gain(self._current_games[0], axis, value)

    def _apply_zero(self, value):
        if not self._current_games:
            return None
        return self.bridge.set_game_gain(self._current_games[0], "pitch_zero_deg",
                                         value, lo=-90.0, hi=90.0)

    def _apply_smooth(self, value):
        if not self._current_games:
            return None
        return self.bridge.set_game_gain(self._current_games[0], "smooth",
                                         value, lo=0.0, hi=0.95)

    def _append(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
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
        by_slot = {p["slot"]: p for p in (st.get("pads") or [])}
        for slot in range(4):
            p = by_slot.get(slot)
            name = (p["product"] or p["ids"]) if p else "—"
            self.slot_labels[slot].configure(
                text=name if len(name) <= 24 else name[:23] + "…")
            for axis in ("pitch_gain", "yaw_gain"):
                ui = self.gain_ui[(slot, axis)]
                try:
                    focused = self.root.focus_get() is ui["ent"]
                except Exception:
                    focused = False
                if p and not focused and not ui["slider"].dragging:
                    self._set_gain_ui(ui, float(p.get(axis, 1.0)))
        games = st.get("games") or []
        self._current_games = games
        self.game_label.configure(text=(games[0] if games else "—"))
        gg = st.get("game_gains") or {}
        for axis in ("pitch_gain", "yaw_gain", "pitch_up_gain", "pitch_down_gain"):
            ui = self.game_gain_ui[axis]
            try:
                focused = self.root.focus_get() is ui["ent"]
            except Exception:
                focused = False
            if not focused and not ui["slider"].dragging:
                val = 1.0
                if games:
                    val = gg.get(games[0], {}).get(axis, 1.0)
                self._set_gain_ui(ui, float(val))
        zui = self.zero_ui
        try:
            zfocused = self.root.focus_get() is zui["ent"]
        except Exception:
            zfocused = False
        if not zfocused and not zui["slider"].dragging:
            zval = 0.0
            if games:
                zval = gg.get(games[0], {}).get("pitch_zero_deg", 0.0)
            self._set_gain_ui(zui, float(zval))
        sui = self.smooth_ui
        try:
            sfocused = self.root.focus_get() is sui["ent"]
        except Exception:
            sfocused = False
        if not sfocused and not sui["slider"].dragging:
            sval = 0.0
            if games:
                sval = gg.get(games[0], {}).get("smooth", 0.0)
            self._set_gain_ui(sui, float(sval))
        gtext = " / ".join(games) if games else "—"
        self.vals["game"].configure(
            text=gtext if len(gtext) <= 46 else gtext[:45] + "…")
        self.vals["clients"].configure(text=str(st["clients"]))
        self.vals["frames"].configure(text=str(st["frames"]))
        age = st["age"]
        self.vals["age"].configure(
            text="—" if age is None else f"{age*1000:.0f} ms")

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
    setup_logging()
    logging.info("SwitchBridge %s 启动 (frozen=%s, python=%s)",
                 APP_VER, getattr(sys, "frozen", False), sys.version.split()[0])
    App(autostart=("--autostart" in sys.argv)).run()


if __name__ == "__main__":
    main()
