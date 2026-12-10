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
CHANNEL = _CH.get("handle", "@AlQuranKamel")             # change in config/settings.json -> channel
CHANNEL_AR = _CH.get("name_ar", "قناة القرآن الكريم كاملاً")
WM_FONT = ROOT / "assets" / "wm.ttf"
END_TEXT = "اشترك في القناة\nواستمع إلى القرآن كاملاً\nلجميع القرّاء"
END_SECONDS = 3.5
CH_Y = 1330  # channel name: bottom third, centred
log = shorts.log

# text zone: top third, above the Kaaba
HEAD_Y, AYAH_TOP, AYAH_BOTTOM = 175, 390, 760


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

    size = 96
    while True:
        far = ImageFont.truetype(str(shorts.HEADER_FONT if end else shorts.HAFS), size - (24 if end else 0))
        lines = shorts.wrap(dl, ayah, far, W * 0.86, **rtl)
        lh = int(size * 1.75)
        if len(lines) * lh <= AYAH_BOTTOM - AYAH_TOP or size <= 52:
            break
        size -= 6
    if end:
        far = ImageFont.truetype(str(shorts.HEADER_FONT), 66)
        lines, lh = ayah.split("\n"), 104
    y = AYAH_TOP + (AYAH_BOTTOM - AYAH_TOP - len(lines) * lh) // 2 - int(size * 0.25)
    for i, ln in enumerate(lines):
        line(ln, far, y + i * lh)

    fw1 = ImageFont.truetype(str(WM_FONT), 46)
    fw2 = ImageFont.truetype(str(WM_FONT), 36)
    line(CHANNEL_AR, fw1, CH_Y, 235)
    x = (W - dl.textlength(CHANNEL, font=fw2)) / 2
    ds.text((x, CH_Y + 62), CHANNEL, font=fw2, fill=(0, 0, 0, 200))
    dl.text((x, CH_Y + 62), CHANNEL, font=fw2, fill=WHITE + (215,))

    sh = sh.filter(ImageFilter.GaussianBlur(9))
    out = Image.alpha_composite(sh, lay)
    a = np.asarray(out, np.float32)
    al = a[..., 3:4] / 255
    return a[..., :3] * al, al


def mask_mult():
    """Light black mask overall, a little stronger over the text zone, fading out above the Kaaba."""
    y = np.arange(H, dtype=np.float32)[:, None, None] / H
    extra = np.clip((0.50 - y) / 0.20, 0, 1) * 0.22          # top ~40% darker, fades by 50%
    return 1.0 - (0.18 + extra)


def build(r, n, bg_video, effects, work):
    s = pipeline.SURAHS[n]
    folder = shorts.find_folder(r)
    items = []
    if n not in (1, 9) and r.get("add_basmala", True):
        p = work / "001001.mp3"
        p.write_bytes(shorts._get(f"{shorts.EVERYAYAH}{folder}/001001.mp3"))
        items.append((p, shorts.AR["1:1"].rsplit("\xa0", 1)[0]))
    for a in range(1, s["verses"] + 1):
        name = f"{n:03d}{a:03d}.mp3"
        p = work / name
        p.write_bytes(shorts._get(f"{shorts.EVERYAYAH}{folder}/{name}"))
        items.append((p, shorts.AR[f"{n}:{a}"]))

    wavs, cues, t = [], [], 0.0
    for i, (p, _) in enumerate(items):
        w = work / f"a{i:03d}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(p), "-ar", "44100", "-ac", "2", str(w)], check=True)
        cues.append(t)
        t += shorts.duration(w)
        wavs.append(w)
    total = t
    (work / "list.txt").write_text("".join(f"file '{w}'\n" for w in wavs))
    audio = work / "audio.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
                    "-af", "loudnorm=I=-14:TP=-1.0:LRA=11", "-c:a", "aac", "-b:a", "192k", str(audio)], check=True)
    log("cues: " + ", ".join(f"{c:.2f}" for c in cues) + f" | total {total:.2f}s")

    layers = [text_layer(f"الشيخ {r['name_ar']}", f"سورة {s['ar']}", ar) for _, ar in items]
    layers.append(text_layer(f"الشيخ {r['name_ar']}", f"سورة {s['ar']}", END_TEXT, end=True))
    cues.append(total)
    total += END_SECONDS
    mm = mask_mult()
    fx.W, fx.H = W, H  # particle module globals -> vertical canvas
    nf_loop = FPS * 30
    parts = [fx._Particles(e, np.random.default_rng(11), nf_loop, 1.0) for e in effects
             if e in ("rain", "snow", "leaves", "petals", "dust", "fireflies", "bokeh")]

    n_frames = int(total * FPS) + 1
    src = subprocess.Popen(["ffmpeg", "-v", "error", "-stream_loop", "-1", "-i", str(bg_video), "-t", f"{total + 1:.3f}",
                            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS}",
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
        frame = np.clip(fr, 0, 255).astype(np.uint8)
        if f == thumb_at:
            Image.fromarray(frame).save(work / "thumb.jpg", quality=90)
        enc.stdin.write(frame.tobytes())
    enc.stdin.close()
    src.kill()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg encode failed")
    return out, total, cues


def metadata(r, n, names):
    s = pipeline.SURAHS[n]
    en_full = f"{s['en']} ({s['meaning']})"
    es, fr = names.get("es", s["en"]), names.get("fr", s["en"])
    title = f"سورة {s['ar']} | ياسر الدوسري | Surah {s['en']} – {r['name_en']} #shorts" \
        if r["id"] == "yasser-aldosari" else \
        f"سورة {s['ar']} | {r['name_ar']} | Surah {s['en']} – {r['name_en']} #shorts"
    ayat = " ".join(f"{shorts.AR[f'{n}:{a}'].rsplit(chr(160), 1)[0]} ﴿{a}﴾" for a in range(1, s["verses"] + 1))
    tag_ar = s["ar"].replace(" ", "_")
    tag_en = s["en"].replace("-", "").replace(" ", "")
    rec_ar = r["name_ar"].replace(" ", "_")
    rec_en = r["name_en"].replace("-", "").replace(" ", "")
    desc = (
        f"سورة {s['ar']} كاملة بصوت الشيخ {r['name_ar']} – {r.get('bio_ar', '')}\n"
        f"Surah {en_full} – full recitation by Sheikh {r['name_en']}\n"
        f"Sura {es} – recitación completa del jeque {r['name_en']}\n"
        f"Sourate {fr} – récitation complète par Cheikh {r['name_en']}\n\n"
        f"{ayat}\n\n"
        f"🔔 اشترك ليصلك القرآن كاملاً بأصوات كبار القرّاء:\nhttps://www.youtube.com/{CHANNEL}?sub_confirmation=1\n\n"
        f"#سورة_{tag_ar} #{rec_ar} #القرآن_الكريم #{tag_en} #{rec_en} #Quran #Shorts"
    )
    tags = [f"سورة {s['ar']}", s["ar"], r["name_ar"], "القرآن الكريم", "تلاوة خاشعة", f"Surah {s['en']}",
            s["en"], r["name_en"], "Quran", "Quran recitation", f"Sura {es}", f"Sourate {fr}", "Coran", "Corán",
            "Shorts"]
    return title, desc, tags


def publish_one(item, yt_holder, render_only=False):
    import bg_source
    import youtube
    rid, n, rev = item["reciter"], int(item["surah"]), item.get("rev", 1)
    key = f"{rid}:{n}:{rev}"
    st = pipeline.load(OUT_STATE, {"published": []})
    if any(x["key"] == key and x.get("video_id") for x in st["published"]):
        return 0
    r = next(x for x in pipeline.load(pipeline.CONFIG, []) if x["id"] == rid)
    keep = ROOT / "previews" / f"short_pub_{rid}_{n:03d}_r{rev}.mp4"
    info_p = keep.with_suffix(".json")
    work = Path(tempfile.mkdtemp())
    if keep.exists():
        out, total, cues = keep, None, None
        info = json.loads(info_p.read_text()) if info_p.exists() else None
        log(f"{key}: reusing rendered file")
    else:
        used = {x.get("bg", {}).get("id") for x in st["published"] if x.get("bg")}
        try:
            bg, info = bg_source.resolve(item.get("background", "assets/shorts/kaaba_night.mp4"), used)
        except RuntimeError as e:
            log(f"{key}: skipped ({e})")
            return 2
        out, total, cues = build(r, n, bg, item.get("effects", []), work)
        if item.get("max_seconds") and cues[-1] > float(item["max_seconds"]):
            log(f"{key}: {cues[-1]:.0f}s > {item['max_seconds']}s, not a Short (needs meaning-based cutting)")
            st = pipeline.load(OUT_STATE, {"published": []})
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
        subprocess.run(["git", "add", "-f", "previews"], cwd=ROOT)
        pipeline.commit(f"short render {key}")  # commits staged previews + state, then pushes
    if render_only or item.get("publish") is False:
        return 0
    title, desc, tags = metadata(r, n, item.get("names", {}))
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
                               "seconds": round(total, 2) if total else None,
                               "cues": [round(c, 2) for c in cues] if cues else None})
    pipeline.save(OUT_STATE, st)
    pipeline.commit(f"short published {key}")
    log(f"SHORT PUBLISHED https://youtube.com/shorts/{resp['id']}")
    return 0


def shorts_cfg():
    return {"daily": 4, "reciter": "yasser-aldosari", "max_seconds": 180,
            "backgrounds": ["assets/shorts/kaaba_night.mp4", "stock:rain_forest", "stock:sea_sunset", "stock:clouds",
                            "stock:nature", "stock:rain_mountains", "stock:sea_sunrise", "stock:rain_plains",
                            "stock:rain_city"],
            **pipeline.load(pipeline.SETTINGS, {}).get("shorts", {})}


def published_24h(st):
    cut = time.time() - 86400
    import datetime as dt
    return sum(1 for x in st.get("published", []) if x.get("video_id") and
               dt.datetime.fromisoformat(x["at"].replace("Z", "+00:00")).timestamp() > cut)


def auto():
    """One Short per call (4 slots/day): manual queue first, then the next whole surah that fits max_seconds."""
    sc = shorts_cfg()
    st = pipeline.load(OUT_STATE, {"published": []})
    if published_24h(st) >= int(sc["daily"]):
        log(f"daily Shorts quota reached ({sc['daily']})")
        return 0
    yt = {}
    q = json.loads(CFG.read_text(encoding="utf-8")).get("queue", []) if CFG.exists() else []
    done = {x["key"] for x in st["published"] if x.get("video_id")}
    for item in q:
        if item.get("publish") is not False and f"{item['reciter']}:{item['surah']}:{item.get('rev', 1)}" not in done:
            return publish_one({**item, "wait_hours": 0}, yt)
    rid = sc["reciter"]
    used = {x["surah"] for x in st["published"] if x.get("reciter") == rid} | set(st.get("too_long", {}).get(rid, []))
    used |= {int(x["surah"]) for x in q if x.get("reciter") == rid}
    bgs = sc["backgrounds"]
    for n in [k for k in range(114, 0, -1) if k not in used][:3]:  # try up to 3 surahs per run
        item = {"reciter": rid, "surah": n, "rev": 1, "background": bgs[len(st["published"]) % len(bgs)],
                "privacy": "public", "wait_hours": 0, "max_seconds": sc["max_seconds"]}
        item["effects"] = ["snow"] if item["background"].startswith("assets/") else []
        code = publish_one(item, yt)
        if code != 4:  # 4 = too long for a Short -> next surah
            return code
    return 0


def main():
    """config/short_publish.json = {"queue": [item, ...]}; publishes every unpublished item in order."""
    if "--auto" in sys.argv:
        return auto()
    cfg = json.loads(CFG.read_text(encoding="utf-8"))
    queue = cfg.get("queue", [cfg])
    yt = {}
    for item in queue:  # render everything first, so a waiting upload never delays a render
        publish_one(item, yt, render_only=True)
    if "--render-only" in sys.argv:
        return 0
    for item in queue:
        if publish_one(item, yt) == 3:
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
