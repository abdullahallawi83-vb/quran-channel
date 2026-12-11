"""Public Short on a VIDEO background (separate from the long-video pipeline; never touches state.json).

Layers (back to front): looping background video -> light black mask (stronger behind the text) ->
snow (same particle effect as the long videos) -> reciter + surah header -> the current ayah.
Sync: per-ayah audio files (everyayah.com); each ayah is shown exactly for the length of its own file.

Driven by config/short_publish.json; result recorded in state/shorts.json (no duplicate uploads).
Exit code 3 = YouTube daily limit still reached after waiting -> the workflow re-dispatches itself.
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fx  # noqa: E402
import pipeline  # noqa: E402
import shorts  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "short_publish.json"
OUT_STATE = ROOT / "state" / "shorts.json"
W, H, FPS, XFADE = 1080, 1920, 30, 0.35
WHITE = (255, 255, 255)
_CH = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8")).get("channel", {})
CHANNEL = _CH.get("handle", "@AlQuranAlSawti")          # change in config/settings.json -> channel
CHANNEL_AR = _CH.get("name_ar", "القرآن الصوتي")
WM_FONT = ROOT / "assets" / "wm.ttf"
SUB_TEXT = "اشترك في القناة واستمع إلى القرآن كاملاً لجميع القرّاء"
ZOOM = 0.08  # slow push-in over the whole Short (motion from the first frame)
SUB_SECONDS, SUB_Y = 4.5, 1470  # shown at the bottom during the last seconds of the recitation (video loops cleanly)
CH_Y = 1330  # channel name: bottom third, centred
log = shorts.log

# text zone: top third, above the Kaaba
HEAD_Y, AYAH_TOP, AYAH_BOTTOM, AYAH_BOTTOM_LONG = 175, 390, 760, 880
PAGE_SIZE = 96  # one-line pages for long ayat


def text_layer(header_top, header_main, ayah, end=False):
    """RGBA layer with soft shadow (premultiplied float arrays: rgb*a, a)."""
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dl, ds = ImageDraw.Draw(lay), ImageDraw.Draw(sh)
    rtl = dict(direction="rtl", language="ar")

    def line(txt, font, y, alpha=255):
        x = (W - dl.textlength(txt, font=font, **rtl)) / 2
        ds.text((x, y), txt, font=font, fill=(0, 0, 0, 200), **rtl)
        dl.text((x, y), txt, font=font, fill=WHITE + (alpha,), **rtl)

    f1 = ImageFont.truetype(str(shorts.HEADER_FONT), 50)
    f2 = ImageFont.truetype(str(shorts.HEADER_FONT), 74)
    line(header_top, f1, HEAD_Y, 225)
    line(header_main, f2, HEAD_Y + 68)
    # thin divider
    cy = HEAD_Y + 178
    dl.line([(W / 2 - 90, cy), (W / 2 + 90, cy)], fill=WHITE + (150,), width=2)
    dl.ellipse((W / 2 - 5, cy - 5, W / 2 + 5, cy + 5), fill=WHITE + (200,))

    size, bottom = 96, AYAH_BOTTOM
    while True:
        far = ImageFont.truetype(str(shorts.HEADER_FONT if end else shorts.HAFS), size - (24 if end else 0))
        lines = shorts.wrap(dl, ayah, far, W * 0.88, **rtl)
        lh = int(size * (1.75 if size > 66 else 1.62))
        if len(lines) * lh <= bottom - AYAH_TOP:
            break
        if size <= 66 and bottom == AYAH_BOTTOM:   # long ayah: use more sky before shrinking further
            bottom = AYAH_BOTTOM_LONG
            continue
        if size <= 50:
            break
        size -= 4
    if end:
        far = ImageFont.truetype(str(shorts.HEADER_FONT), 66)
        lines, lh = ayah.split("\n"), 104
    y = max(AYAH_TOP - int(size * 0.2), AYAH_TOP + (bottom - AYAH_TOP - len(lines) * lh) // 2 - int(size * 0.25))
    for i, ln in enumerate(lines):
        line(ln, far, y + i * lh)

    sh = sh.filter(ImageFilter.GaussianBlur(9))
    out = Image.alpha_composite(sh, lay)
    out.alpha_composite(lockup())  # same logo | name / handle lockup as the long videos
    a = np.asarray(out, np.float32)
    al = a[..., 3:4] / 255
    return a[..., :3] * al, al


_LOCKUP = None


def lockup(scale=1.3):
    """Channel lockup from the long videos (render.draw_watermark: logo | hairline | name over handle),
    scaled for the vertical frame and centred at CH_Y. Name/handle/logo come from settings + assets."""
    global _LOCKUP
    if _LOCKUP is None:
        import render
        tmp = Image.new("RGBA", (1400, 300), (0, 0, 0, 0))
        render.draw_watermark(tmp, pos=(20, 20))
        box = tmp.getchannel("A").getbbox()
        lk = tmp.crop(box)
        lk = lk.resize((round(lk.width * scale), round(lk.height * scale)), Image.LANCZOS)
        _LOCKUP = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        _LOCKUP.alpha_composite(lk, ((W - lk.width) // 2, CH_Y))
    return _LOCKUP


def sub_layer():
    """Subscribe line under the channel name (bottom third), soft shadow."""
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dl, ds = ImageDraw.Draw(lay), ImageDraw.Draw(sh)
    rtl = dict(direction="rtl", language="ar")
    f = ImageFont.truetype(str(shorts.HEADER_FONT), 44)
    lines = shorts.wrap(dl, SUB_TEXT, f, W * 0.8, **rtl)
    for i, ln in enumerate(lines):
        x = (W - dl.textlength(ln, font=f, **rtl)) / 2
        ds.text((x, SUB_Y + i * 66), ln, font=f, fill=(0, 0, 0, 220), **rtl)
        dl.text((x, SUB_Y + i * 66), ln, font=f, fill=WHITE + (255,), **rtl)
    out = Image.alpha_composite(sh.filter(ImageFilter.GaussianBlur(8)), lay)
    a = np.asarray(out, np.float32)
    al = a[..., 3:4] / 255
    return a[..., :3] * al, al


def mask_mult():
    """Light black mask overall, a little stronger over the text zone, fading out above the Kaaba."""
    y = np.arange(H, dtype=np.float32)[:, None, None] / H
    extra = np.clip((0.50 - y) / 0.20, 0, 1) * 0.22          # top ~40% darker, fades by 50%
    band = np.exp(-((y - 0.735) / 0.075) ** 2) * 0.30          # soft band behind channel name + subscribe line
    return 1.0 - np.clip(0.08 + extra + band, 0, 0.7)


QDC = "https://api.quran.com/api/v4"


def qdc_ayah(rec_id, key):
    """quran.com per-ayah audio + word timings [idx, word_pos, start_ms, end_ms] (same file -> exact sync)."""
    d = json.loads(shorts._get(f"{QDC}/recitations/{rec_id}/by_ayah/{key}?fields=segments"))["audio_files"][0]
    url = d["url"]
    url = url if url.startswith("http") else ("https:" + url if url.startswith("//") else "https://verses.quran.com/" + url)
    return url, d.get("segments") or []


def qdc_check(r):
    """Use quran.com audio only if the configured recitation id really is this reciter."""
    if not r.get("qdc_id"):
        return None
    try:
        recs = json.loads(shorts._get(f"{QDC}/resources/recitations"))["recitations"]
        rec = next(x for x in recs if x["id"] == int(r["qdc_id"]))
        name = (rec.get("reciter_name", "") + " " + str(rec.get("style", ""))).lower()
        if all(k.lower() in name for k in r.get("qdc_match", [])):
            log(f"word timings: quran.com recitation {rec['id']} ({name})")
            return int(r["qdc_id"])
        log(f"qdc id {r['qdc_id']} is '{name}', expected {r.get('qdc_match')} -> no word timings")
    except Exception as e:  # noqa: BLE001
        log(f"quran.com unavailable ({e}) -> no word timings")
    return None


WAQF = set("\u06d6\u06d7\u06d8\u06d9\u06da\u06db\u06dc")


def wrap_waqf(d, words, font, maxw, rtl):
    """Greedy line wrap that prefers to end a line at a pause mark (waqf), so meaning is not cut mid-phrase."""
    lines, cur = [], []
    for w in words:
        if cur and d.textlength(" ".join(cur + [w]), font=font, **rtl) > maxw:
            cut = max((i for i, x in enumerate(cur) if WAQF & set(x)), default=-1)
            if 1 <= cut < len(cur) - 1:  # break after the last waqf in this line
                lines.append(" ".join(cur[:cut + 1]))
                cur = cur[cut + 1:]
            else:
                lines.append(" ".join(cur))
                cur = []
        cur.append(w)
    lines.append(" ".join(cur))
    return lines


def leading_silence(wav, keep=0.12):
    """Seconds of silence at the start (ffmpeg silencedetect), minus a small natural lead-in."""
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(wav), "-af", "silencedetect=noise=-40dB:d=0.15",
                        "-f", "null", "-"], capture_output=True, text=True).stderr
    import re
    m = re.search(r"silence_start: (-?[\d.]+)\s*\n.*?silence_end: ([\d.]+)", r, re.S)
    if not m or float(m.group(1)) > 0.05:
        return 0.0
    return max(0.0, min(float(m.group(2)) - keep, 3.0))


def pages_for(text, segs, offset):
    """Split a long ayah into one-line pages; each page starts exactly when its first word starts.
    Returns [(time, text)] or None when the text does not fit in 2 lines or timings don't match the words."""
    words = text.split(" ")
    probe = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(probe)
    rtl = dict(direction="rtl", language="ar")
    font = ImageFont.truetype(str(shorts.HAFS), PAGE_SIZE)
    if len(shorts.wrap(d, text, ImageFont.truetype(str(shorts.HAFS), 96), W * 0.88, **rtl)) <= 2:
        return None  # short enough: whole ayah on screen
    start = {}
    for sg in segs:
        if len(sg) >= 4:
            start.setdefault(int(sg[1]), sg[2] / 1000)
        elif len(sg) == 3:
            start.setdefault(int(sg[0]), sg[1] / 1000)
    if not start or max(start) != len(words) or any(i not in start for i in range(1, len(words) + 1)):
        log(f"word timings do not match the text ({len(start)} vs {len(words)} words) -> whole ayah")
        return None
    lines = wrap_waqf(d, words, font, W * 0.88, rtl)
    out, wi = [], 1
    for k, ln in enumerate(lines):
        t = max(0.0, offset) if k == 0 else max(0.0, offset + start[wi])
        out.append((max(t, out[-1][0] + 0.2) if out else t, ln))
        wi += len(ln.split(" "))
    return out


def build(r, n, bg_video, effects, work, first=1, last=None):
    s = pipeline.SURAHS[n]
    qid = qdc_check(r)
    folder = None if qid else shorts.find_folder(r)
    items = []  # (audio file, text, word segments)
    last = last or s["verses"]

    def fetch(key, name):
        p = work / name
        if qid:
            url, segs = qdc_ayah(qid, key)
            p.write_bytes(shorts._get(url))
            return p, segs
        p.write_bytes(shorts._get(f"{shorts.EVERYAYAH}{folder}/{name}"))
        return p, []

    if first == 1 and n not in (1, 9) and r.get("add_basmala", True):
        p, _ = fetch("1:1", "001001.mp3")
        items.append((p, shorts.AR["1:1"].rsplit("\xa0", 1)[0], []))
    for a in range(first, last + 1):
        p, segs = fetch(f"{n}:{a}", f"{n:03d}{a:03d}.mp3")
        items.append((p, shorts.AR[f"{n}:{a}"], segs))

    wavs, pages, t = [], [], 0.0
    for i, (p, text, segs) in enumerate(items):
        w = work / f"a{i:03d}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(p), "-ar", "44100", "-ac", "2", str(w)], check=True)
        lead = 0.0
        if i == 0:  # hook: no silent first second -> cut leading silence, shift this ayah's word timings equally
            lead = leading_silence(w)
            if lead > 0:
                w2 = work / "a000_trim.wav"
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{lead:.3f}", "-i", str(w), str(w2)], check=True)
                w = w2
                log(f"leading silence cut: {lead:.2f}s")
        pg = pages_for(text, segs, t - lead) if segs else None
        pages += pg or [(t, text)]
        t += shorts.duration(w)
        wavs.append(w)
    total = t
    (work / "list.txt").write_text("".join(f"file '{w}'\n" for w in wavs))
    audio = work / "audio.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
                    "-af", "loudnorm=I=-14:TP=-1.0:LRA=11", "-c:a", "aac", "-b:a", "192k", str(audio)], check=True)
    cues = [c for c, _ in pages]
    log("cues: " + ", ".join(f"{c:.2f}" for c in cues) + f" | total {total:.2f}s")

    layers = [text_layer(f"الشيخ {r['name_ar']}", f"سورة {s['ar']}", txt) for _, txt in pages]
    sub = sub_layer()
    sub_from = max(0.0, total - SUB_SECONDS)
    mm = mask_mult()
    fx.W, fx.H = W, H  # particle module globals -> vertical canvas
    nf_loop = FPS * 30
    parts = [fx._Particles(e, np.random.default_rng(11), nf_loop, 1.0) for e in effects
             if e in ("rain", "snow", "leaves", "petals", "dust", "fireflies", "bokeh")]

    n_frames = int(total * FPS) + 1
    src = subprocess.Popen(["ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", str(bg_video), "-t", f"{total + 1:.3f}",
                            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},"
                                   f"scale=w='trunc({W}*(1+{ZOOM}*t/{total + 1:.3f})/2)*2':h=-2:eval=frame,"
                                   f"crop={W}:{H},eq=contrast=1.06:saturation=1.15",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    out = work / f"short_{n:03d}.mp4"
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                            "-r", str(FPS), "-i", "-", "-i", str(audio), "-map", "0:v", "-map", "1:a",
                            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                            "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}",
                            "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
    fsz = W * H * 3
    last = None
    thumb_at = int((cues[min(1, len(cues) - 1)] + 0.8) * FPS)
    for f in range(n_frames):
        buf = src.stdout.read(fsz)
        if len(buf) < fsz:
            buf = last
        last = buf
        fr = np.frombuffer(buf, np.uint8).reshape(H, W, 3).astype(np.float32) * mm
        if parts:
            lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            for p in parts:
                p.draw(lay, f % nf_loop)
            la = np.asarray(lay.filter(ImageFilter.GaussianBlur(0.7)), np.float32)
            a = la[..., 3:4] / 255
            fr = fr * (1 - a) + la[..., :3] * a
        tt = f / FPS
        k = max(i for i, c in enumerate(cues) if c <= tt)
        rgb, al = layers[k]
        if k > 0 and tt - cues[k] < XFADE:
            x = (tt - cues[k]) / XFADE
            rgb0, al0 = layers[k - 1]
            rgb, al = rgb0 * (1 - x) + rgb * x, al0 * (1 - x) + al * x
        fr = fr * (1 - al) + rgb
        if tt >= sub_from:
            k2 = min(1.0, (tt - sub_from) / 0.5)
            fr = fr * (1 - sub[1] * k2) + sub[0] * k2
        frame = np.clip(fr, 0, 255).astype(np.uint8)
        if f == thumb_at:
            Image.fromarray(frame).save(work / "thumb.jpg", quality=90)
        enc.stdin.write(frame.tobytes())
    enc.stdin.close()
    src.kill()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg encode failed")
    return out, total, cues


def long_links(r, n):
    """Link to the full-surah long video by the same reciter (if public), else the reciter's playlist."""
    try:
        rs = pipeline.load(pipeline.STATE, {}).get("reciters", {}).get(r["id"], {})
        v = rs.get("surahs", {}).get(str(n), {})
        pub = v.get("publish_at") or v.get("at") or ""
        s_ = pipeline.SURAHS[n]
        out = ""
        if v.get("video_id") and v.get("status") == "uploaded" and pub <= pipeline.now() and \
                v["video_id"] not in pipeline.shorts_ids():
            out += f"🎧 سورة {s_['ar']} كاملة بصوت الشيخ {r['name_ar']}:\nhttps://youtu.be/{v['video_id']}\n\n"
        if rs.get("playlist_id"):
            out += f"📖 تلاوات الشيخ {r['name_ar']} للقرآن الكريم:\nhttps://www.youtube.com/playlist?list={rs['playlist_id']}\n\n"
        return out
    except Exception as e:  # noqa: BLE001
        log(f"long links skipped: {e}")
        return ""


def update_stats(yt):
    """Views / likes of every published Short -> state/shorts.json (1 API unit per 50 videos)."""
    st = pipeline.load(OUT_STATE, {"published": []})
    pub = [x for x in st["published"] if x.get("video_id")]
    for i in range(0, len(pub), 50):
        chunk = pub[i:i + 50]
        resp = yt.videos().list(part="statistics", id=",".join(x["video_id"] for x in chunk)).execute()
        by = {it["id"]: it.get("statistics", {}) for it in resp.get("items", [])}
        for x in chunk:
            sx = by.get(x["video_id"], {})
            x["views"], x["likes"] = int(sx.get("viewCount", 0)), int(sx.get("likeCount", 0))
    st["stats_at"] = pipeline.now()
    pipeline.save(OUT_STATE, st)
    pipeline.commit("shorts stats")


def metadata(r, n, names, first=1, last=None, pname=None):
    s = pipeline.SURAHS[n]
    last = last or s["verses"]
    part = (first, last) != (1, s["verses"])
    en_full = f"{s['en']} ({s['meaning']})"
    es, fr = names.get("es", s["en"]), names.get("fr", s["en"])
    ar_ = f"{first}" if first == last else f"{first}-{last}"
    rng = f" ({ar_})" if part else ""
    if pname:  # famous passage, e.g. آية الكرسي
        title = f"{pname['ar']} | {r['name_ar']} | {pname['en']} – {r['name_en']}"
    else:
        title = f"سورة {s['ar']}{rng} | {r['name_ar']} | Surah {s['en']} – {r['name_en']}"
    # channel name before #shorts, only when the whole title still fits in 100 characters
    title = f"{title} | {CHANNEL_AR} #shorts" if len(title) + len(CHANNEL_AR) + 12 <= 100 else f"{title} #shorts"
    ayat = " ".join(f"{shorts.AR[f'{n}:{a}'].rsplit(chr(160), 1)[0]} ﴿{a}﴾" for a in range(first, last + 1))
    tag_ar = s["ar"].replace(" ", "_")
    tag_en = s["en"].replace("-", "").replace(" ", "")
    rec_ar = r["name_ar"].replace(" ", "_")
    rec_en = r["name_en"].replace("-", "").replace(" ", "")
    desc = (
        (f"{pname['ar']} – " if pname else "") +
        (f"سورة {s['ar']} {'الآية' if first == last else 'الآيات'} {ar_}" if part else f"سورة {s['ar']} كاملة") +
        f" بصوت الشيخ {r['name_ar']}{(' – ' + r['bio_ar']) if r.get('bio_ar') else ''}\n"
        f"{(pname['en'] + ' – ') if pname else ''}Surah {en_full}{(f' {ar_}' if part else '')} – "
        f"{'recitation' if part else 'full recitation'} by Sheikh {r['name_en']}\n"
        f"Sura {es}{(f' {ar_}' if part else '')} – recitación del jeque {r['name_en']}\n"
        f"Sourate {fr}{(f' {ar_}' if part else '')} – récitation par Cheikh {r['name_en']}\n\n"
        f"{ayat}\n\n"
        f"{long_links(r, n)}"
        f"🔔 اشترك في «{CHANNEL_AR}» — تلاوات القرآن الكريم بأصوات جميع القرّاء:\nhttps://www.youtube.com/{CHANNEL}?sub_confirmation=1\n\n"
        f"📺 القناة: https://www.youtube.com/{CHANNEL}\n\n"
        f"#سورة_{tag_ar} #{rec_ar} #القرآن_الكريم #القرآن_الصوتي #{tag_en} #{rec_en} #Quran #Shorts"
    )
    tags = [f"سورة {s['ar']}", s["ar"], r["name_ar"], "القرآن الكريم", "تلاوة خاشعة", f"Surah {s['en']}",
            s["en"], r["name_en"], "Quran", "Quran recitation", f"Sura {es}", f"Sourate {fr}", "Coran", "Corán",
            "Shorts"]
    return title, desc, tags


def item_key(item):
    rng = f":{item['first']}-{item['last']}" if item.get("first") else ""
    return f"{item['reciter']}:{item['surah']}{rng}:{item.get('rev', 1)}"


def reciter(rid):
    """Long-video reciters (config/reciters.json) or Shorts-only reciters (config/short_publish.json -> reciters)."""
    for x in pipeline.load(pipeline.CONFIG, []):
        if x["id"] == rid:
            return x
    extra = json.loads(CFG.read_text(encoding="utf-8")).get("reciters", {})
    return {"id": rid, **extra[rid]}


def next_background(st):
    """User-picked library first (config/bg_library.json), each clip once before any repeats; Pixabay after."""
    lib = pipeline.load(ROOT / "config" / "bg_library.json", {}).get("clips", [])
    if not lib:
        return "stock:nature"
    used = [x.get("bg_spec") for x in st.get("published", [])]
    return min(lib, key=lambda c: (used.count(c["spec"]), lib.index(c)))["spec"]


def plan(st, q):
    """Unpublished queue items in order, each with its background assigned (library rotation)."""
    lib = [c["spec"] for c in pipeline.load(ROOT / "config" / "bg_library.json", {}).get("clips", [])] or ["stock:nature"]
    counts = {c: 0 for c in lib}
    for x in st.get("published", []):
        if x.get("bg_spec") in counts:
            counts[x["bg_spec"]] += 1
    skip = {x["key"] for x in st.get("published", []) if x.get("video_id")} | set(st.get("too_long_keys", []))
    out = []
    cat_of = {c["spec"]: c.get("cat", "") for c in pipeline.load(ROOT / "config" / "bg_library.json", {}).get("clips", [])}
    perf = {}
    for x in st.get("published", []):
        if x.get("video_id") and x.get("bg_spec") in cat_of and x.get("views") is not None:
            perf.setdefault(cat_of[x["bg_spec"]], []).append(x["views"])
    avg = {k: sum(v) / len(v) for k, v in perf.items()}
    for item in q:
        if item.get("publish") is False or item_key(item) in skip:
            continue
        it = dict(item)
        if "background" not in it:
            it["background"] = min(lib, key=lambda c: (counts[c], -avg.get(cat_of.get(c), 0), lib.index(c)))
            counts[it["background"]] += 1
        it.setdefault("effects", ["snow"] if it["background"].startswith("assets/") else [])
        out.append(it)
    return out


def write_next(q):
    """Short summary of what comes next, for the dashboard (state/shorts.json -> next)."""
    st = pipeline.load(OUT_STATE, {"published": []})
    lib = {c["spec"]: c.get("cat", "") for c in pipeline.load(ROOT / "config" / "bg_library.json", {}).get("clips", [])}
    nxt = []
    for it in plan(st, q)[:8]:
        s_ = pipeline.SURAHS[int(it["surah"])]
        label = it["name"]["ar"] if it.get("name") else f"سورة {s_['ar']}"
        rng = (f"{s_['ar']} {it['first']}" + (f"-{it['last']}" if it['last'] != it['first'] else "")) if it.get("first") else ""
        nxt.append({"label": label, "range": rng, "reciter": reciter(it["reciter"])["name_ar"],
                    "bg": lib.get(it["background"], it["background"].split(":")[-1])})
    st["next"] = nxt
    st["next_after"] = "ثم السور القصيرة كاملة (من الناس صعوداً) بصوت " + reciter(shorts_cfg()["reciter"])["name_ar"]
    st["next_at"] = pipeline.now()
    pipeline.save(OUT_STATE, st)
    pipeline.commit("shorts: next list")


def publish_one(item, yt_holder, render_only=False):
    import bg_source
    import youtube
    rid, n, rev = item["reciter"], int(item["surah"]), item.get("rev", 1)
    first, last = int(item.get("first", 1)), item.get("last")
    key = item_key(item)
    st = pipeline.load(OUT_STATE, {"published": []})
    if any(x["key"] == key and x.get("video_id") for x in st["published"]):
        return 0
    r = reciter(rid)
    keep = ROOT / "previews" / f"short_pub_{key.replace(':', '_')}.mp4"
    info_p = keep.with_suffix(".json")
    work = Path(tempfile.mkdtemp())
    if keep.exists():
        out, total, cues = keep, None, None
        info = json.loads(info_p.read_text()) if info_p.exists() else None
        log(f"{key}: reusing rendered file")
    else:
        used = {x.get("bg", {}).get("id") for x in st["published"] if x.get("bg")}
        try:
            bg, info = bg_source.resolve(item.get("background", "stock:nature"), used)
        except RuntimeError as e:
            log(f"{key}: skipped ({e})")
            return 2
        out, total, cues = build(r, n, bg, item.get("effects", []), work, first, last)
        if item.get("max_seconds") and total > float(item["max_seconds"]):
            log(f"{key}: {total:.0f}s > {item['max_seconds']}s, not a Short (needs meaning-based cutting)")
            st = pipeline.load(OUT_STATE, {"published": []})
            if item.get("first"):
                st.setdefault("too_long_keys", []).append(key)
            else:
                st.setdefault("too_long", {}).setdefault(rid, []).append(n)
            pipeline.save(OUT_STATE, st)
            pipeline.commit(f"short too long {key}")
            return 4
        keep.parent.mkdir(exist_ok=True)
        keep.write_bytes(out.read_bytes())
        if info:
            info_p.write_text(json.dumps(info, ensure_ascii=False))
        if (work / "thumb.jpg").exists():
            keep.with_suffix(".jpg").write_bytes((work / "thumb.jpg").read_bytes())
        if "--render-only" in sys.argv and "--auto" not in sys.argv:  # manual preview (short-render) only
            subprocess.run(["git", "add", "-f", str(keep), str(keep.with_suffix(".jpg"))], cwd=ROOT)
            pipeline.commit(f"short preview {key}")
    if render_only or item.get("publish") is False:
        return 0
    title, desc, tags = metadata(r, n, item.get("names", {}), first, last, item.get("name"))
    if info and info.get("credit"):
        desc += f"\n\nVideo: {info['credit']}"
    log(title)
    if "yt" not in yt_holder:
        yt_holder["yt"] = youtube.client()
    pipeline._git("pull", "-q", "--rebase", "-X", "theirs")  # another run may have just published it
    if any(x["key"] == key and x.get("video_id") for x in pipeline.load(OUT_STATE, {"published": []})["published"]):
        log(f"{key}: published by another run")
        return 0
    deadline = time.time() + float(item.get("wait_hours", 5)) * 3600
    while True:
        try:
            resp = youtube.upload(yt_holder["yt"], out, title, desc, tags, item.get("privacy", "public"))
            break
        except youtube.QuotaExceeded:
            if time.time() > deadline:
                log("YouTube daily limit still reached -> re-dispatch")
                return 3
            if float(item.get("wait_hours", 5)) <= 0:
                log("YouTube daily limit reached; next slot will retry")
                return 3
            log("YouTube daily limit reached; retry in 20 min")
            time.sleep(1200)
    st = pipeline.load(OUT_STATE, {"published": []})
    st["published"].insert(0, {"key": key, "reciter": rid, "surah": n, "video_id": resp["id"],
                               "privacy": item.get("privacy", "public"), "at": pipeline.now(), "bg": info,
                               "bg_spec": item.get("background"), "first": first, "last": last,
                               "seconds": round(total, 2) if total else None,
                               "cues": [round(c, 2) for c in cues] if cues else None})
    pipeline.save(OUT_STATE, st)
    for f in (keep, keep.with_suffix(".jpg"), keep.with_suffix(".json")):  # free repo space once published
        if f.exists():
            subprocess.run(["git", "rm", "-q", "--cached", "--ignore-unmatch", str(f)], cwd=ROOT)
    pipeline.commit(f"short published {key}")
    log(f"SHORT PUBLISHED https://youtube.com/shorts/{resp['id']}")
    try:
        write_next(json.loads(CFG.read_text(encoding="utf-8")).get("queue", []))
    except Exception as e:  # noqa: BLE001
        log(f"next list skipped: {e}")
    return 0


def shorts_cfg():
    return {"daily": 4, "reciter": "yasser-aldosari", "max_seconds": 180,
            "backgrounds": ["stock:rain_forest", "stock:sea_sunset", "stock:clouds",
                            "stock:nature", "stock:rain_mountains", "stock:sea_sunrise", "stock:rain_plains",
                            "stock:rain_city"],
            **pipeline.load(pipeline.SETTINGS, {}).get("shorts", {})}


def published_24h(st):
    cut = time.time() - 86400
    import datetime as dt
    return sum(1 for x in st.get("published", []) if x.get("video_id") and
               dt.datetime.fromisoformat(x["at"].replace("Z", "+00:00")).timestamp() > cut)


def long_videos_owed():
    """True while today's long-video quota (settings.daily_count, rolling 24h) is not yet published and surahs
    remain: the channel's upload limit is shared, so Shorts must not use it first."""
    import datetime as dt
    try:
        st = pipeline.load(pipeline.STATE, {"reciters": {}})
        daily = int(pipeline.load(pipeline.SETTINGS, {}).get("daily_count", 0))
        cut = time.time() - 86400
        sids = pipeline.shorts_ids()
        done = sum(1 for rs in st.get("reciters", {}).values() for e in rs.get("surahs", {}).values()
                   if e.get("video_id") and e.get("at") and e["video_id"] not in sids and
                   dt.datetime.fromisoformat(e["at"].replace("Z", "+00:00")).timestamp() > cut)
        cfg = pipeline.load(pipeline.CONFIG, [])
        left = any(r.get("status") == "approved" and pipeline.remaining(r, st) for r in cfg)
        return left and done < daily
    except Exception as e:  # noqa: BLE001  (never block Shorts over a read error)
        log(f"long-video check skipped: {e}")
        return False


def auto(render_only=False):
    """One Short per call (4 slots/day): manual queue first, then the next whole surah that fits max_seconds."""
    if not render_only:
        try:
            import youtube
            update_stats(youtube.client())
        except Exception as e:  # noqa: BLE001
            log(f"stats skipped: {e}")
    sc = shorts_cfg()
    st = pipeline.load(OUT_STATE, {"published": []})
    if published_24h(st) >= int(sc["daily"]):
        log(f"daily Shorts quota reached ({sc['daily']})")
        return 0
    if long_videos_owed():
        log("reciters' long videos for today are not all published yet: Shorts wait (recitations first)")
        return 0
    yt = {}
    q = json.loads(CFG.read_text(encoding="utf-8")).get("queue", []) if CFG.exists() else []
    write_next(q)
    for it in plan(st, q):
        code = publish_one({"max_seconds": sc["max_seconds"], **it, "wait_hours": 0}, yt, render_only)
        if code != 4:
            return code
    rid = sc["reciter"]
    used = {x["surah"] for x in st["published"] if x.get("reciter") == rid and not x.get("first")} | set(st.get("too_long", {}).get(rid, []))
    used |= {int(x["surah"]) for x in q if x.get("reciter") == rid and not x.get("first")}
    for n in [k for k in range(114, 0, -1) if k not in used][:3]:  # try up to 3 surahs per run
        item = {"reciter": rid, "surah": n, "rev": 1, "background": next_background(st),
                "privacy": "public", "wait_hours": 0, "max_seconds": sc["max_seconds"]}
        item["effects"] = ["snow"] if item["background"].startswith("assets/") else []
        code = publish_one(item, yt, render_only)
        if code != 4:  # 4 = too long for a Short -> next surah
            return code
    return 0


def main():
    """config/short_publish.json = {"queue": [item, ...]}; publishes every unpublished item in order."""
    if "--auto" in sys.argv:  # with --render-only: prepare the next Short (runs 50 min before its slot)
        return auto(render_only="--render-only" in sys.argv)
    cfg = json.loads(CFG.read_text(encoding="utf-8"))
    queue = cfg.get("queue", [cfg])
    yt = {}
    if "--render-only" in sys.argv:  # preview the next 2 planned Shorts
        for it in plan(pipeline.load(OUT_STATE, {"published": []}), queue)[:2]:
            publish_one(it, yt, render_only=True)
        write_next(queue)
        return 0
    if not wait_for_khatma():
        return 3  # workflow re-dispatches itself later
    for item in queue:
        if publish_one(item, yt) == 3:
            return 3
    return 0


def wait_for_khatma(hours=5):
    """Queued Shorts wait while today's full-surah videos of the khatma are still owed (they share YouTube's limit)."""
    end = time.time() + hours * 3600
    while long_videos_owed():
        if time.time() > end:
            log("khatma videos still pending: Shorts postponed")
            return False
        log("khatma videos for today not published yet: Shorts wait 20 min")
        time.sleep(1200)
        pipeline._git("pull", "-q", "--rebase", "-X", "theirs")
    return True


if __name__ == "__main__":
    sys.exit(main())
