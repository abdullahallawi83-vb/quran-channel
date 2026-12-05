"""Render the still card (theme + text) and an optional seamless rain loop.

Usage:
  python render.py card  --surah "الفاتحة" --surah-en "Al-Fatihah" --reciter "ياسر الدوسري" --reciter-en "Yasser Al-Dosari" --out card.png
  python render.py loop  --card card.png --out loop.mp4 [--rain 0.6]
  python render.py video --loop loop.mp4 --audio 001.mp3 --out 001.mp4
"""
import argparse
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

if not features.check("raqm"):
    raise SystemExit("Pillow lacks libraqm: Arabic text would render broken. Install libraqm0/libfribidi0.")

ROOT = Path(__file__).resolve().parent.parent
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


def draw_text_centered(base, text, y, size, color, glow=(0, 0, 0), direction="rtl", lang="ar"):
    font = ImageFont.truetype(str(FONT), size)
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    kw = dict(font=font, direction=direction, language=lang) if lang == "ar" else dict(font=font)
    box = d.textbbox((0, 0), text, **kw)
    x = (W - (box[2] - box[0])) // 2 - box[0]
    # soft dark glow behind text for legibility on any background
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((x, y), text, fill=glow + (200,), **kw)
    shadow = shadow.filter(ImageFilter.GaussianBlur(size // 10))
    base.alpha_composite(shadow)
    d.text((x, y), text, fill=color + (255,), **kw)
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


def draw_watermark(img, name="القرآن الكريم كاملاً", handle="@AlQuranKamel"):
    """Channel name + handle, bottom-left above YouTube's control bar; light weight, faint soft shadow, no box."""
    x0, bottom = 64, H - 150
    f1, f2 = ImageFont.truetype(str(WM_FONT), 40), ImageFont.truetype(str(WM_FONT), 30)
    lines = [(handle, f2, "ltr", "en"), (name, f1, "rtl", "ar")]  # drawn bottom-up
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    y = bottom
    for text, font, d, lang in lines:
        l, t, r, b = font.getbbox(text, direction=d, language=lang)
        y -= (b - t)
        for lay, fill, off in ((shadow, (0, 0, 0, 170), 1), (layer, (255, 255, 255, 240), 0)):
            ImageDraw.Draw(lay).text((x0 - l + off, y - t + off), text, font=font, fill=fill, direction=d, language=lang)
        y -= 12
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(4)))
    img.alpha_composite(layer)


def make_card(surah, surah_en, reciter, reciter_en, out, photo=None, theme=None, watermark=False):
    """Layout follows the channel's approved design: 3 centered lines + round photo top-right."""
    img = cover(Image.open(theme or THEME).convert("RGB")).convert("RGBA")
    draw_text_centered(img, "الشيخ", 95, 100, WHITE)
    draw_text_centered(img, reciter, 235, 110, WHITE)
    draw_text_centered(img, f"سورة {surah}", 380, 110, WHITE)

    if photo:  # round photo with white ring; omitted entirely when no photo is provided
        d, cx, cy, ring = 330, 1450, 255, 8
        border = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(border).ellipse((cx - d // 2 - ring, cy - d // 2 - ring, cx + d // 2 + ring, cy + d // 2 + ring),
                                       fill=(255, 255, 255, 255))
        img.alpha_composite(border.filter(ImageFilter.GaussianBlur(18)))
        img.alpha_composite(border)
        img.alpha_composite(circle_photo(photo, d), (cx - d // 2, cy - d // 2))
    if watermark:
        draw_watermark(img)
    img.convert("RGB").save(out, quality=92)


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
