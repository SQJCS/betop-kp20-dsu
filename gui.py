# Copyright (C) 2026 SQJCS
# SPDX-License-Identifier: GPL-3.0-only
"""SwitchBridge —— Switch 手柄体感桥（GUI + 托盘）。

把 Switch 模式手柄的原生 IMU 通过 DSU(Cemuhook) 协议提供给游戏/模拟器。
界面只负责开关和状态展示，真正的协议逻辑在 betop_dsu.py。
"""
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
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


def resource_path(rel):
    base = getattr(sys, "_MEIPASS", app_dir())
    return os.path.join(base, rel)


class App:
    def __init__(self, autostart=False):
        self.autostart = autostart
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} — Switch 手柄体感桥")
        self.root.geometry("620x640")
        self.root.minsize(560, 600)
        self.root.configure(bg=BG)
        try:
            self.root.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass

        self.logq = queue.Queue()
        self.actions = queue.Queue()   # 托盘 → 主线程的动作队列（tkinter 不能跨线程调用）
        self.cfg_path = os.path.join(app_dir(), "betop_config.json")
        self.bridge = Bridge(load_cfg(self.cfg_path), cfg_path=self.cfg_path,
                             port=DSU_PORT)
        self.bridge.log_sink = self.logq.put
        self.tray = None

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
        card.pack(fill="both", expand=False, padx=20, pady=8)
        self.state_lbl = tk.Label(card, text="● 已停止", font=("Segoe UI", 11, "bold"),
                                  fg=RED, bg=CARD, anchor="w")
        self.state_lbl.grid(row=0, column=0, columnspan=4, sticky="w",
                            padx=14, pady=(12, 6))

        self.vals = {}
        rows = [("device", "设备"), ("product", "产品"), ("profile", "配置"),
                ("clients", "DSU 客户端"), ("frames", "已读帧数"), ("age", "数据年龄")]
        for i, (key, label) in enumerate(rows):
            r, c = 1 + i // 2, (i % 2) * 2
            tk.Label(card, text=label, font=("Segoe UI", 9), fg=MUTED,
                     bg=CARD, anchor="w").grid(row=r, column=c, sticky="w",
                                               padx=(14, 6), pady=3)
            v = tk.Label(card, text="—", font=("Segoe UI", 9, "bold"), fg=FG,
                         bg=CARD, anchor="w")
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
    def start(self):
        if self.bridge.status()["running"]:
            return
        self.bridge.cfg = load_cfg(self.cfg_path)
        self.bridge.start()
        self._append("[系统] 正在启动…")

    def stop(self):
        self.bridge.stop()
        self._append("[系统] 已停止")

    def open_dir(self):
        try:
            os.startfile(app_dir())
        except Exception as exc:
            self._append(f"[系统] 打开目录失败: {exc}")

    def hide_to_tray(self):
        self.root.withdraw()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _append(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self):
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
        self.vals["device"].configure(text=st["device"] or "—")
        self.vals["product"].configure(text=st["product"] or "—")
        self.vals["profile"].configure(text=st["profile"] or "—")
        self.vals["clients"].configure(text=str(st["clients"]))
        self.vals["frames"].configure(text=str(st["frames"]))
        age = st["age"]
        self.vals["age"].configure(
            text="—" if age is None else f"{age*1000:.0f} ms")
        self.root.after(400, self._poll)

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
            pystray.MenuItem("退出", act(self.quit)),
        )
        self.tray = pystray.Icon(APP_NAME, image, f"{APP_NAME} · Switch 手柄体感桥",
                                 menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def quit(self):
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
    """打包成 exe 后，把内置的默认配置/profile 复制到 exe 旁边（只补缺失的）。"""
    if not getattr(sys, "frozen", False):
        return
    base = app_dir()
    meipass = getattr(sys, "_MEIPASS", app_dir())
    for name in ("betop_config.json",):
        dst = os.path.join(base, name)
        src = os.path.join(meipass, name)
        if not os.path.exists(dst) and os.path.exists(src):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass
    dst_dir = os.path.join(base, "profiles")
    src_dir = os.path.join(meipass, "profiles")
    if not os.path.isdir(dst_dir) and os.path.isdir(src_dir):
        try:
            shutil.copytree(src_dir, dst_dir)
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
    App(autostart=("--autostart" in sys.argv)).run()


if __name__ == "__main__":
    main()
