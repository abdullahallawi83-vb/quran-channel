"""Effect library for reciter themes: one background image + any mix of effects -> seamless 30 s loop.

Layers (back to front): background image, sky drift, far birds (behind minarets), particles/atmosphere,
text overlay, near birds. Every motion is periodic over the loop, so the loop repeats without a visible cut.
The text-free layers are rendered once per theme and cached; each surah only composites its title (fast).
"""
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import render

W, H, FPS = render.W, render.H, render.FPS
SECONDS = 30

# id -> Arabic label (shown in the dashboard)
EFFECTS = {
    "clouds": "غيوم متحركة",
    "birds": "طيور",
    "rain": "مطر",
    "snow": "ثلج",
    "leaves": "أوراق أشجار",
    "petals": "بتلات ورد",
    "dust": "غبار ذهبي",
    "fireflies": "أضواء متلألئة",
    "bokeh": "بوكيه ضوئي",
    "fog": "ضباب خفيف",
    "rays": "أشعة شمس",
}


def _sky(img):
    m = render.bright_sky_mask(img)
    if m.mean() < 0.05:  # night / dark sky
        m, _ = render.sky_mask(img)
    return m


def window_mask(img, erode=9):
    """Outside view through the glass: cool (blue-grey) regions; each pane filled column-wise from its top
    down to the first foreground object, then eroded so frames, curtains and furniture edges stay untouched."""
    import cv2
    a = np.asarray(img.convert("RGB")).astype(np.int16)
    cool = ((a[..., 2] - a[..., 0]) > 18).astype(np.uint8)
    cool = cv2.morphologyEx(cool, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    cool = cv2.morphologyEx(cool, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(cool)
    out = np.zeros_like(cool)
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] < 20000:
            continue
        comp = lab == i
        for x in range(st[i, 0], st[i, 0] + st[i, 2]):
            ys = np.flatnonzero(comp[:, x])
            if len(ys):
                out[ys[0]:ys[-1] + 1, x] = 1
    out = cv2.erode(out, np.ones((erode, erode), np.uint8))
    return cv2.GaussianBlur(out.astype(np.float32), (5, 5), 0)


def _fbm(h, w, rng, octaves=6):
    out = np.zeros((h, w), np.float32)
    amp = tot = 0.0
    amp = 1.0
    for o in range(octaves):
        f = 2 ** o
        g = rng.standard_normal((max(2, 3 * f), max(2, 5 * f))).astype(np.float32)
        out += amp * np.asarray(Image.fromarray(g).resize((w, h), Image.BICUBIC))
        tot += amp
        amp *= 0.55
    out /= tot
    return (out - out.min()) / (out.max() - out.min() + 1e-6)


class _Particles:
    """Falling / floating particles; each completes an integer number of trips per loop."""

    def __init__(self, kind, rng, n_frames, k=1.0):
        self.kind, self.nf = kind, n_frames
        cfg = {
            "rain": (int(170 * k), (1, 1), (3, 6)), "snow": (int(130 * k), (1.5, 4), (1, 2)),
            "leaves": (int(16 * k), (9, 17), (1, 2)), "petals": (int(22 * k), (6, 11), (1, 2)),
            "dust": (int(80 * k), (1, 2.6), (1, 1)), "fireflies": (int(40 * k), (2, 3.5), (1, 1)),
            "bokeh": (int(24 * k), (18, 55), (1, 1)),
        }[kind]
        n = self.n = max(1, cfg[0])
        self.x0, self.y0 = rng.uniform(0, W, n), rng.uniform(0, H, n)
        self.r = rng.uniform(*cfg[1], n)
        self.wraps = rng.integers(cfg[2][0], cfg[2][1] + 1, n)
        self.ph = rng.uniform(0, 2 * np.pi, n)
        self.k1 = rng.integers(1, 4, n)          # sway / wander cycles per loop
        self.k2 = rng.integers(2, 6, n)          # rotation / pulse cycles per loop
        self.a = rng.uniform(0.35, 0.9, n)
        pal = {"leaves": [(176, 108, 40), (150, 88, 32), (126, 140, 52), (196, 140, 60)],
               "petals": [(244, 176, 188), (236, 150, 170), (250, 206, 214)]}.get(kind)
        self.col = [pal[i % len(pal)] for i in rng.integers(0, 99, n)] if pal else None

    def draw(self, layer, f):
        t = f / self.nf
        tau = 2 * np.pi * t
        d = ImageDraw.Draw(layer)
        kd = self.kind
        for i in range(self.n):
            if kd in ("rain", "snow", "leaves", "petals"):
                span = H + 60
                y = (self.y0[i] + self.wraps[i] * span * t) % span - 30
                sway = {"rain": 0, "snow": 10, "leaves": 45, "petals": 35}[kd]
                x = self.x0[i] + sway * np.sin(self.k1[i] * tau + self.ph[i]) + (-40 * t * self.wraps[i] if kd == "rain" else 0)
                x %= W
                if kd == "rain":
                    L = 16 + 14 * self.a[i]
                    d.line([(x, y), (x - 4, y + L)], fill=(150, 160, 178, int(150 * self.a[i])), width=2)
                elif kd == "snow":
                    r = self.r[i]
                    d.ellipse((x - r - 1, y - r - 1, x + r + 1, y + r + 1), fill=(170, 175, 190, int(90 * self.a[i])))
                    d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, int(235 * self.a[i])))
                else:  # leaf / petal: tumbling ellipse with pointed tips
                    ang = self.k2[i] * tau + self.ph[i]
                    r = self.r[i]
                    squash = 0.25 + 0.75 * abs(np.cos(self.k2[i] * tau * 0.5 + self.ph[i]))
                    q = np.linspace(0, 2 * np.pi, 16, endpoint=False)
                    lx = r * np.cos(q)
                    ly = r * (0.42 if kd == "leaves" else 0.62) * squash * np.sin(q) * np.abs(np.cos(q)) ** (0.35 if kd == "leaves" else 0.0)
                    ca, sa = np.cos(ang), np.sin(ang)
                    pts = list(zip(x + lx * ca - ly * sa, y + lx * sa + ly * ca))
                    d.polygon(pts, fill=self.col[i] + (int(235 * (0.6 + 0.4 * self.a[i])),))
            else:  # floating
                wx = 40 if kd != "bokeh" else 120
                x = (self.x0[i] + wx * np.sin(self.k1[i] * tau + self.ph[i])) % W
                y = (self.y0[i] - (self.wraps[i] * (H + 60) * t if kd == "dust" else 30 * np.sin(self.k1[i] * tau * 0.5 + self.ph[i]))) % (H + 60) - 30
                pulse = 0.5 + 0.5 * np.sin(self.k2[i] * tau + self.ph[i])
                r = self.r[i]
                if kd == "dust":
                    c, a = (255, 222, 160), 0.35 + 0.55 * pulse
                elif kd == "fireflies":
                    c, a = (236, 244, 160), 0.15 + 0.85 * pulse
                    d.ellipse((x - r * 3, y - r * 3, x + r * 3, y + r * 3), fill=c + (int(40 * a),))
                else:
                    c, a = (255, 236, 200), 0.10 + 0.14 * pulse
                d.ellipse((x - r, y - r, x + r, y + r), fill=c + (int(255 * a * self.a[i]),))


def _birds(dr, rng_state, t, near, near_scale=3.6, near_y=0.24, near_spread=1.0):
    """Flock crossing once per loop. Far: small, behind minarets, first half. Near: large, in front of the
    text, second half, so the two flocks never overlap."""
    k, fx, fy, size, flap, ph = rng_state
    u = (t - (0.12 if not near else 0.55)) / (0.5 if not near else 0.38)
    if not 0 <= u <= 1:
        return
    if near:
        cx, cy, sc = W + 300 - u * (W + 600), near_y * H + 50 * np.sin(u * np.pi) - 70 * u, near_scale
    else:
        cx, cy, sc = -300 + u * (W + 600), 0.38 * H - 30 * np.sin(u * np.pi) - 20 * u, 1.0
    for i in range(k):
        dx = fx[i] * sc * (1 if near else -1)
        render._bird(dr, cx + dx, cy + fy[i] * sc * (near_spread if near else 1.0), size[i] * sc, 2 * np.pi * flap[i] * t + ph[i])


def _flock(rng, k):
    return (k, np.abs(np.arange(k) - k // 2) * rng.uniform(28, 40, k) + rng.uniform(-8, 8, k),
            (np.arange(k) - k // 2) * rng.uniform(14, 20, k) + rng.uniform(-6, 6, k),
            rng.uniform(7, 11, k), rng.integers(22, 30, k), rng.uniform(0, 2 * np.pi, k))


def _ff(out, alpha=False, seconds=SECONDS):
    if alpha:  # near layer with transparency
        args = ["-c:v", "qtrle", str(out)]
        pix = "rgba"
    else:
        args = ["-c:v", "libx264", "-preset", "medium", "-crf", "24", "-pix_fmt", "yuv420p",
                "-g", str(FPS * 10), "-movflags", "+faststart", str(out)]
        pix = "rgb24"
    return subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", pix,
                             "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", *args], stdin=subprocess.PIPE)


def fx_layers(bg_path, effects, cache_dir, opts=None):
    """Render (once, cached) the text-free background loop and the optional near-birds alpha layer."""
    opts = opts or {}
    effects = [e for e in effects if e in EFFECTS]
    key = hashlib.sha1((str(Path(bg_path).stat().st_size) + str(bg_path) + json.dumps([effects, opts], sort_keys=True)).encode()).hexdigest()[:12]
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    bg_out, fg_out = cache_dir / f"fx-{key}.mp4", cache_dir / f"fx-{key}-near.mov"
    near = "birds" in effects and opts.get("near_birds", True)
    if bg_out.exists() and (not near or fg_out.exists()):
        return bg_out, (fg_out if near else None)

    img = render.cover(Image.open(bg_path).convert("RGB"))
    base = np.asarray(img, dtype=np.float32)
    nf = FPS * SECONDS
    rng = np.random.default_rng(11)
    need_sky = "clouds" in effects or "birds" in effects or (opts.get("rays_sky_only") and "rays" in effects)
    m = _sky(img) if need_sky else None
    m3 = m[..., None] if m is not None else None
    drift = int(opts.get("drift_px", 40))
    plate = render.clean_sky_plate(img, m, drift + 2) if "clouds" in effects else None
    far = _flock(rng, int(opts.get("birds", 6))) if "birds" in effects else None
    nearf = _flock(np.random.default_rng(5), int(opts.get("near_birds_count", 4))) if near else None
    parts = [_Particles(e, rng, nf, float(opts.get("density", 1.0)))
             for e in effects if e in ("rain", "snow", "leaves", "petals", "dust", "fireflies", "bokeh")]
    fog = None
    if "fog" in effects:
        n1 = _fbm(H // 4, W // 4 + 64, rng)
        fog = np.asarray(Image.fromarray((n1 * 255).astype(np.uint8)).resize((W + 256, H), Image.BICUBIC), np.float32) / 255
        fog *= np.clip((np.arange(H)[:, None] / H - 0.35) / 0.4, 0, 1)    # low-lying
    rays = None
    if "rays" in effects:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        ox, oy = opts.get("rays_origin", (-200, -200))          # default: shafts from the top-left corner
        ang = np.arctan2(yy - oy, xx - ox)
        rays = (0.5 + 0.5 * np.sin(ang * float(opts.get("rays_n", 22)))) ** 4 * \
            np.exp(-np.hypot(xx - ox, yy - oy) / (W * float(opts.get("rays_reach", 0.7)))) * 0.5 * float(opts.get("rays_strength", 1.0))
        if opts.get("rays_sky_only") and m is not None:     # light only through the sky, never over the crowd/Kaaba
            rays = rays * m

    pmask = window_mask(img)[..., None] if opts.get("mask") == "window" else None  # particles only behind the glass
    ffb = _ff(bg_out)
    ffn = _ff(fg_out, alpha=True) if near else None
    for f in range(nf):
        t = f / nf
        fr = base.copy()
        if plate is not None:
            o1, o2 = int(round(t * drift)), int(round((t - 1) * drift))
            cur = plate[:, drift + 2 + o1: drift + 2 + o1 + W] * (1 - t) + plate[:, drift + 2 + o2: drift + 2 + o2 + W] * t
            fr = fr * (1 - m3) + cur * m3
        if far is not None:
            lay = Image.new("L", (W, H), 0)
            _birds(ImageDraw.Draw(lay), far, t, near=False)
            bm = np.asarray(lay.filter(ImageFilter.GaussianBlur(0.8)), np.float32)[..., None] / 255 * 0.7 * m3
            fr = fr * (1 - bm) + np.array([70, 70, 80]) * bm
        if fog is not None:
            o1, o2 = int(t * 128), int((t - 1) * 128) + 128
            fg_ = (fog[:, o1:o1 + W] * (1 - t) + fog[:, o2:o2 + W] * t)[..., None] * 0.38
            fr = fr * (1 - fg_) + 240 * fg_
        if rays is not None:
            fr = fr + rays[..., None] * (0.6 + 0.4 * np.sin(2 * np.pi * 2 * t)) * np.array(opts.get("rays_color", [60, 45, 20]))
        if parts:
            lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            for p in parts:
                p.draw(lay, f)
            lay = lay.filter(ImageFilter.GaussianBlur(0.7))
            la = np.asarray(lay, np.float32)
            a = la[..., 3:4] / 255
            if pmask is not None:
                a = a * pmask
            fr = fr * (1 - a) + la[..., :3] * a
        ffb.stdin.write(np.clip(fr, 0, 255).astype(np.uint8).tobytes())
        if ffn:
            lay = Image.new("L", (W, H), 0)
            _birds(ImageDraw.Draw(lay), nearf, t, near=True, near_scale=float(opts.get("near_scale", 3.6)),
                   near_y=float(opts.get("near_y", 0.24)), near_spread=float(opts.get("near_spread", 1.0)))
            a = np.asarray(lay.filter(ImageFilter.GaussianBlur(1.0)), np.uint8)
            rgba = np.zeros((H, W, 4), np.uint8)
            rgba[..., :3] = (45, 38, 40)
            rgba[..., 3] = np.clip(a.astype(np.float32) * 0.95, 0, 255).astype(np.uint8)
            ffn.stdin.write(rgba.tobytes())
    for p in (ffb, ffn):
        if p:
            p.stdin.close()
            p.wait()
    return bg_out, (fg_out if near else None)


def compose_loop(bg_loop, text_png, near_mov, out):
    """Per surah: background loop + title + near birds -> 30 s loop (stream-copied later for the audio length)."""
    inputs = ["-i", str(bg_loop), "-i", str(text_png)] + (["-i", str(near_mov)] if near_mov else [])
    fc = "[0:v][1:v]overlay=0:0[a]" + (";[a][2:v]overlay=0:0[v]" if near_mov else "")
    out_label = "[v]" if near_mov else "[a]"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", fc, "-map", out_label,
                    "-t", str(SECONDS), "-c:v", "libx264", "-preset", "medium", "-crf", "24", "-pix_fmt", "yuv420p",
                    "-g", str(FPS * 10), "-movflags", "+faststart", str(out)], check=True)
