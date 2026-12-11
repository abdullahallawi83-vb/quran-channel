"""Channel logo + banner = the app logo (Quran stand + sound wave), ONE solid colour, no gradients.
Spec: project doc claude/app-logo.md. Usage: python brand/build_brand.py
 -> brand/logo.svg, brand/logo_800.png (avatar: full-bleed colour square, YouTube crops it to a circle),
    brand/logo_800_white.png (white symbol on transparent), brand/banner_2560x1440.png
Name/handle come from config/settings.json -> channel. Needs rsvg-convert."""
import json
import math
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
B = ROOT / "brand"
CH = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8"))["channel"]
GREEN_HEX, GREEN = "#2E9E6E", (46, 158, 110)   # app colourway "green" (violet alt: #2B1B5E)
RTL = dict(direction="rtl", language="ar")
FONT_TITLE = ROOT / "assets" / "arefruqaa.ttf"

SYMBOL = ('<rect x="292.0" y="375.0" width="56" height="100" rx="28.0"/><rect x="388.0" y="330.0" width="56" height="190" rx="28.0"/>'
          '<rect x="484.0" y="275.0" width="56" height="300" rx="28.0"/><rect x="580.0" y="330.0" width="56" height="190" rx="28.0"/>'
          '<rect x="676.0" y="375.0" width="56" height="100" rx="28.0"/>'
          '<path d="M274.1,597.0 L690.1,792.0 L549.7,792.0 L274.1,675.0Z"/><path d="M749.9,597.0 L333.9,792.0 L474.3,792.0 L749.9,675.0Z"/>')


def svg(fill, bg=None, scale=1.39, size=1024):
    rect = f'<rect width="{size}" height="{size}" fill="{bg}"/>' if bg else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}">{rect}'
            f'<g fill="{fill}" transform="translate(512 512) scale({scale}) translate(-512 -533.5)">{SYMBOL}</g></svg>')


def raster(svg_text, out, px):
    tmp = B / "_tmp.svg"
    tmp.write_text(svg_text, encoding="utf-8")
    subprocess.run(["rsvg-convert", "-w", str(px), "-h", str(px), str(tmp), "-o", str(out)], check=True)
    tmp.unlink()


def banner(out, W=2560, H=1440):
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((70, 70, W - 70, H - 70), outline=GREEN, width=4)
    d.rectangle((88, 88, W - 88, H - 88), outline=GREEN, width=2)
    for x in range(190, W - 100, 120):
        for y in (79, H - 79):
            star(d, x, y, 14, GREEN, 3)
    for y in range(190, H - 100, 120):
        for x in (79, W - 79):
            star(d, x, y, 14, GREEN, 3)
    # text block (centre-aligned inside the lockup)
    f1 = ImageFont.truetype(str(FONT_TITLE), 175)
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
    th = sum(hs) + sum(gaps)
    tw = max(b1[2] - b1[0], b2[2] - b2[0], b3[2] - b3[0], b4[2] - b4[0])
    sym = 500                      # symbol box (px); the symbol fills ~70% of it
    gap = 40
    total_w = tw + gap + sym
    x0 = (W - total_w) / 2          # lockup left edge; RTL: symbol on the right, text on the left
    tcx = x0 + tw / 2
    cy = 720                        # vertical centre of the 1546x423 safe zone
    y = cy - th / 2
    for t, f, b, h, col, kw in ((t1, f1, b1, hs[0], GREEN, RTL), (t2, f2, b2, hs[1], (34, 34, 34), {}),
                                (t3, f3, b3, hs[2], (85, 85, 85), RTL), (CH["handle"], f4, b4, hs[3], GREEN, {})):
        d.text((tcx - (b[2] - b[0]) / 2 - b[0], y - b[1]), t, font=f, fill=col, **kw)
        y += h + (gaps.pop(0) if gaps else 0)
    mark = B / "_mark.png"
    raster(svg(GREEN_HEX, None, 1.39), mark, sym)
    m = Image.open(mark).convert("RGBA")
    img.paste(m, (int(x0 + tw + gap), int(cy - sym / 2)), m)
    mark.unlink()
    img.save(out)
    print("text block", round(cy - th / 2), "->", round(cy + th / 2))


def star(d, cx, cy, r, color, w):
    """Octagram outline: an upright square and the same square rotated 45 degrees (r = half diagonal)."""
    h = r * 0.72
    for rot in (0, math.pi / 4):
        pts = [(cx + h * math.sqrt(2) * math.cos(rot + math.pi / 4 + k * math.pi / 2),
                cy + h * math.sqrt(2) * math.sin(rot + math.pi / 4 + k * math.pi / 2)) for k in range(4)]
        d.line(pts + [pts[0]], fill=color, width=w, joint="curve")


if __name__ == "__main__":
    (B / "logo.svg").write_text(svg("#FFFFFF", GREEN_HEX), encoding="utf-8")
    raster(svg("#FFFFFF", GREEN_HEX), B / "logo_800.png", 800)
    raster(svg("#FFFFFF", None), B / "logo_800_white.png", 800)
    banner(B / "banner_2560x1440.png")
    print("ok")
