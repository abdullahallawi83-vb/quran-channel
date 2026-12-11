"""Render the still card (theme + text) and an optional seamless rain loop.

Usage:
  python render.py card  --surah "الفاتحة" --surah-en "Al-Fatihah" --reciter "ياسر الدوسري" --reciter-en "Yasser Al-Dosari" --out card.png
  python render.py loop  --card card.png --out loop.mp4 [--rain 0.6]
  python render.py video --loop loop.mp4 --audio 001.mp3 --out 001.mp4
"""
import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

if not features.check("raqm"):
    raise SystemExit("Pillow lacks libraqm: Arabic text would render broken. Install libraqm0/libfribidi0.")

ROOT = Path(__file__).resolve().parent.parent


def channel_cfg():
    """Channel identity (single source of truth: config/settings.json -> channel)."""
    try:
        c = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8")).get("channel", {})
    except Exception:  # noqa: BLE001  (never break rendering over a missing/invalid settings file)
        c = {}
    return {"name_ar": c.get("name_ar") or "القرآن الصوتي", "name_en": c.get("name_en") or "Audio Quran",
            "handle": c.get("handle") or "@AlQuranAlSawti"}
THEME = ROOT / "assets" / "theme.jpg"
FONT = ROOT / "assets" / "font.ttf"
W, H = 1920, 1080
FPS = 24
LOOP_SECONDS = 10
GOLD = (236, 200, 120)
WHITE = (245, 240, 230)


def cover(img: Image.Image) -> Image.Image:
    scale = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    left = (img.width - W) // 2
    top = (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def draw_text_centered(base, text, y, size, color, glow=(0, 0, 0), direction="rtl", lang="ar", cx=None, glow_alpha=200):
    font = ImageFont.truetype(str(FONT), size)
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    kw = dict(font=font, direction=direction, language=lang) if lang == "ar" else dict(font=font)
    box = d.textbbox((0, 0), text, **kw)
    x = (W - (box[2] - box[0])) // 2 - box[0] if cx is None else int(cx - (box[2] - box[0]) / 2 - box[0])
    # soft dark glow behind text for legibility on any background
    if glow_alpha > 0:
        shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).text((x, y), text, fill=tuple(glow) + (glow_alpha,), **kw)
        shadow = shadow.filter(ImageFilter.GaussianBlur(size // 10))
        base.alpha_composite(shadow)
    d.text((x, y), text, fill=tuple(color) + (255,), **kw)
    base.alpha_composite(layer)
    return box[3] - box[1]


def circle_photo(path, d):
    ph = Image.open(path).convert("RGB")
    side = min(ph.size)
    ph = ph.crop(((ph.width - side) // 2, (ph.height - side) // 2,
                  (ph.width + side) // 2, (ph.height + side) // 2)).resize((d, d), Image.LANCZOS)
    mask = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    mask = mask.resize((d, d), Image.LANCZOS)
    out = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    out.paste(ph, (0, 0), mask)
    return out


WM_FONT = ROOT / "assets" / "wm.ttf"  # Tajawal Light (OFL)
WM_FONT_BOLD = ROOT / "assets" / "wm_bold.ttf"  # Tajawal Bold (OFL), channel name


LOGO_SYMBOL = ROOT / "assets" / "logo_symbol.png"  # app logo, symbol only (white, transparent)


def draw_watermark(img, name=None, handle=None, color=None, shadow_alpha=140, shadow=None, pos=None):
    """Top-left lockup: hollow app-logo symbol | hairline | channel name over handle.
    The logo is as tall as the two text lines together; it takes the text colour (reciter style)."""
    ch = channel_cfg()
    name, handle = name or ch["name_ar"], handle or ch["handle"]
    (x0, y0), gap, hair = (pos or (64, 56)), 22, 2
    f1, f2 = ImageFont.truetype(str(WM_FONT_BOLD), 40), ImageFont.truetype(str(WM_FONT), 30)
    col = (255, 255, 255) if color is None else tuple(color)
    sh_col, sh_a = ((0, 0, 0), 170) if color is None else ((255, 255, 255), shadow_alpha)
    if shadow is not None:
        sh_col = tuple(shadow)
    # measure the two text lines
    rows, y = [], y0
    for text, font, d, lang in ((name, f1, "rtl", "ar"), (handle, f2, "ltr", "en")):
        l, t, r, b = font.getbbox(text, direction=d, language=lang)
        rows.append((text, font, d, lang, l, t, y))
        y += (b - t) + 12
    block_h = y - 12 - y0
    # logo: height = both lines
    sym = Image.open(LOGO_SYMBOL).convert("RGBA")
    lw = round(sym.width * block_h / sym.height)
    mask = sym.getchannel("A").resize((lw, block_h), Image.LANCZOS)
    xs = x0 + lw + gap                 # hairline x
    xt = xs + hair + gap               # text start x
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    for lay, fill, off, a_logo in ((shadow, sh_col + (sh_a,), 1, sh_a), (layer, col + (235,), 0, 235)):
        lg = Image.new("RGBA", (lw, block_h), fill[:3] + (0,))
        lg.putalpha(mask.point(lambda v, a=a_logo: v * a // 255))
        lay.alpha_composite(lg, (x0 + off, y0 + off))
        ImageDraw.Draw(lay).rectangle((xs + off, y0 - 2 + off, xs + hair - 1 + off, y0 + block_h + 2 + off),
                                      fill=fill[:3] + (int(fill[3] * 0.38),))
        for text, font, d, lang, l, t, yy in rows:
            ImageDraw.Draw(lay).text((xt - l + off, yy - t + off), text, font=font, fill=fill, direction=d, language=lang)
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(4)))
    img.alpha_composite(layer)


SURAH_FONT = ROOT / "assets" / "surah_naskh.ttf"  # GF Surah Name Naskh: "1".."114" -> surah name ligature, "117"/"118" frames


def _glyph(code, h_max, w_max, color):
    """RGBA image of a ligature from the surah-name font, scaled to fit (w_max, h_max), tight-cropped."""
    f = ImageFont.truetype(str(SURAH_FONT), 400)
    l, t, r, b = f.getbbox(code)
    im = Image.new("RGBA", (r - l + 20, b - t + 20), tuple(color) + (0,))
    ImageDraw.Draw(im).text((10 - l, 10 - t), code, font=f, fill=tuple(color) + (255,))
    a = np.asarray(im.getchannel("A"), np.float32)
    rows, cols = np.flatnonzero(a.sum(1) > a.sum(1).max() * 0.02), np.flatnonzero(a.sum(0) > a.sum(0).max() * 0.02)
    im = im.crop((cols[0], rows[0], cols[-1] + 1, rows[-1] + 1))  # ignore stray specks in the font's glyphs
    k = min(w_max / im.width, h_max / im.height)
    return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)


def draw_surah_glyph(base, n, g, color, glow=(0, 0, 0), glow_alpha=150):
    """Surah name in Naskh calligraphy (font ligature = surah number), optionally inside the mushaf frame."""
    cx, cy = g["cx"], g["cy"]
    lay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    if g.get("frame"):
        fr = _glyph(str(g["frame"]), 10 ** 4, g["w"], color)
        lay.alpha_composite(fr, (round(cx - fr.width / 2), round(cy - fr.height / 2)))
        nm = _glyph(str(n), fr.height * g.get("inner_h", 0.62), fr.width * g.get("inner_w", 0.40), color)
    else:
        nm = _glyph(str(n), g["h"], g["w"], color)
    lay.alpha_composite(nm, (round(cx - nm.width / 2), round(cy - nm.height / 2 + g.get("dy", 0))))
    if glow_alpha > 0:
        sh = Image.new("RGBA", base.size, tuple(glow) + (0,))
        sh.putalpha(lay.getchannel("A").point(lambda v: v * glow_alpha // 255))
        base.alpha_composite(sh.filter(ImageFilter.GaussianBlur(g.get("glow_blur", 6))))
    base.alpha_composite(lay)


def make_card(surah, surah_en, reciter, reciter_en, out, photo=None, theme=None, watermark=False, overlay_out=None,
              layout=None, surah_n=None):
    """Layout follows the channel's approved design: 3 centered lines + round photo top-right.
    overlay_out: also save the text/photo/watermark layer alone (RGBA PNG) for animated-sky loops."""
    src = theme if isinstance(theme, Image.Image) else Image.open(theme or THEME)
    img = cover(src.convert("RGB")).convert("RGBA")
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if layout:  # style layout: lines placed where the design asks, in the style's colour, light soft halo
        col, glow = tuple(layout.get("color", WHITE)), tuple(layout.get("glow", (255, 255, 255)))
        sg = layout.get("surah_glyph") if surah_n else None
        if sg:
            draw_surah_glyph(ov, surah_n, sg, col, glow, int(layout.get("glow_alpha", 120)))
        for text, y, size in layout["lines"]:
            if sg and "{surah}" in text:
                continue
            draw_text_centered(ov, text.format(reciter=reciter, surah=surah), y, size, col, glow=glow,
                               cx=layout.get("cx"), glow_alpha=int(layout.get("glow_alpha", 120)))
    else:
        draw_text_centered(ov, "الشيخ", 95, 100, WHITE)
        draw_text_centered(ov, reciter, 235, 110, WHITE)
        if surah_n:  # surah name in Naskh calligraphy (GF Surah Name Naskh)
            draw_surah_glyph(ov, surah_n, {"cx": W // 2, "cy": 478, "h": 140, "w": 900, "glow_blur": 10}, WHITE,
                             glow_alpha=200)
        else:
            draw_text_centered(ov, f"سورة {surah}", 380, 110, WHITE)

    if photo:  # round photo with white ring; omitted entirely when no photo is provided
        pl = (layout or {}).get("photo", {})
        d, cx, cy, ring = pl.get("d", 330), pl.get("cx", 1450), pl.get("cy", 255), pl.get("ring", 8)
        border = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(border).ellipse((cx - d // 2 - ring, cy - d // 2 - ring, cx + d // 2 + ring, cy + d // 2 + ring),
                                       fill=(255, 255, 255, 255))
        ov.alpha_composite(border.filter(ImageFilter.GaussianBlur(18)))
        ov.alpha_composite(border)
        ov.alpha_composite(circle_photo(photo, d), (cx - d // 2, cy - d // 2))
    if watermark:
        lo = layout or {}
        draw_watermark(ov, color=lo.get("color"), shadow_alpha=int(lo.get("glow_alpha", 140)), shadow=lo.get("glow"),
                       pos=lo.get("wm_pos"))
    img.alpha_composite(ov)
    img.convert("RGB").save(out, quality=92)
    if overlay_out:
        ov.save(overlay_out)


# ---------------------------------------------------------------- sunset style (sky replacement + living sky)
def sky_mask(base):
    """Soft mask of the night sky in the channel theme: dim, not-warm pixels connected to the top edge.
    The Kaaba (centre box) keeps only clearly blue pixels, so its black cloth is never touched."""
    from scipy import ndimage
    a = np.asarray(base.convert("RGB"), dtype=np.float32)
    h, w = a.shape[:2]
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    lum = 0.299 * R + 0.587 * G + 0.114 * B
    cand = (lum < 135) & ((R - B) < 38)
    kx0, kx1, ky0 = int(w * 0.375), int(w * 0.602), int(h * 0.59)
    cand[ky0:, kx0:kx1] &= ((B - R) > 22)[ky0:, kx0:kx1]
    top = lambda m: np.isin(ndimage.label(m)[0], list(set(np.unique(ndimage.label(m)[0][:3])) - {0}))
    mask = top(ndimage.binary_opening(top(cand), iterations=1))
    return ndimage.gaussian_filter(mask.astype(np.float32), 1.5), lum


def sky_plate(path, w=W, h=H, extra=0):
    """Sky photo scaled to cover (w+extra) x h, horizon kept low."""
    im = Image.open(path).convert("RGB")
    s = max((w + extra) / im.width, h / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    left = (im.width - (w + extra)) // 2
    return np.asarray(im.crop((left, 0, left + w + extra, h)), dtype=np.float32)


def compose_sunset(theme_img, sky_path):
    """Static theme with the night sky replaced by the sunset sky; lamp haze kept as warm light; light warm cast."""
    from scipy import ndimage
    base = cover(theme_img.convert("RGB"))
    m, lum = sky_mask(base)
    a = np.asarray(base, dtype=np.float32)
    sky = sky_plate(sky_path)
    ref = np.median(lum[m > 0.9]) if (m > 0.9).any() else 40.0
    sky = np.clip(sky + np.clip(ndimage.median_filter(lum, 5) - ref * 1.4, 0, 255)[..., None] * np.array([1.0, 0.8, 0.55]) * 0.6, 0, 255)
    out = a * (1 - m[..., None]) + sky * m[..., None]
    out = out * (m[..., None] + (1 - m[..., None]) * np.array([1.04, 1.0, 0.94]))
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


SKY_LOOP_SECONDS = 30


def _bird(dr, x, y, s, phase):
    """Distant bird silhouette: two curved wings, flap by phase (0..2pi)."""
    lift = np.sin(phase) * s * 0.55
    for side in (-1, 1):
        tip = (x + side * s, y - lift)
        mid = (x + side * s * 0.5, y - s * 0.25 - lift * 0.4)
        dr.line([tip, mid, (x, y)], fill=255, width=max(2, int(s / 4)), joint="curve")


def make_sky_loop(theme_img, sky_path, overlay_png, out, birds=7, drift_px=60):
    """Seamless 30 s loop: clouds drift slowly (two offset copies cross-faded so the end meets the start),
    a light, natural flock of distant birds crosses once per loop behind the minarets, text stays on top."""
    from scipy import ndimage
    base = cover(theme_img.convert("RGB"))
    m, lum = sky_mask(base)
    fg = np.asarray(compose_sunset(theme_img, sky_path), dtype=np.float32)
    sky = sky_plate(sky_path, extra=drift_px * 2 + 4)
    ref = np.median(lum[m > 0.9]) if (m > 0.9).any() else 40.0
    halo = np.clip(ndimage.median_filter(lum, 5) - ref * 1.4, 0, 255)[..., None] * np.array([1.0, 0.8, 0.55]) * 0.6
    ov = np.asarray(Image.open(overlay_png).convert("RGBA"), dtype=np.float32)
    ova, ovc = ov[..., 3:4] / 255, ov[..., :3]
    m3 = m[..., None]
    n_frames = FPS * SKY_LOOP_SECONDS
    rng = np.random.default_rng(11)
    # flock: loose V, crosses right->left at sky height, starting off-screen; plus 2 stragglers
    k = birds
    fx = np.concatenate([np.abs(np.arange(k) - k // 2) * rng.uniform(28, 40, k)]) + rng.uniform(-8, 8, k)
    fy = (np.arange(k) - k // 2) * rng.uniform(14, 20, k) + rng.uniform(-6, 6, k)
    size = rng.uniform(7, 11, k)
    flap = rng.integers(22, 30, k)                   # whole flap cycles per loop -> seamless
    ph = rng.uniform(0, 2 * np.pi, k)
    y_route = 0.53 * H                               # between the title text and the colonnade, behind minarets
    ff = subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-pix_fmt", "yuv420p",
        "-g", str(FPS * 10), "-movflags", "+faststart", str(out),
    ], stdin=subprocess.PIPE)
    for f in range(n_frames):
        t = f / n_frames
        o1 = int(round(t * drift_px)); o2 = int(round((t - 1) * drift_px))
        s1 = sky[:, drift_px + 2 + o1: drift_px + 2 + o1 + W]
        s2 = sky[:, drift_px + 2 + o2: drift_px + 2 + o2 + W]
        cur = s1 * (1 - t) + s2 * t + halo
        # birds: visible during the middle 60% of the loop (empty sky at the seam)
        layer = Image.new("L", (W, H), 0)
        u = (t - 0.2) / 0.6
        if 0 <= u <= 1:
            dr = ImageDraw.Draw(layer)
            cx = W + 300 - u * (W + 600)
            cy = y_route - 35 * np.sin(u * np.pi) - 25 * u
            for i in range(k):
                _bird(dr, cx + fx[i], cy + fy[i], size[i], 2 * np.pi * flap[i] * t + ph[i])
        bm = np.asarray(layer.filter(ImageFilter.GaussianBlur(0.8)), dtype=np.float32)[..., None] / 255 * 0.85
        cur = cur * (1 - bm) + np.array([40, 22, 30]) * bm
        frame = fg * (1 - m3) + np.clip(cur, 0, 255) * m3
        frame = frame * (1 - ova) + ovc * ova
        ff.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    ff.stdin.close()
    ff.wait()


def make_loop(card, out, rain=0.6):
    """Seamless loop: glowing drops falling + water droplets on glass.
    Every falling particle completes an integer number of wraps per loop, so the loop is invisible."""
    base = np.asarray(Image.open(card).convert("RGB"), dtype=np.float32)
    n_frames = FPS * LOOP_SECONDS
    rng = np.random.default_rng(7)

    # falling bokeh drops
    n = int(220 * rain)
    x0 = rng.uniform(0, W, n)
    y0 = rng.uniform(0, H, n)
    r = rng.choice([2, 3, 4, 6, 9], n, p=[.35, .3, .2, .1, .05]).astype(float)
    span = H + 40.0
    wraps = rng.integers(1, 4, n)
    speed = wraps * span / n_frames
    sway_a = rng.uniform(0, 6, n)
    sway_k = rng.integers(1, 3, n)
    phase = rng.uniform(0, 2 * np.pi, n)
    alpha = rng.uniform(0.35, 0.9, n)

    # static droplets on the "glass" (fixed, gently shimmering with a loop-periodic pulse)
    m = int(40 * rain)
    gx = rng.uniform(0, W, m); gy = rng.uniform(0, H * 0.75, m)
    gr = rng.uniform(5, 14, m); gp = rng.uniform(0, 2 * np.pi, m)

    ff = subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "28", "-pix_fmt", "yuv420p",
        "-g", str(n_frames), "-keyint_min", str(n_frames), "-movflags", "+faststart", str(out),
    ], stdin=subprocess.PIPE)

    for f in range(n_frames):
        t = 2 * np.pi * f / n_frames
        layer = Image.new("L", (W, H), 0)
        dr = ImageDraw.Draw(layer)
        y = (y0 + speed * f) % span - 20
        x = x0 + sway_a * np.sin(sway_k * t + phase)
        for i in range(n):
            dr.ellipse((x[i] - r[i], y[i] - r[i], x[i] + r[i], y[i] + r[i]), fill=int(255 * alpha[i]))
        for i in range(m):
            a = 0.25 + 0.12 * np.sin(t + gp[i])
            dr.ellipse((gx[i] - gr[i], gy[i] - gr[i] * 1.15, gx[i] + gr[i], gy[i] + gr[i] * 1.15),
                       outline=int(255 * a), width=2)
            dr.ellipse((gx[i] - gr[i] * .35, gy[i] - gr[i] * .7, gx[i] - gr[i] * .05, gy[i] - gr[i] * .4),
                       fill=int(255 * a * 1.6))
        mk = np.asarray(layer.filter(ImageFilter.GaussianBlur(1.6)), dtype=np.float32)[..., None] / 255
        frame = base * (1 - mk) + 240 * mk
        ff.stdin.write(frame.astype(np.uint8).tobytes())
    ff.stdin.close()
    ff.wait()


def bright_sky_mask(img):
    """Sky of a daylight/dawn image: smooth (no edges/texture) pixels connected to the top edge.
    Architecture, minarets and crowds have edges, so they are left out."""
    from scipy import ndimage
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    lum = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    mu = ndimage.uniform_filter(lum, 7)
    sd = np.sqrt(np.maximum(ndimage.uniform_filter(lum ** 2, 7) - mu ** 2, 0))
    cand = sd < 4.0
    lab, _ = ndimage.label(cand)
    mask = np.isin(lab, list(set(np.unique(lab[:3])) - {0}))
    mask = ndimage.binary_closing(mask, iterations=2)
    lab, _ = ndimage.label(~mask)                      # fill small enclosed bits (thin cloud edges), not buildings
    sizes = ndimage.sum(np.ones_like(lab), lab, range(lab.max() + 1))
    small = np.isin(lab, np.where(sizes < 1500)[0]) & (lab > 0)
    mask = mask | small
    mask = ndimage.binary_erosion(mask, iterations=2)
    return ndimage.gaussian_filter(mask.astype(np.float32), 1.2)


def clean_sky_plate(img, m, extra):
    """Sky-only plate: each row's non-sky gaps filled by interpolating the sky on both sides, rows below the
    horizon copy the last sky row; padded by `extra` px (mirrored) for drifting."""
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    h, w = m.shape
    sky = m > 0.5
    out = a.copy()
    xs = np.arange(w)
    last = None
    for y in range(h):
        row = sky[y]
        if row.sum() > w * 0.05:
            for c in range(3):
                out[y, :, c] = np.interp(xs, xs[row], a[y, row, c])
            last = out[y].copy()
        elif last is not None:
            out[y] = last
    from scipy import ndimage
    out = ndimage.gaussian_filter(out, (3, 3, 0))
    return np.concatenate([out[:, extra:0:-1], out, out[:, -2:-extra - 2:-1]], axis=1)


def make_image_loop(bg_img, overlay_png, out, birds=6, drift_px=40, bird_y=0.38):
    """Seamless 30 s loop for full-image styles: the image's own sky drifts slowly (clean plate, cross-faded
    so the end meets the start), a light flock of distant birds crosses once behind the minarets, text on top."""
    img = cover(bg_img.convert("RGB"))
    m = bright_sky_mask(img)
    base = np.asarray(img, dtype=np.float32)
    plate = clean_sky_plate(img, m, drift_px + 2)
    ov = np.asarray(Image.open(overlay_png).convert("RGBA"), dtype=np.float32)
    ova, ovc = ov[..., 3:4] / 255, ov[..., :3]
    m3 = m[..., None]
    n_frames = FPS * SKY_LOOP_SECONDS
    rng = np.random.default_rng(11)
    k = birds
    fx = np.abs(np.arange(k) - k // 2) * rng.uniform(28, 40, k) + rng.uniform(-8, 8, k)
    fy = (np.arange(k) - k // 2) * rng.uniform(14, 20, k) + rng.uniform(-6, 6, k)
    size = rng.uniform(7, 11, k)
    flap = rng.integers(22, 30, k)
    ph = rng.uniform(0, 2 * np.pi, k)
    y_route = bird_y * H
    ff = subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-pix_fmt", "yuv420p",
        "-g", str(FPS * 10), "-movflags", "+faststart", str(out),
    ], stdin=subprocess.PIPE)
    off0 = drift_px + 2
    for f in range(n_frames):
        t = f / n_frames
        o1 = int(round(t * drift_px)); o2 = int(round((t - 1) * drift_px))
        cur = plate[:, off0 + o1: off0 + o1 + W] * (1 - t) + plate[:, off0 + o2: off0 + o2 + W] * t
        layer = Image.new("L", (W, H), 0)
        u = (t - 0.2) / 0.6
        if 0 <= u <= 1:
            dr = ImageDraw.Draw(layer)
            cx = -300 + u * (W + 600)                          # left -> right, away from the text side
            cy = y_route - 30 * np.sin(u * np.pi) - 20 * u
            for i in range(k):
                _bird(dr, cx - fx[i], cy + fy[i], size[i], 2 * np.pi * flap[i] * t + ph[i])
        bm = np.asarray(layer.filter(ImageFilter.GaussianBlur(0.8)), dtype=np.float32)[..., None] / 255 * 0.7
        cur = cur * (1 - bm) + np.array([70, 70, 80]) * bm
        frame = base * (1 - m3) + cur * m3
        frame = frame * (1 - ova) + ovc * ova
        ff.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    ff.stdin.close()
    ff.wait()


def audio_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def make_video(loop, audio, out):
    """Repeat the loop by stream copy (no re-encode) for exactly the audio length."""
    dur = audio_duration(audio)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(loop), "-i", str(audio),
        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "copy",
        "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out),
    ], check=True)


def make_still_video(card, audio, out, normalize=False):
    """No-effect version: still image, 1 fps. Audio is expected to be prepared already (prepare_audio)."""
    dur = audio_duration(audio)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", "1", "-i", str(card), "-i", str(audio),
        "-c:v", "libx264", "-tune", "stillimage", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-t", f"{dur:.3f}", "-movflags", "+faststart", str(out),
    ], check=True)


def _loudnorm_measure(path, target):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                        f"loudnorm=I={target}:TP=-1.0:LRA=11:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True)
    txt = r.stderr[r.stderr.rfind("{"):r.stderr.rfind("}") + 1]
    import json as _json
    return _json.loads(txt)


def _envelope_db(path, seconds, sr=16000, hop=0.02):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-t", str(seconds), "-i", str(path), "-ac", "1", "-ar", str(sr),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    n = int(sr * hop)
    frames = x[: len(x) // n * n].reshape(-1, n)
    return 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-6), hop


def find_basmala_end(path, min_s=2.5, max_s=16.0):
    """End of the first clear pause after the opening phrase, using a level-relative threshold
    (works for quiet and loud recordings alike). Returns seconds or None."""
    db, hop = _envelope_db(path, max_s + 2)
    voiced = db[db > db.max() - 40]
    if voiced.size == 0:
        return None
    floor = np.median(voiced) - 18
    lo, hi = int(min_s / hop), min(len(db), int(max_s / hop))
    best = None
    i = lo
    while i < hi:
        if db[i] < floor:
            j = i
            while j < len(db) and db[j] < floor:
                j += 1
            gap = (j - i) * hop
            if gap >= 0.25:
                return round(i * hop + min(0.3, gap / 2), 3)
            if best is None or gap > best[1]:
                best = (i, gap)
            i = j
        else:
            i += 1
    if best and best[1] >= 0.12:
        return round(best[0] * hop + best[1] / 2, 3)
    return None


def basmala_similarity(surah, basmala, sr=16000):
    """Max normalised cross-correlation of loudness envelopes between the basmala clip and the surah opening (0..1)."""
    b, _ = _envelope_db(basmala, 15, sr)
    dur = len(b) * 0.02
    s_, _ = _envelope_db(surah, dur + 6, sr)
    if len(s_) < len(b):
        return 0.0
    b = (b - b.mean()) / (b.std() + 1e-6)
    best = 0.0
    for k in range(0, len(s_) - len(b) + 1):
        w = s_[k:k + len(b)]
        w = (w - w.mean()) / (w.std() + 1e-6)
        best = max(best, float((w * b).mean()))
    return best


_WHISPER = None


def _norm_ar(t):
    import re as _re
    t = _re.sub(r"[\u064B-\u0652\u0670\u06D6-\u06ED\u0640]", "", t)
    return t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ٱ", "ا").replace("ة", "ه").replace("ى", "ي")


def has_basmala(path, seconds=12):
    """Speech recognition on the opening seconds: does the recitation already start with the basmala?"""
    global _WHISPER
    from faster_whisper import WhisperModel
    if _WHISPER is None:
        _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")
    clip = Path(path).with_suffix(".head.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-t", str(seconds), "-i", str(path), "-ac", "1", "-ar", "16000",
                    str(clip)], check=True)
    segs, _ = _WHISPER.transcribe(str(clip), language="ar", beam_size=5, vad_filter=False)
    text = _norm_ar(" ".join(s.text for s in segs))
    clip.unlink(missing_ok=True)
    found = "بسم" in text and ("الله" in text or "الرحمن" in text or "الرحيم" in text)
    return found, text.strip()[:80]


def prepare_audio(src, out, prefix=None, target=-14):
    """[optional basmala prefix] + recitation, two-pass loudness normalisation to YouTube level, AAC 192k."""
    tmp = Path(out).with_suffix(".joined.wav")
    if prefix:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(prefix), "-i", str(src), "-filter_complex",
                        "[0:a]aresample=44100,aformat=channel_layouts=stereo[a0];"
                        "[1:a]aresample=44100,aformat=channel_layouts=stereo[a1];"
                        "[a0][a1]concat=n=2:v=0:a=1[a]", "-map", "[a]", str(tmp)], check=True)
    else:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "44100", "-ac", "2", str(tmp)],
                       check=True)
    m = _loudnorm_measure(tmp, target)
    af = (f"loudnorm=I={target}:TP=-1.0:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
          f"linear=true,aresample=44100")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp), "-af", af, "-c:a", "aac", "-b:a", "192k",
                    str(out)], check=True)
    tmp.unlink(missing_ok=True)
    return out


def cut(src, out, end):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-t", f"{end:.3f}",
                    "-af", "afade=t=out:st=%.3f:d=0.15" % max(0, end - 0.15), "-ar", "44100", "-ac", "2", str(out)],
                   check=True)
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card")
    for a in ("--surah", "--surah-en", "--reciter", "--reciter-en", "--out"):
        c.add_argument(a, required=True)
    c.add_argument("--photo")
    c.add_argument("--theme")
    lp = sub.add_parser("loop")
    lp.add_argument("--card", required=True)
    lp.add_argument("--out", required=True)
    lp.add_argument("--rain", type=float, default=0.6)
    v = sub.add_parser("video")
    v.add_argument("--loop", required=True)
    v.add_argument("--audio", required=True)
    v.add_argument("--out", required=True)
    a = p.parse_args()
    if a.cmd == "card":
        make_card(a.surah, a.surah_en, a.reciter, a.reciter_en, a.out, a.photo, a.theme)
    elif a.cmd == "loop":
        make_loop(a.card, a.out, a.rain)
    else:
        make_video(a.loop, a.audio, a.out)
