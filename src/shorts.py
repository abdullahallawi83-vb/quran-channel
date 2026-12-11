"""Vertical Shorts with verse text synced EXACTLY to the audio.

Sync method: per-ayah audio files (everyayah.com). Each ayah is shown for exactly the length of its own file,
so the text can never drift. No speech recognition, no estimated timings.

Text: King Fahd Complex Hafs v18 (data/kfgqpc_hafs_v18.json, assets/hafs.ttf).
Translation: Pickthall 1930, public domain (data/pickthall.json).

Usage (GitHub Actions):
  python src/shorts.py preview --reciter yasser-aldosari --surah 114      # one PRIVATE Short
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline  # noqa: E402
import youtube  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HAFS = ROOT / "assets" / "hafs.ttf"
HEADER_FONT = ROOT / "assets" / "font.ttf"
EN_FONT = ROOT / "assets" / "garamond.ttf"
AR = json.loads((ROOT / "data" / "kfgqpc_hafs_v18.json").read_text(encoding="utf-8"))
EN = json.loads((ROOT / "data" / "pickthall.json").read_text(encoding="utf-8"))
W, H, FPS, XFADE = 1080, 1920, 30, 0.35
GOLD, WHITE, SOFT = (236, 200, 120), (248, 244, 234), (225, 220, 205)
EVERYAYAH = "https://everyayah.com/data/"
# known everyayah folders; anything else is discovered from the index page
FOLDERS = {"yasser-aldosari": ["Yasser_Ad-Dussary_128kbps"]}
FORCE = False
UA = {"User-Agent": "Mozilla/5.0 (quran-channel)"}


def log(msg):
    print(msg, flush=True)


def _get(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def find_folder(r):
    """everyayah folder for a reciter: known list first, else match the English name on the index page."""
    cands = ([r["folder"]] if r.get("folder") else []) + list(FOLDERS.get(r["id"], []))
    try:
        idx = _get(EVERYAYAH).decode("utf-8", "ignore")
        names = sorted(set(re.findall(r'href="([^"/?]+)/"', idx)))
        keys = [k.lower() for k in re.split(r"[\s\-_]+", r["name_en"]) if len(k) > 2]
        last = keys[-1] if keys else ""
        cands += [n for n in names if last and last[:4] in n.lower().replace("-", "").replace("_", "")]
    except Exception as e:  # noqa: BLE001
        log(f"index read failed: {e}")
    for c in dict.fromkeys(cands):
        try:
            if len(_get(f"{EVERYAYAH}{c}/001001.mp3", 30)) > 5000:
                log(f"everyayah folder: {c}")
                return c
        except Exception:  # noqa: BLE001
            continue
    raise SystemExit(f"no per-ayah audio found for {r['id']} (tried {cands})")


def duration(p):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                 "default=nw=1:nk=1", str(p)], capture_output=True, text=True, check=True).stdout)


# ---------- drawing ----------
def cover(img):
    s = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    l, t = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((l, t, l + W, t + H))


def wrap(draw, text, font, maxw, **kw):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font, **kw) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def block(img, lines, font, y, color, lh, kw):
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ly = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ds, dl = ImageDraw.Draw(sh), ImageDraw.Draw(ly)
    for i, ln in enumerate(lines):
        x = (W - dl.textlength(ln, font=font, **kw)) / 2
        ds.text((x, y + i * lh), ln, font=font, fill=(0, 0, 0, 220), **kw)
        dl.text((x, y + i * lh), ln, font=font, fill=color + (255,), **kw)
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)))
    img.alpha_composite(ly)
    return y + len(lines) * lh


def frame(bg, header, ar, en):
    img = bg.copy()
    d = ImageDraw.Draw(img)
    rtl = dict(direction="rtl", language="ar")
    block(img, [header], ImageFont.truetype(str(HEADER_FONT), 46), 110, GOLD, 60, rtl)
    size = 104
    far = ImageFont.truetype(str(HAFS), size)
    ar_lines = wrap(d, ar, far, W * 0.84, **rtl)
    while len(ar_lines) > 6 and size > 60:  # long ayat: shrink to fit
        size -= 8
        far = ImageFont.truetype(str(HAFS), size)
        ar_lines = wrap(d, ar, far, W * 0.84, **rtl)
    fen = ImageFont.truetype(str(EN_FONT), 50 if len(en) < 160 else 40)
    en_lines = wrap(d, en, fen, W * 0.8)
    alh, elh = int(size * 1.9), int(fen.size * 1.32)
    total = len(ar_lines) * alh + 50 + len(en_lines) * elh
    y = block(img, ar_lines, far, (H - total) // 2 - 40, WHITE, alh, rtl)
    block(img, en_lines, fen, y + 50, SOFT, elh, {})
    block(img, [pipeline.CH["handle"]], ImageFont.truetype(str(EN_FONT), 40), H - 170, GOLD, 50, {})
    return np.asarray(img.convert("RGB"), dtype=np.float32)


# ---------- building ----------
def build_short(r, n, first, last, work, with_basmala=True):
    s = pipeline.SURAHS[n]
    folder = find_folder(r)
    items = []  # (audio_path, arabic, english)
    if with_basmala and n not in (1, 9) and first == 1:
        p = work / "001001.mp3"
        p.write_bytes(_get(f"{EVERYAYAH}{folder}/001001.mp3"))
        items.append((p, AR["1:1"].rsplit("\xa0", 1)[0], EN["1:1"]))
    for a in range(first, last + 1):
        name = f"{n:03d}{a:03d}.mp3"
        p = work / name
        p.write_bytes(_get(f"{EVERYAYAH}{folder}/{name}"))
        items.append((p, AR[f"{n}:{a}"], EN[f"{n}:{a}"]))

    # exact cue points = cumulative real durations of the decoded per-ayah audio
    wavs, cues, t = [], [], 0.0
    for i, (p, _, _) in enumerate(items):
        w = work / f"a{i:03d}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(p), "-ar", "44100", "-ac", "2", str(w)], check=True)
        cues.append(t)
        t += duration(w)
        wavs.append(w)
    total = t
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{w}'\n" for w in wavs))
    audio = work / "audio.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-af", "loudnorm=I=-14:TP=-1.0:LRA=11", "-c:a", "aac", "-b:a", "192k", str(audio)], check=True)
    log("cues: " + ", ".join(f"{c:.2f}" for c in cues) + f" | total {total:.2f}s")

    theme = ROOT / "reciters" / r["id"] / "theme.jpg"
    bg = cover(Image.open(theme if theme.exists() else ROOT / "assets" / "theme.jpg").convert("RGB")).convert("RGBA")
    bg.alpha_composite(Image.new("RGBA", bg.size, (0, 0, 0, 120)))
    header = f"سورة {s['ar']}  |  الشيخ {r['name_ar']}"
    frames = [frame(bg, header, ar, en) for _, ar, en in items]
    Image.fromarray(frames[min(1, len(frames) - 1)].astype(np.uint8)).save(work / "thumb.jpg", quality=90)

    out = work / f"short_{n:03d}_{first}-{last}.mp4"
    ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                           "-r", str(FPS), "-i", "-", "-i", str(audio), "-map", "0:v", "-map", "1:a",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                           "-c:a", "copy", "-shortest", "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
    for f in range(int(total * FPS) + 1):
        tt = f / FPS
        k = max(i for i, c in enumerate(cues) if c <= tt)
        img = frames[k]
        if k > 0 and tt - cues[k] < XFADE:
            a = (tt - cues[k]) / XFADE
            img = frames[k - 1] * (1 - a) + frames[k] * a
        ff.stdin.write(img.astype(np.uint8).tobytes())
    ff.stdin.close()
    if ff.wait() != 0:
        raise SystemExit("ffmpeg failed")
    return out, work / "thumb.jpg", total, cues


def run_preview(rid, n, first=1, last=0):
    cfg, state = pipeline.load(pipeline.CONFIG, []), pipeline.load(pipeline.STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    s = pipeline.SURAHS[n]
    last = last or s["verses"]
    done = [x for x in state.get("short_previews", []) if x["reciter"] == rid and x["surah"] == n and x.get("video_id")]
    if done:
        log(f"already uploaded: https://youtube.com/shorts/{done[0]['video_id']}")
        return
    # never take an upload slot from the long-video plan: only after daily_count is done in the last 24h
    import datetime as dt
    settings = pipeline.load(pipeline.SETTINGS, {})
    cut = dt.datetime.now(dt.timezone.utc).timestamp() - 86400
    recent = 0
    for rs in state.get("reciters", {}).values():
        for e in rs.get("surahs", {}).values():
            try:
                if e.get("video_id") and dt.datetime.fromisoformat(e["at"].replace("Z", "+00:00")).timestamp() > cut:
                    recent += 1
            except Exception:  # noqa: BLE001
                pass
    if recent < int(settings.get("daily_count", 5)) and not FORCE:
        log(f"waiting: long-video plan first ({recent}/{settings.get('daily_count')} in last 24h)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        out, thumb, total, cues = build_short(r, n, first, last, Path(tmp))
        keep = ROOT / "previews" / f"short_{rid}_{n:03d}.mp4"  # viewable copy in the repo
        keep.parent.mkdir(exist_ok=True)
        keep.write_bytes(out.read_bytes())
        subprocess.run(["git", "add", "-f", str(keep)], cwd=ROOT)
        pipeline.commit(f"short preview file {rid} {n:03d}")
        if total > 59:
            log(f"WARNING: {total:.1f}s > 59s")
        title = f"سورة {s['ar']} | الشيخ {r['name_ar']} #Shorts"
        desc = (f"سورة {s['ar']} بصوت الشيخ {r['name_ar']}\nSurah {s['en']} – Sheikh {r['name_en']}\n\n"
                "Translation: Marmaduke Pickthall (1930)\n#Quran #القرآن_الكريم #Shorts")
        yt = youtube.client()
        try:
            resp = youtube.upload(yt, out, title, desc, ["القرآن الكريم", "Quran", "Shorts", r["name_en"], s["en"]],
                                  "private")
        except youtube.QuotaExceeded:
            log("YouTube daily limit: will retry on the next scheduled run")
            return
    state = pipeline.load(pipeline.STATE, {"reciters": {}})
    state.setdefault("short_previews", []).insert(0, {"reciter": rid, "surah": n, "ayat": [first, last],
                                                      "video_id": resp["id"], "seconds": round(total, 2),
                                                      "cues": [round(c, 2) for c in cues], "at": pipeline.now()})
    pipeline.save(pipeline.STATE, state)
    pipeline.commit(f"short preview {rid} {n:03d}")
    log(f"SHORT PREVIEW (private) https://youtube.com/shorts/{resp['id']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["preview", "build"])
    ap.add_argument("--reciter", default="yasser-aldosari")
    ap.add_argument("--surah", type=int, default=114)
    ap.add_argument("--first", type=int, default=1)
    ap.add_argument("--last", type=int, default=0)
    a = ap.parse_args()
    if a.mode == "preview":
        run_preview(a.reciter, a.surah, a.first, a.last)
    else:  # local build only, no upload
        cfg = pipeline.load(pipeline.CONFIG, [])
        r = next(x for x in cfg if x["id"] == a.reciter)
        w = Path(tempfile.mkdtemp())
        print(build_short(r, a.surah, a.first, a.last or pipeline.SURAHS[a.surah]["verses"], w))
