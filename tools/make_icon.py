"""生成 SwitchBridge 图标：assets/icon.png + assets/icon.ico + assets/tray.png

设计：深色圆角底、浅色手柄剪影（双摇杆）、青色陀螺仪弧线。
用法: python tools/make_icon.py
"""
import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")

BG = (16, 20, 31, 255)          # 深海军蓝
BORDER = (42, 53, 80, 255)
BODY = (223, 231, 245, 255)     # 手柄主体
DARK = (27, 35, 51, 255)        # 摇杆/细节
ACCENT = (56, 208, 255, 255)    # 青色弧线
ACCENT2 = (255, 207, 77, 255)   # 黄色点缀


def rounded(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def make(size=1024):
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 背景圆角方块
    pad = int(s * 0.03)
    rounded(d, (pad, pad, s - pad, s - pad), int(s * 0.22), BG)
    d.rounded_rectangle((pad, pad, s - pad, s - pad), radius=int(s * 0.22),
                        outline=BORDER, width=max(2, int(s * 0.008)))

    # 陀螺仪弧线（上下两段，带缺口）
    r = int(s * 0.40)
    cx = cy = s // 2
    w = max(3, int(s * 0.045))
    box = (cx - r, cy - r, cx + r, cy + r)
    d.arc(box, start=196, end=318, fill=ACCENT, width=w)
    d.arc(box, start=16, end=138, fill=ACCENT, width=w)
    # 弧线端点小圆，强调“旋转”
    import math
    for ang in (196, 318, 16, 138):
        a = math.radians(ang)
        px = cx + r * math.cos(a)
        py = cy + r * math.sin(a)
        rr = w * 0.55
        d.ellipse((px - rr, py - rr, px + rr, py + rr), fill=ACCENT)

    # 手柄主体
    bw, bh = int(s * 0.62), int(s * 0.36)
    bx0 = (s - bw) // 2
    by0 = int(s * 0.36)
    rounded(d, (bx0, by0, bx0 + bw, by0 + bh), int(bh * 0.42), BODY)

    # 左右摇杆
    rad = int(bh * 0.24)
    for lx in (bx0 + int(bw * 0.26), bx0 + int(bw * 0.74)):
        ly = by0 + int(bh * 0.62)
        d.ellipse((lx - rad, ly - rad, lx + rad, ly + rad), fill=DARK)
        d.ellipse((lx - int(rad * 0.45), ly - int(rad * 0.45),
                   lx + int(rad * 0.45), ly + int(rad * 0.45)), fill=BODY)

    # 十字键（左侧小十字）
    cs = int(bh * 0.10)
    dx, dy = bx0 + int(bw * 0.26), by0 + int(bh * 0.26)
    d.rounded_rectangle((dx - cs * 2.2, dy - cs * 0.8, dx + cs * 2.2, dy + cs * 0.8),
                        radius=int(cs * 0.5), fill=DARK)
    d.rounded_rectangle((dx - cs * 0.8, dy - cs * 2.2, dx + cs * 0.8, dy + cs * 2.2),
                        radius=int(cs * 0.5), fill=DARK)

    # 右侧四按键
    ax, ay = bx0 + int(bw * 0.74), by0 + int(bh * 0.26)
    ab = int(bh * 0.075)
    for ox, oy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        px = ax + ox * ab * 1.9
        py = ay + oy * ab * 1.9
        d.ellipse((px - ab, py - ab, px + ab, py + ab), fill=DARK)
    # 黄色点缀：顶部指示灯
    d.ellipse((s // 2 - s * 0.018, by0 + bh * 0.10,
               s // 2 + s * 0.018, by0 + bh * 0.10 + s * 0.036), fill=ACCENT2)

    return img


def main():
    os.makedirs(ASSETS, exist_ok=True)
    big = make(1024)
    big.save(os.path.join(ASSETS, "icon.png"))
    big.resize((256, 256), Image.LANCZOS).save(os.path.join(ASSETS, "icon_256.png"))
    big.resize((64, 64), Image.LANCZOS).save(os.path.join(ASSETS, "tray.png"))
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    big.resize((256, 256), Image.LANCZOS).save(
        os.path.join(ASSETS, "icon.ico"), format="ICO", sizes=sizes)
    print("已生成 assets/icon.png, icon.ico, tray.png")


if __name__ == "__main__":
    main()
