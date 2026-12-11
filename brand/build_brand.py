"""Builds the channel logo (800 px) and banner (2560x1440) in ONE solid colour (no gradients/tints).
Usage: python brand/build_brand.py   -> brand/logo_800.png, brand/logo_800_green.png, brand/banner_2560x1440.png
Name/handle come from config/settings.json -> channel. Font: Aref Ruqaa Bold (OFL), assets/arefruqaa.ttf."""
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
CH = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8"))["channel"]
GREEN, WHITE = (20, 184, 96), (255, 255, 255)
LOGO_FONT = ROOT / "assets" / "arefruqaa.ttf"
RTL = dict(direction="rtl", language="ar")


def star(d, cx, cy, r, color, w):
    """Octagram outline: an upright square and the same square rotated 45 degrees (r = half diagonal)."""
    h = r * 0.72
    for rot in (0, math.pi / 4):
        pts = []
        for k in range(4):
            a = rot + math.pi / 4 + k * math.pi / 2
            pts.append((cx + h * math.sqrt(2) * math.cos(a), cy + h * math.sqrt(2) * math.sin(a)))
        d.line(pts + [pts[0]], fill=color, width=w, joint="curve")


def text_block(d, lines, font, cx, cy, color, gap):
    """Centered multi-line Arabic block; returns nothing, draws with exact bbox centring."""
    boxes = [font.getbbox(t, **RTL) for t in lines]
    hs = [b[3] - b[1] for b in boxes]
    total = sum(hs) + gap * (len(lines) - 1)
    y = cy - total / 2
    for t, b, h in zip(lines, boxes, hs):
        w = b[2] - b[0]
        d.text((cx - w / 2 - b[0], y - b[1]), t, font=font, fill=color, **RTL)
        y += h + gap


def logo(fg, bg, out, S=4, N=800):
    img = Image.new("RGB", (N * S, N * S), bg)
    d = ImageDraw.Draw(img)
    c = N * S // 2
    for r, w in ((321, 5), (304, 2)):
        d.ellipse((c - r * S, c - r * S, c + r * S, c + r * S), outline=fg, width=w * S)
    for i in range(16):
        a = 2 * math.pi * i / 16
        star(d, c + 312.5 * S * math.cos(a), c + 312.5 * S * math.sin(a), 13 * S, fg, 2 * S)
    f = ImageFont.truetype(str(LOGO_FONT), 205 * S)
    words = CH["name_ar"].split()
    text_block(d, words, f, c, c, fg, 38 * S)
    img.resize((N, N), Image.LANCZOS).save(out)


def banner(out, W=2560, H=1440):
    img = Image.new("RGB", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    d.rectangle((70, 70, W - 70, H - 70), outline=GREEN, width=4)
    d.rectangle((88, 88, W - 88, H - 88), outline=GREEN, width=2)
    for x in range(190, W - 100, 120):
        for y in (79, H - 79):
            star(d, x, y, 14, GREEN, 3)
    for y in range(190, H - 100, 120):
        for x in (79, W - 79):
            star(d, x, y, 14, GREEN, 3)
    cx = W // 2
    for sx in (cx - 900, cx + 900):  # side ornaments, same solid colour, thin
        star(d, sx, 720, 78, GREEN, 3)
    f1 = ImageFont.truetype(str(LOGO_FONT), 175)
    t1 = CH["name_ar"]
    b1 = f1.getbbox(t1, **RTL)
    f2 = ImageFont.truetype(str(ROOT / "assets" / "garamond.ttf"), 52)
    t2 = CH["name_en"].upper()
    b2 = f2.getbbox(t2)
    f3 = ImageFont.truetype(str(ROOT / "assets" / "font.ttf"), 40)
    t3 = "القرآن الكريم كاملاً بأصوات جميع القرّاء"
    b3 = f3.getbbox(t3, **RTL)
    f4 = ImageFont.truetype(str(ROOT / "assets" / "garamond.ttf"), 40)
    b4 = f4.getbbox(CH["handle"])
    hs = [b1[3] - b1[1], b2[3] - b2[1], b3[3] - b3[1], b4[3] - b4[1]]
    gaps = [14, 26, 24]
    y = 720 - (sum(hs) + sum(gaps)) / 2
    d.text((cx - (b1[2] - b1[0]) / 2 - b1[0], y - b1[1]), t1, font=f1, fill=GREEN, **RTL)
    y += hs[0] + gaps[0]
    d.text((cx - (b2[2] - b2[0]) / 2 - b2[0], y - b2[1]), t2, font=f2, fill=(34, 34, 34))
    y += hs[1] + gaps[1]
    d.text((cx - (b3[2] - b3[0]) / 2 - b3[0], y - b3[1]), t3, font=f3, fill=(85, 85, 85), **RTL)
    y += hs[2] + gaps[2]
    d.text((cx - (b4[2] - b4[0]) / 2 - b4[0], y - b4[1]), CH["handle"], font=f4, fill=GREEN)
    print("stack", round(720 - (sum(hs) + sum(gaps)) / 2), "->", round(720 + (sum(hs) + sum(gaps)) / 2))
    img.save(out)


if __name__ == "__main__":
    B = ROOT / "brand"
    logo(GREEN, WHITE, B / "logo_800.png")
    logo(WHITE, GREEN, B / "logo_800_green.png")
    banner(B / "banner_2560x1440.png")
    print("ok")
