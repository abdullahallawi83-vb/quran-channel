"""Quran channel pipeline.

Modes:
  daily   publish the next N surahs across approved reciters (N = settings.daily_count)
  single  publish one surah for one reciter (--reciter, --surah)
  test    rights check: upload the reciter's whole mushaf as 1-3 PRIVATE long videos
  stats   refresh views/likes and video status for everything uploaded
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render  # noqa: E402
import fx  # noqa: E402
from PIL import Image  # noqa: E402
import youtube  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "reciters.json"
SETTINGS = ROOT / "config" / "settings.json"
STATE = ROOT / "state" / "state.json"
CH = render.channel_cfg()  # channel name / handle from config/settings.json -> channel
STATS = ROOT / "state" / "stats.json"
SURAHS = {s["n"]: s for s in json.loads((ROOT / "data" / "surahs.json").read_text(encoding="utf-8"))}
MAX_ATTEMPTS = 3
TEST_PART_SECONDS = 11 * 3600  # YouTube max is 12h; keep margin
RELEASE_LIMIT = 2 * 1024 ** 3 - 50 * 1024 ** 2
BASMALA_DIR = Path(tempfile.mkdtemp(prefix="basmala-")) / "w"
BASMALA_DIR.mkdir(parents=True, exist_ok=True)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def log(msg):
    print(f"[{now()}] {msg}", flush=True)


def _git(*args, timeout=120):
    env = {**os.environ, "GIT_EDITOR": "true", "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(["git", *args], cwd=ROOT, env=env, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 1


def commit(msg):
    """Persist state after every step so a crash can never cause a duplicate upload. Never blocks."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    _git("add", "state", "config")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        return
    _git("commit", "-q", "-m", msg)
    for _ in range(5):
        if _git("push", "-q") == 0:
            return
        if _git("pull", "-q", "--rebase", "-X", "theirs") != 0:
            _git("rebase", "--abort")
            _git("pull", "-q", "--no-rebase", "-X", "ours", "--no-edit")
        time.sleep(3)
    log("WARNING: could not push state (will retry on next step)")


def progress(state, text):
    """Live status shown on the dashboard ("what is the system doing now")."""
    state["now"] = {"at": now(), "text": text} if text else None
    save(STATE, state)
    commit("status: " + (text or "idle"))


LIMIT_MARK = "حد الرفع"


RUN_NOTES = []


def note(msg):
    RUN_NOTES.append(msg)
    log("NOTE " + msg)


def record_run(start, mode, error=None):
    """Store this run's real outcome (what was published, what failed and why) for the dashboard."""
    st = load(STATE, {"reciters": {}})
    pub, failed = [], []
    for rid, rs in st.get("reciters", {}).items():
        for n, e in rs.get("surahs", {}).items():
            if (e.get("at") or "") < start:
                continue
            if e.get("status") == "uploaded" and e.get("video_id") and not e.get("synced"):
                pub.append({"r": rid, "n": int(n), "v": e["video_id"]})
            elif e.get("status") in ("error", "missing"):
                failed.append({"r": rid, "n": int(n), "why": e.get("error") or e.get("status")})
    alerts = [a["msg"] for a in st.get("alerts", []) if a.get("at", "") >= start]
    limit = any(LIMIT_MARK in a for a in alerts)
    rec = {"at": now(), "start": start, "mode": mode, "published": len(pub), "items": pub, "failed": failed,
           "notes": RUN_NOTES + alerts, "error": error,
           "stopped": ("limit" if not pub else "limit_partial") if limit else None}
    if mode in ("daily", "single"):
        st["last_run"] = rec
    rid = os.environ.get("GITHUB_RUN_ID")
    if rid:
        runs = st.setdefault("runs", {})
        runs[rid] = rec
        for k in sorted(runs, key=lambda k: runs[k]["at"])[:-40]:
            runs.pop(k)
    save(STATE, st)
    commit(f"run result: {len(pub)} published" + (" (YouTube daily limit)" if limit else ""))


def alert(state, msg):
    state.setdefault("alerts", []).insert(0, {"at": now(), "msg": msg})
    state["alerts"] = state["alerts"][:30]
    log("ALERT " + msg)


# ---------------------------------------------------------------- sources
def archive_files(archive_id):
    """Map surah number -> download URL from an archive.org item (any naming like 001.mp3, 001-Al-Fatihah.mp3)."""
    with urllib.request.urlopen(f"https://archive.org/metadata/{urllib.parse.quote(archive_id)}", timeout=60) as r:
        meta = json.load(r)
    found = {}
    for f in meta.get("files", []):
        name = f.get("name", "")
        if not name.lower().endswith(".mp3"):
            continue
        m = re.match(r"^(\d{3})(?!\d)", Path(name).name)
        if not m:
            continue
        n = int(m.group(1))
        if 1 <= n <= 114 and (n not in found or f.get("source") == "original"):
            found[n] = f"https://archive.org/download/{urllib.parse.quote(archive_id)}/{urllib.parse.quote(name)}"
    return found


PRIORITY = ["ياسر الدوسري", "ماهر المعيقلي", "عبدالرحمن السديس", "سعود الشريم", "مشاري العفاسي",
            "عبدالباسط عبدالصمد", "محمد صديق المنشاوي", "محمود خليل الحصري", "سعد الغامدي", "أحمد العجمي",
            "ناصر القطامي", "إدريس أبكر", "بندر بليلة", "عبدالله الجهني", "فارس عباد", "هاني الرفاعي",
            "خالد الجليل", "منصور السالمي", "عبدالله الموسى", "محمد اللحيدان"]


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "quran-channel/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def mp3quran_candidates():
    """Hafs murattal complete mushafs from mp3quran.net, priority names first, then the rest in API order."""
    ar = _get_json("https://www.mp3quran.net/api/v3/reciters?language=ar")["reciters"]
    en = {x["id"]: x["name"] for x in _get_json("https://www.mp3quran.net/api/v3/reciters?language=eng")["reciters"]}
    out = []
    for rec in ar:
        for m in rec.get("moshaf", []):
            if m.get("rewaya_id") == 1 and "مرتل" in m.get("name", "") and int(m.get("surah_total", 0)) == 114:
                out.append({"mp3q_id": rec["id"], "name_ar": rec["name"].strip(), "name_en": en.get(rec["id"], "").strip(),
                            "server": m["server"], "surah_list": m["surah_list"]})
                break
    rank = lambda c: next((i for i, p in enumerate(PRIORITY) if p in c["name_ar"]), len(PRIORITY))  # noqa: E731
    return sorted(out, key=rank)


def source_files(r):
    if r.get("source") == "mp3quran" and not r.get("server"):  # resolve by name (same candidate list auto_queue uses)
        c = next((c for c in mp3quran_candidates() if r["mp3q_match"] in c["name_ar"]), None)
        if not c:
            raise RuntimeError(f"mp3quran: no complete Hafs murattal found for {r['mp3q_match']}")
        r = dict(r, server=c["server"], surah_list=c["surah_list"])
    if r.get("source") == "mp3quran":
        return {int(n): f"{r['server']}{int(n):03d}.mp3" for n in str(r["surah_list"]).split(",") if n.strip()}
    return archive_files(r["archive_id"])


def remaining(r, state):
    return next(next_surahs(r, state, list(range(1, 115))), None) is not None


def auto_queue(cfg, state, settings):
    """Keep exactly one active campaign: when the active reciter is finished, start the next one automatically."""
    if not settings.get("auto_queue", True):
        return cfg
    active = [r for r in cfg if r.get("status") == "approved" and remaining(r, state)]
    if active:
        return cfg
    for r in cfg:
        if r.get("status") == "approved":
            if r.pop("only_surahs", None):  # one-off picks done: the reciter's full campaign starts later, in turn
                r["status"] = "new"
            else:
                r["status"] = "complete"
    waiting = [r for r in cfg if r.get("status") in (None, "new")]
    if waiting:
        waiting[0]["status"] = "approved"
        waiting[0].setdefault("style", style_of(waiting[0]) or reuse_style(cfg))
        alert(state, f"بدأت حملة {waiting[0]['name_ar']} تلقائياً")
        return cfg
    names = {r["name_ar"] for r in cfg}
    for c in mp3quran_candidates():
        if any(c["name_ar"] in n or n in c["name_ar"] for n in names):
            continue
        cfg.append({"id": f"mp3q-{c['mp3q_id']}", "name_ar": c["name_ar"], "name_en": c["name_en"] or c["name_ar"],
                    "source": "mp3quran", "server": c["server"], "surah_list": c["surah_list"],
                    "status": "approved", "effect": True, "density": 0.6, "keep_copy": True})
        cfg[-1]["style"] = style_of(cfg[-1]) or reuse_style(cfg)
        alert(state, f"بدأت حملة {c['name_ar']} تلقائياً")
        break
    return cfg


def download(url, dest):
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "quran-channel/1.0"})
            with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            if Path(dest).stat().st_size < 10_000:
                raise IOError("file too small")
            render.audio_duration(dest)  # validates the file decodes
            return dest
        except Exception as e:  # noqa: BLE001
            log(f"download retry {attempt + 1}: {e}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"download failed: {url}")


# ---------------------------------------------------------------- texts
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def reciter_assets(rid):
    """Theme = file named theme.*; photo = photo.* or any other image in the reciter folder."""
    d = ROOT / "reciters" / rid
    imgs = sorted(p for p in d.glob("*") if p.suffix.lower() in IMG_EXT) if d.exists() else []
    theme = next((p for p in imgs if p.stem.lower() == "theme"), None)
    photo = next((p for p in imgs if p.stem.lower() == "photo"), None) or \
        next((p for p in imgs if p.stem.lower() != "theme"), None)
    return photo, theme


def playlist_title(r):
    return f"الشيخ {r['name_ar']} – تلاوة القرآن الكريم | Sheikh {r['name_en']} – Full Quran"  # new playlists only


def video_title(r, s, settings=None):
    """Channel format: [prefix]سورة X الشيخ Y - Surah X – Sheikh Y"""
    prefix = ((settings or {}).get("title_prefix") or "").strip()
    prefix = prefix + " " if prefix else ""
    t = f"{prefix}سورة {s['ar']} الشيخ {r['name_ar']} - Surah {s['en']} – Sheikh {r['name_en']}"
    if len(t) > 100:
        t = f"{prefix}سورة {s['ar']} الشيخ {r['name_ar']} - Surah {s['en']}"
    suf = f" | {CH['name_ar']}"  # channel name last: builds the brand in search, only when it fits in 100 chars
    return t + suf if len(t) + len(suf) <= 100 else t


QURAN = json.loads((ROOT / "data" / "quran_uthmani.json").read_text(encoding="utf-8"))
BASMALA_TEXT = "بِسۡمِ ٱللَّهِ ٱلرَّحۡمَٰنِ ٱلرَّحِيمِ"


def _tag(x):
    return "#" + re.sub(r"\s+", "_", x.strip())


def _en_tag(x):
    return "#" + re.sub(r"[^A-Za-z0-9]", "", x)


SUBSCRIBE_LINE = (f"🔔 اشترك في «{CH['name_ar']}» — تلاوات القرآن الكريم بأصوات جميع القرّاء، تلاوة جديدة يومياً: "
                  f"https://www.youtube.com/{CH['handle']}?sub_confirmation=1")


def subscribe_line(settings):
    """First description line (visible before 'more'). settings.subscribe_line overrides; "" disables."""
    v = (settings or {}).get("subscribe_line")
    return (SUBSCRIBE_LINE if v is None else v).strip()


def meta_version(settings):
    """Changes whenever the subscribe line changes, so old videos get re-described once."""
    return hashlib.sha1(subscribe_line(settings).encode("utf-8")).hexdigest()[:8]


def video_description(r, s, playlist_id, settings):
    """Description template for new uploads (rewritten for «القرآن الصوتي»); only surah and reciter details change."""
    ar, en, n = s["ar"], s["en"], s["n"]
    sub = subscribe_line(settings)
    name = CH["name_ar"]
    bio_ar = f"، {r['bio_ar']}" if r.get("bio_ar") else ""
    bio_en = f", {r['bio_en']}" if r.get("bio_en") else ""
    meaning = f" ({s['meaning']})" if s.get("meaning") else ""
    ayat = len(QURAN[str(n)])
    ayat_ar = f"{ayat} {'آيات' if 3 <= ayat <= 10 else 'آية'}"
    focus = "أعظم سورة في القرآن الكريم، السبع المثاني" if n == 1 else f"آيات سورة {ar}"
    riw_ar, riw_en = r.get("riwayah_ar", "حفص عن عاصم"), r.get("riwayah_en", "Hafs 'an 'Asim")
    tags_ar = [_tag(f"سورة {ar}"), _tag(r["name_ar"]), "#القرآن_الصوتي"]
    all_ar = tags_ar + ["#القرآن_الكريم", "#تلاوة_خاشعة", _tag("الشيخ " + r["name_ar"]), "#تلاوة_هادئة",
                        *[_tag(t) for t in r.get("tags_ar_extra", [])], "#قرآن"]
    all_en = [_en_tag("Surah" + en), _en_tag(r["name_en"]), _en_tag(CH["name_en"]), "#Quran", "#HolyQuran",
              "#QuranRecitation", *[_en_tag(t) for t in r.get("tags_en_extra", [])], "#PeacefulQuran", "#Islam"]
    pl = [f"▶️ القرآن الكريم بصوت الشيخ {r['name_ar']} مرتّباً حسب المصحف | Full playlist: "
          f"https://www.youtube.com/playlist?list={playlist_id}"] if playlist_id else []
    head = ([sub] if sub else []) + [
        " ".join(tags_ar),
        f"سورة {ar} كاملة بصوت فضيلة الشيخ {r['name_ar']}{bio_ar}، تلاوة هادئة خاشعة تبعث السكينة في القلب "
        f"وتعين على تدبّر {focus}.",
        f"Surah {en}{meaning} recited in full by Sheikh {r['name_en']}{bio_en}. A calm, moving recitation for "
        "reflection, peace of heart and focused listening.",
        "📌 تفاصيل التلاوة | Recitation details:",
        f"• السورة / Surah: سورة {ar} – رقم {n} في المصحف، {ayat_ar} (Surah {en}, chapter {n}, {ayat} verses)",
        f"• القارئ / Reciter: الشيخ {r['name_ar']} (Sheikh {r['name_en']})",
        f"• الرواية / Riwayah: {riw_ar} ({riw_en})",
        *pl,
        f"📖 نص سورة {ar}:",
    ]
    tail = [
        f"🎧 «{name}» | {CH['name_en']}: قناة تجمع تلاوات القرآن الكريم كلّه بأصوات جميع القرّاء، سورةً بعد سورة، "
        "في قائمة تشغيل مرتّبة لكل قارئ، وتلاوة جديدة كل يوم.",
        f"{CH['name_en']} gathers the complete Quran in the voices of all reciters, surah by surah, with an ordered "
        "playlist for every reciter and new recitations every day.",
        "🤲 شارك التلاوة مع من تحب لتكون صدقة جارية لك | Share it as Sadaqah Jariyah.",
        " ".join(all_ar),
        " ".join(all_en),
    ]
    verses = [f"{t} ({i})" for i, t in enumerate(QURAN[str(n)], 1)]
    if n not in (1, 9):
        verses.insert(0, BASMALA_TEXT)
    B = lambda x: len(x.encode("utf-8"))  # noqa: E731  (YouTube limit is 5000 BYTES)
    budget = 4950 - B("\n".join(head + tail)) - 2
    text, used = [], 0
    for v in verses:
        if used + B(v) + 1 > budget - 60:
            text.append("… (تكملة السورة في الفيديو)")
            break
        text.append(v)
        used += B(v) + 1
    return "\n".join(head + [" ".join(text)] + tail)


def video_tags(r, s):
    return ["القرآن الكريم", "قرآن", f"سورة {s['ar']}", r["name_ar"], f"الشيخ {r['name_ar']}",
            "Quran", f"Surah {s['en']}", r["name_en"], "Quran recitation", "تلاوة", CH["name_ar"], CH["name_en"]]


# ---------------------------------------------------------------- build
_BASMALA = {}


def basmala_clip(r, files, work, state):
    """Cut the basmala from this reciter's Al-Fatihah (verse 1) once per run."""
    if r["id"] in _BASMALA:
        return _BASMALA[r["id"]]
    clip = None
    if 1 in files:
        fat = download(files[1], work / "basmala-src.mp3")
        end = float(r["basmala_end"]) if r.get("basmala_end") else render.find_basmala_end(fat)
        log(f"basmala end for {r['id']}: {end}")
        if end:
            clip = render.cut(fat, work.parent / f"basmala-{r['id']}.wav", end)
            state["reciters"].setdefault(r["id"], {"surahs": {}})["basmala_end"] = round(end, 2)
        else:
            alert(state, f"{r['id']}: could not detect the basmala in Al-Fatihah; set basmala_end in config.")
    _BASMALA[r["id"]] = clip
    return clip


STYLES_DIR = ROOT / "assets" / "styles"
FX_CACHE = Path(tempfile.gettempdir()) / "fx-cache"  # text-free theme loops, rendered once per run


def _styles():
    return load(SETTINGS, {}).get("styles", {})


STYLES = _styles()


def style_of(r):
    """Visual style of a reciter: explicit r['style'], else settings.reciter_styles name match (applied automatically
    when auto_queue starts that reciter)."""
    if r.get("style"):
        return r["style"]
    for key, st in load(SETTINGS, {}).get("reciter_styles", {}).items():
        if key in r.get("name_ar", "") or key.lower() in r.get("name_en", "").lower():
            return st
    return None


def style_asset(style, key="sky"):
    """Local file for a style asset (sky plate or full background image); downloaded once from
    settings.styles[style][<key>_url] and committed under assets/styles/<style>/."""
    STYLES.update(_styles())
    meta = STYLES.get(style) or {}
    d = STYLES_DIR / style
    p = next(iter(sorted(d.glob(f"{key}.*"))), None) if d.exists() else None
    if p:
        return p
    if not meta.get(f"{key}_url"):
        return None
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{key}.png"
    req = urllib.request.Request(meta[f"{key}_url"], headers={"User-Agent": "quran-channel/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(p, "wb") as f:
        f.write(r.read())
    Image.open(p).verify()
    if os.environ.get("GITHUB_ACTIONS"):
        _git("add", "-f", str(p))
        commit(f"style {style}: {key}")
    return p


def reuse_style(cfg):
    """No theme prepared for this reciter: reuse a previously used one so publishing never waits.
    Candidates = image styles + "default" (channel theme with the original effect); least used first."""
    names = [k for k, v in _styles().items()
             if v.get("image_url") or any((STYLES_DIR / k).glob("image.*"))] + ["default"]
    used = {n: sum(1 for r in cfg if r.get("style", "default") == n) for n in names}
    return min(names, key=lambda n: (used[n], names.index(n)))


def style_sky(style):
    return style_asset(style, "sky")


def render_styled(style, s, r_name_ar, r_name_en, card, work, photo, theme, wm, tag):
    """Card + loop for a style. Returns loop path, or None if the style has no usable asset."""
    meta = STYLES.get(style) or {}
    ovl = work / f"ov-{tag}.png"
    loop = work / f"loop-{tag}.mp4"
    if meta.get("image_url") or any((STYLES_DIR / style).glob("image.*")):
        img_p = style_asset(style, "image")
        if img_p:  # full new background image (e.g. "morning"): own layout + colour, its own sky drifts
            bg = Image.open(img_p)
            render.make_card(s["ar"], s["en"], r_name_ar, r_name_en, card, photo, bg, watermark=wm,
                             overlay_out=ovl, layout=meta.get("layout"), surah_n=s["n"])
            bg_loop, near = fx.fx_layers(img_p, meta.get("effects", ["clouds", "birds"]), FX_CACHE, meta.get("fx", {}))
            fx.compose_loop(bg_loop, ovl, near, loop)
            return loop
    sky = style_sky(style)
    if sky:  # sky replaced on the channel theme
        base = Image.open(theme or render.THEME)
        render.make_card(s["ar"], s["en"], r_name_ar, r_name_en, card, photo, render.compose_sunset(base, sky),
                         watermark=wm, overlay_out=ovl)
        render.make_sky_loop(base, sky, ovl, loop, birds=int(meta.get("birds", 7)),
                             drift_px=int(meta.get("drift_px", 40)))
        return loop
    return None


def build_video(r, s, raw_audio, work, basmala=None):
    photo, theme = reciter_assets(r["id"])
    if r.get("photo_surah") and s["n"] != int(r["photo_surah"]):
        photo = None  # photo only on the playlist's first video
    prefix = basmala if (basmala and r.get("add_basmala", True) and s["n"] not in (1, 9)) else None
    if prefix:  # many sources are inconsistent: some surahs include the basmala, some don't
        found, heard = render.has_basmala(raw_audio)
        log(f"basmala in source {s['n']:03d}: {found} | {heard}")
        if found:
            prefix = None
    audio = render.prepare_audio(raw_audio, work / f"{s['n']:03d}.m4a", prefix)
    build_video.basmala_added = bool(prefix)
    card = work / f"card-{s['n']:03d}.jpg"
    st = load(SETTINGS, {})
    wm = st.get("watermark", False) and s["n"] > int(st.get("watermark_after", {}).get(r["id"], 0))
    style = style_of(r)
    out = work / f"{r['id']}-{s['n']:03d}-{s['en']}.mp4"
    loop = render_styled(style, s, r["name_ar"], r["name_en"], card, work, photo, theme, wm, f"{s['n']:03d}") if style else None
    if loop:
        render.make_video(loop, audio, out)
        a, v = render.audio_duration(audio), render.audio_duration(out)
        if abs(a - v) > 2.0:
            raise RuntimeError(f"duration mismatch audio={a:.1f}s video={v:.1f}s")
        return out, card, audio
    render.make_card(s["ar"], s["en"], r["name_ar"], r["name_en"], card, photo, theme, watermark=wm, surah_n=s["n"])
    if r.get("effect", True):
        loop = work / f"loop-{s['n']:03d}.mp4"
        render.make_loop(card, loop, float(r.get("density", 0.6)))
        render.make_video(loop, audio, out)
    else:
        render.make_still_video(card, audio, out)
    a, v = render.audio_duration(audio), render.audio_duration(out)
    if abs(a - v) > 2.0:
        raise RuntimeError(f"duration mismatch audio={a:.1f}s video={v:.1f}s")
    return out, card, audio


def keep_copy(r, path):
    """Downloadable copy as a GitHub Release asset (one release per reciter)."""
    if not os.environ.get("GITHUB_ACTIONS") or not r.get("keep_copy", True):
        return None
    if path.stat().st_size > RELEASE_LIMIT:
        log("copy skipped: file over 2GB release limit")
        return None
    tag = f"reciter-{r['id']}"
    if subprocess.run(["gh", "release", "view", tag], cwd=ROOT, capture_output=True).returncode != 0:
        subprocess.run(["gh", "release", "create", tag, "--title", f"{r['name_ar']} | {r['name_en']}",
                        "--notes", "نسخ قابلة للتحميل من فيديوهات القناة"], cwd=ROOT, check=True)
    subprocess.run(["gh", "release", "upload", tag, str(path), "--clobber"], cwd=ROOT, check=True)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    return f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(path.name)}"


def prepare_one(r, n, state, files, work):
    """Download + render one surah into `work`. Returns (out, card, audio) or None (entry marked missing/error)."""
    rs = state["reciters"].setdefault(r["id"], {"surahs": {}})
    entry = rs["surahs"].setdefault(str(n), {})
    s = SURAHS[n]
    if n not in files:
        entry.update(status="missing", error="الملف غير موجود في المصدر", at=now())
        return None
    try:
        progress(state, f"تنزيل تلاوة سورة {s['ar']} — {r['name_ar']}")
        raw = download(files[n], work / f"{n:03d}.mp3")
        progress(state, f"صناعة فيديو سورة {s['ar']} (الصورة، البسملة، الصوت، المؤثر)")
        out, card, audio = build_video(r, s, raw, work, basmala_clip(r, files, BASMALA_DIR, state) if r.get("add_basmala", True) else None)
        return out, card, audio, getattr(build_video, "basmala_added", None)
    except Exception as e:  # noqa: BLE001
        entry["attempts"] = entry.get("attempts", 0) + 1
        entry.update(status="error", error=str(e)[:300], at=now())
        commit(f"{r['id']} {n:03d} error")
        log(f"FAIL {r['id']} {n:03d}: {e}")
        return None


def upload_one(yt, r, n, state, settings, made):
    rs = state["reciters"].setdefault(r["id"], {"surahs": {}})
    entry = rs["surahs"].setdefault(str(n), {})
    s = SURAHS[n]
    out, card, audio, bas = made
    entry["attempts"] = entry.get("attempts", 0) + 1
    try:
        progress(state, f"رفع سورة {s['ar']} إلى يوتيوب")
        if not rs.get("playlist_id"):
            rs["playlist_id"] = youtube.ensure_playlist(
                yt, playlist_title(r), f"تلاوات الشيخ {r['name_ar']} لسور القرآن الكريم كاملة\n"
                                       f"Full Quran recited by Sheikh {r['name_en']}")
            commit(f"playlist for {r['id']}")
        privacy = settings.get("privacy", "public")
        resp = youtube.upload(yt, out, video_title(r, s, settings), video_description(r, s, rs["playlist_id"], settings),
                              video_tags(r, s), privacy)
        vid = resp["id"]
        entry.update(status="uploaded", video_id=vid, at=now(), error=None, basmala_added=bas,
                     duration=round(render.audio_duration(audio)), meta_v=meta_version(settings))
        commit(f"{r['id']} {n:03d} uploaded {vid}")
        got = resp.get("status", {}).get("privacyStatus")
        if got != privacy:
            alert(state, f"YouTube set {vid} to '{got}' instead of '{privacy}'. Uploads from this API project "
                         "may be locked to private until the API audit is approved.")
            state["locked_private"] = True
        try:
            youtube.set_thumbnail(yt, vid, card)
        except Exception as e:  # noqa: BLE001
            entry["thumb_error"] = str(e)[:200]
        try:
            sync_playlist(yt, rs, max_ops=6)
        except Exception as e:  # noqa: BLE001
            entry["playlist_error"] = str(e)[:200]
        try:
            entry["copy_url"] = keep_copy(r, out)
        except Exception as e:  # noqa: BLE001
            entry["copy_error"] = str(e)[:200]
        commit(f"{r['id']} {n:03d} done")
        log(f"OK {r['id']} {n:03d} -> https://youtu.be/{vid}")
        return True
    except youtube.QuotaExceeded:
        entry["attempts"] -= 1
        raise
    except Exception as e:  # noqa: BLE001
        if "invalid_grant" in str(e) or "invalid_client" in str(e):
            entry["attempts"] -= 1
            alert(state, f"YouTube login rejected: {str(e)[:160]}")
            save(STATE, state)
            commit("auth failure")
            raise SystemExit(1)
        entry.update(status="error", error=str(e)[:300], at=now())
        commit(f"{r['id']} {n:03d} error")
        log(f"FAIL {r['id']} {n:03d}: {e}")
        return False


def publish_one(yt, r, n, state, settings, files):
    with tempfile.TemporaryDirectory() as tmp:
        made = prepare_one(r, n, state, files, Path(tmp))
        return bool(made) and upload_one(yt, r, n, state, settings, made)


def _photo_missing(r, n):
    """A reciter can require his photo on one surah (e.g. Al-Fatihah = playlist cover): hold it until the file exists."""
    return bool(r.get("photo_surah")) and n == int(r["photo_surah"]) and reciter_assets(r["id"])[0] is None


def next_surahs(r, state, order):
    rs = state["reciters"].get(r["id"], {}).get("surahs", {})
    only = r.get("only_surahs")
    for n in order:
        if only and n not in only:
            continue
        if _photo_missing(r, n):
            continue
        e = rs.get(str(n), {})
        if e.get("status") in ("uploaded", "missing"):
            continue
        if e.get("status") == "error" and e.get("attempts", 0) >= MAX_ATTEMPTS:
            continue
        yield n


def sync_playlist(yt, rs, max_ops=20):
    """Reciter playlist = exactly this reciter's published surahs, in mushaf order (1..114).
    Removes old/deleted copies, adds missing ones, fixes order. Bounded ops per call to protect API quota."""
    pid = rs.get("playlist_id")
    if not pid:
        return
    want = [e["video_id"] for _, e in sorted(((int(n), e) for n, e in rs.get("surahs", {}).items()), key=lambda x: x[0])
            if e.get("status") == "uploaded" and e.get("video_id")]
    items = youtube.playlist_items(yt, pid)
    ops = 0
    for it in list(items):
        if it["video"] not in want and ops < max_ops:
            youtube.playlist_remove(yt, it["item"])
            items.remove(it)
            ops += 1
    have = {it["video"]: it for it in items}
    for pos, vid in enumerate(want):
        if ops >= max_ops:
            break
        cur = [it["video"] for it in items]
        if pos < len(cur) and cur[pos] == vid:
            continue
        it = have.get(vid)
        youtube.playlist_put(yt, pid, vid, pos, it["item"] if it else None)
        if it:
            items.remove(it)
        else:
            it = {"video": vid, "item": None}
        items.insert(pos, it)
        ops += 1
    if it_ok := (ops < max_ops):
        rs["playlist_ordered"] = True
    log(f"playlist {pid}: {ops} changes" + ("" if it_ok else " (more next run)"))


PREP_AHEAD = 12  # videos rendered before the publish time


def _set_prep(state, prep):
    state["prep"] = prep
    save(STATE, state)
    commit("prep: " + ", ".join(f"{x['n']}:{x['st']}" for x in prep["items"]))


def run_daily(count, only=None, publish_at=None):
    """Publish up to `count`. With publish_at (unix time): render the next PREP_AHEAD videos first,
    wait until publish_at, then upload them; anything beyond that is rendered and uploaded on the fly."""
    cfg, settings, state = load(CONFIG, []), load(SETTINGS, {}), load(STATE, {"reciters": {}})
    cfg = auto_queue(cfg, state, settings)
    save(CONFIG, cfg)
    if os.environ.get("GITHUB_ACTIONS"):
        subprocess.run(["git", "add", "config"], cwd=ROOT)
    reciters = [r for r in cfg if r.get("status") == "approved" and (not only or r["id"] == only)]
    if not reciters:
        note("لا يوجد قارئ نشط للنشر")
        return
    order = settings.get("order") or list(range(1, 115))
    by_id = {r["id"]: r for r in reciters}
    queues = {r["id"]: list(next_surahs(r, state, order)) for r in reciters}
    plan = []  # round-robin across active reciters
    while len(plan) < count and any(queues.values()):
        for rid in list(queues):
            if queues[rid] and len(plan) < count:
                plan.append((rid, queues[rid].pop(0)))
    if not plan:
        note("لا توجد سور متبقية للقرّاء النشطين")
        return
    sources = {}

    def files_for(rid):
        if rid not in sources:
            sources[rid] = source_files(by_id[rid])
        return sources[rid]

    root = Path(tempfile.mkdtemp(prefix="prep-"))
    made = {}
    ahead = plan[:PREP_AHEAD] if publish_at else []
    if ahead:
        prep = {"publish_at": dt.datetime.fromtimestamp(publish_at, dt.timezone.utc).isoformat(timespec="seconds"),
                "items": [{"r": rid, "n": n, "st": "queued"} for rid, n in ahead]}
        _set_prep(state, prep)
        for i, (rid, n) in enumerate(ahead):
            prep["items"][i]["st"] = "rendering"
            _set_prep(state, prep)
            w = root / f"{rid}-{n:03d}"
            w.mkdir()
            made[(rid, n)] = prepare_one(by_id[rid], n, state, files_for(rid), w)
            prep["items"][i]["st"] = "ready" if made[(rid, n)] else "failed"
            _set_prep(state, prep)
        wait = publish_at - time.time()
        if wait > 0:
            progress(state, f"الفيديوهات جاهزة ({sum(1 for v in made.values() if v)}) — بانتظار موعد الرفع")
            log(f"waiting {int(wait)}s until publish time")
            time.sleep(wait)
    yt = youtube.client()
    done = fails = 0
    prep = state.get("prep") if ahead else None
    try:
        for i, (rid, n) in enumerate(plan):
            r = by_id[rid]
            if (rid, n) in made:
                ok = bool(made[(rid, n)]) and upload_one(yt, r, n, state, settings, made[(rid, n)])
            else:
                ok = publish_one(yt, r, n, state, settings, files_for(rid))
            if prep and i < len(prep["items"]):
                prep["items"][i]["st"] = "uploaded" if ok else "failed"
                _set_prep(state, prep)
            if ok:
                done, fails = done + 1, 0
            else:
                fails += 1
                if fails >= 3:
                    alert(state, "3 إخفاقات متتالية؛ توقف هذا التشغيل. الأسباب في سجل التشغيلات.")
                    break
    except youtube.QuotaExceeded as e:
        run_daily.limit_hit = True
        alert(state, f"وصلت القناة لحد الرفع اليومي في يوتيوب ({e})؛ يكمل النظام تلقائياً في التشغيل القادم.")
    shutil.rmtree(root, ignore_errors=True)
    state["now"] = None
    state["prep"] = None
    state["last_run"] = {"at": now(), "mode": "daily", "published": done}
    save(STATE, state)
    commit(f"daily run: {done} published")


def publish_shorts(settings):
    """Unified schedule: right after the khatma batch of this run, publish Shorts up to settings.shorts.daily
    (rolling 24h). Skipped when this run stopped on YouTube's limit with khatma videos still waiting."""
    if getattr(run_daily, "limit_hit", False):
        note("الشورتس مؤجلة: حد يوتيوب أوقف سور الختمة في هذا التشغيل")
        return
    os.environ["SHORTS_FROM_PIPELINE"] = "1"
    try:
        import short_publish
        daily = int(settings.get("shorts", {}).get("daily", 2))
        for _ in range(daily):
            st = load(ROOT / "state" / "shorts.json", {"published": []})
            if short_publish.published_24h(st) >= daily:
                break
            before = len([x for x in st.get("published", []) if x.get("video_id")])
            code = short_publish.auto()
            after = len([x for x in load(ROOT / "state" / "shorts.json", {"published": []}).get("published", []) if x.get("video_id")])
            if code == 3:
                note("الشورتس: يوتيوب لم يسمح الآن؛ تُعاد المحاولة بعد وجبة الختمة القادمة")
                break
            if after <= before:
                break
            note("نُشر شورت بعد وجبة الختمة")
    except Exception as e:  # noqa: BLE001  (Shorts must never break the khatma run)
        log(f"shorts after batch failed: {e}")
    finally:
        os.environ.pop("SHORTS_FROM_PIPELINE", None)


def run_single(rid, n, replace=False):
    try:
        _run_single(rid, n, replace)
    except youtube.QuotaExceeded:
        st = load(STATE, {"reciters": {}})
        st["now"] = None
        alert(st, "وصلت القناة لحد الرفع اليومي في يوتيوب؛ أعد المحاولة غداً.")
        save(STATE, st)
        commit("upload limit reached")


def _run_single(rid, n, replace=False):
    cfg, settings, state = load(CONFIG, []), load(SETTINGS, {}), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    yt = youtube.client()
    old = state["reciters"].get(rid, {}).get("surahs", {}).get(str(n), {})
    if old.get("video_id") and not replace:
        log(f"{rid} {n:03d} already uploaded as {old['video_id']}; use replace to re-publish")
        return
    old_id = old.get("video_id")
    if old_id:
        state["reciters"][rid]["surahs"][str(n)] = {}
    try:
        ok = publish_one(yt, r, n, state, settings, source_files(r))
    except youtube.QuotaExceeded:
        ok = False
        alert(state, "وصلت القناة لحد الرفع اليومي في يوتيوب؛ يكمل النظام تلقائياً في التشغيل القادم.")
    if not ok and old_id and not state["reciters"][rid]["surahs"].get(str(n), {}).get("video_id"):
        state["reciters"][rid]["surahs"][str(n)] = old  # keep old record so it isn't treated as missing
        save(STATE, state)
        commit(f"restore {rid} {n:03d} after failed replace")
    if ok and old_id:
        try:
            youtube.delete_video(yt, old_id)
            log(f"deleted previous version {old_id}")
        except Exception as e:  # noqa: BLE001
            alert(state, f"new version uploaded but old video {old_id} could not be deleted: {str(e)[:120]}")
    state["last_run"] = {"at": now(), "mode": "single", "published": int(ok)}
    save(STATE, state)
    commit(f"single {rid} {n:03d}")
    if not ok:
        sys.exit(1)


def run_test(rid):
    """Rights check: whole mushaf as long PRIVATE videos; review results in YouTube Studio > Content > Copyright."""
    cfg, state = load(CONFIG, []), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    files = source_files(r)
    rs = state["reciters"].setdefault(rid, {"surahs": {}})
    rs["source_count"] = len(files)
    missing = [n for n in range(1, 115) if n not in files]
    if missing:
        alert(state, f"{rid}: source is missing surahs {missing}")
    yt = youtube.client()
    photo, theme = reciter_assets(rid)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        parts, cur, cur_len = [], [], 0.0
        for n in sorted(files):
            a = download(files[n], work / f"{n:03d}.mp3")
            d = render.audio_duration(a)
            if cur and cur_len + d > TEST_PART_SECONDS:
                parts.append(cur)
                cur, cur_len = [], 0.0
            cur.append((n, a))
            cur_len += d
        if cur:
            parts.append(cur)
        rs["tests"] = []
        for i, part in enumerate(parts, 1):
            lst = work / f"part{i}.txt"
            lst.write_text("".join(f"file '{a}'\n" for _, a in part))
            audio = work / f"part{i}.m4a"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-c:a", "aac", "-b:a", "96k", str(audio)], check=True)
            card = work / f"test{i}.jpg"
            first, last = SURAHS[part[0][0]], SURAHS[part[-1][0]]
            render.make_card(f"{first['ar']} - {last['ar']}", "", r["name_ar"], r["name_en"], card, photo, theme)
            video = work / f"test{i}.mp4"
            render.make_still_video(card, audio, video, normalize=False)
            title = f"[اختبار حقوق {i}/{len(parts)}] {r['name_ar']} {first['n']}-{last['n']}"
            resp = youtube.upload(yt, video, title, "Private rights check. Do not publish.", [], "private")
            rs["tests"].append({"part": i, "video_id": resp["id"], "from": first["n"], "to": last["n"], "at": now()})
            save(STATE, state)
            commit(f"test {rid} part {i}")
            log(f"test part {i}: https://studio.youtube.com/video/{resp['id']}/copyright")
    rs["test_done"] = now()
    for x in cfg:
        if x["id"] == rid and x.get("status") in (None, "new"):
            x["status"] = "testing"
    save(CONFIG, cfg)
    save(STATE, state)
    if os.environ.get("GITHUB_ACTIONS"):
        subprocess.run(["git", "add", "config"], cwd=ROOT, check=True)
    commit(f"rights test uploaded for {rid}")


def run_preview(rid, n):
    """Comparison copy: full production pipeline, uploaded UNLISTED, no playlist, state of the surah untouched."""
    cfg, settings, state = load(CONFIG, []), load(SETTINGS, {}), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    files = source_files(r)
    yt = youtube.client()
    s = SURAHS[n]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        raw = download(files[n], work / f"{n:03d}.mp3")
        out, card, audio = build_video(r, s, raw, work, basmala_clip(r, files, BASMALA_DIR, state) if r.get("add_basmala", True) else None)
        resp = youtube.upload(yt, out, "[معاينة] " + video_title(r, s, settings),
                              video_description(r, s, None, settings), video_tags(r, s), "unlisted")
        try:
            youtube.set_thumbnail(yt, resp["id"], card)
        except Exception:  # noqa: BLE001
            pass
    state.setdefault("previews", []).insert(0, {"reciter": rid, "surah": n, "video_id": resp["id"], "at": now()})
    save(STATE, state)
    commit(f"preview {rid} {n:03d}")
    log(f"PREVIEW https://youtu.be/{resp['id']}")


def run_style_preview(style, name_ar, name_en, n=1):
    """Render the style's still card + a 14 s piece of its loop into previews/ (no upload) for approval."""
    STYLES.update(_styles())
    s = SURAHS[n]
    out_dir = ROOT / "previews"
    out_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        card = out_dir / f"style_{style}.jpg"
        loop = render_styled(style, s, name_ar, name_en, card, work, None, None, True, "pv")
        if not loop:
            raise SystemExit(f"style {style}: no assets")
        clip = out_dir / f"style_{style}.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(loop), "-t", "30",
                        "-vf", "scale=1280:-2", "-c:v", "libx264", "-crf", "24", "-an", str(clip)], check=True)
    if os.environ.get("GITHUB_ACTIONS"):
        _git("add", "-f", str(card), str(clip))
        commit(f"style preview {style}")
    log(f"STYLE PREVIEW previews/style_{style}.jpg / .mp4")


def run_promote(rid, n):
    """Turn the latest preview of (reciter, surah) into the official public video.
    Older versions are set to PRIVATE (reversible), never deleted."""
    cfg, settings, state = load(CONFIG, []), load(SETTINGS, {}), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    pv = [p for p in state.get("previews", []) if p["reciter"] == rid and p["surah"] == n]
    if not pv:
        raise SystemExit("no preview found")
    new_id, s = pv[0]["video_id"], SURAHS[n]
    yt = youtube.client()
    rs = state["reciters"].setdefault(rid, {"surahs": {}})
    if not rs.get("playlist_id"):
        rs["playlist_id"] = youtube.ensure_playlist(yt, playlist_title(r), f"Full Quran – Sheikh {r['name_en']}")
    youtube.update_video(yt, new_id, video_title(r, s, settings), video_description(r, s, rs["playlist_id"], settings),
                         video_tags(r, s), settings.get("privacy", "public"))
    try:
        youtube.add_to_playlist(yt, rs["playlist_id"], new_id)
    except Exception as e:  # noqa: BLE001
        log(f"playlist: {e}")
    old = rs["surahs"].get(str(n), {}).get("video_id")
    for vid in {old, *[p["video_id"] for p in pv[1:]]} - {None, new_id}:
        try:
            youtube.set_privacy(yt, vid, "private")
            log(f"older version {vid} set to private")
        except Exception as e:  # noqa: BLE001
            log(f"could not hide {vid}: {e}")
    rs["surahs"][str(n)] = {"status": "uploaded", "video_id": new_id, "at": now(), "error": None,
                            "replaced": old}
    state["previews"] = [p for p in state.get("previews", []) if not (p["reciter"] == rid and p["surah"] == n)]
    save(STATE, state)
    commit(f"promote {rid} {n:03d} -> {new_id}")
    log(f"PUBLIC https://youtu.be/{new_id}")


def run_update_meta(rid):
    """Re-apply the current title/description template to this reciter's already-published videos."""
    cfg, settings, state = load(CONFIG, []), load(SETTINGS, {}), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    rs = state["reciters"].get(rid, {})
    yt = youtube.client()
    for n, e in sorted(rs.get("surahs", {}).items(), key=lambda kv: int(kv[0])):
        if e.get("status") != "uploaded" or not e.get("video_id") or e.get("note"):
            continue
        s = SURAHS[int(n)]
        youtube.update_video(yt, e["video_id"], video_title(r, s, settings),
                             video_description(r, s, rs.get("playlist_id"), settings), video_tags(r, s),
                             settings.get("privacy", "public"))
        log(f"updated {n} {e['video_id']}")


def run_audit(rid):
    """Re-publish surahs where a basmala was prefixed although the source already contains it."""
    cfg, state = load(CONFIG, []), load(STATE, {"reciters": {}})
    r = next(x for x in cfg if x["id"] == rid)
    files = source_files(r)
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, e in sorted(state["reciters"].get(rid, {}).get("surahs", {}).items(), key=lambda kv: int(kv[0])):
            n = int(n)
            if e.get("status") != "uploaded" or e.get("note") or n in (1, 9) or e.get("basmala_added") is False:
                continue
            raw = download(files[n], Path(tmp) / f"{n:03d}.mp3")
            found, heard = render.has_basmala(raw)
            log(f"audit {n:03d}: source has basmala={found} | {heard}")
            if found:
                bad.append(n)
    log(f"AUDIT to re-publish: {bad}")
    for n in bad:
        run_single(rid, n, replace=True)


def shorts_ids():
    """Video ids of published Shorts. Shorts are a separate stream: they never count as a surah of the khatma."""
    try:
        return {x["video_id"] for x in load(ROOT / "state" / "shorts.json", {"published": []}).get("published", [])
                if x.get("video_id")}
    except Exception:  # noqa: BLE001
        return set()


def run_sync():
    """Reconcile state with what is actually on the channel (fixes runs that stopped before saving)."""
    cfg, state = load(CONFIG, []), load(STATE, {"reciters": {}})
    yt = youtube.client()
    vids = youtube.list_uploads(yt)
    names = sorted(SURAHS.values(), key=lambda x: -len(x["ar"]))
    found, shorts = {}, shorts_ids()
    # repair: a surah of the khatma that points at a Short was never published as a full video -> pending again
    for rid, rs in state.get("reciters", {}).items():
        for n, e in list(rs.get("surahs", {}).items()):
            if e.get("video_id") in shorts:
                log(f"SYNC repair {rid} {n}: {e['video_id']} is a Short, not the full surah -> pending")
                rs["surahs"][n] = {}
    for v in vids:
        if v["privacy"] == "private" or "اختبار" in v["title"] or "معاينة" in v["title"]:
            continue
        if v["id"] in shorts or "#shorts" in v["title"].lower():  # Shorts are a separate stream
            continue
        r = next((x for x in cfg if x["name_ar"] in v["title"]), None)
        s = next((x for x in names if f"سورة {x['ar']} " in v["title"] + " "), None)
        if r and s:
            found.setdefault((r["id"], s["n"]), []).append(v)
    fixed, dups = [], []
    for (rid, n), lst in found.items():
        lst.sort(key=lambda v: v["at"])
        e = state["reciters"].setdefault(rid, {"surahs": {}})["surahs"].setdefault(str(n), {})
        known = e.get("video_id")
        if e.get("status") != "uploaded" or known not in [v["id"] for v in lst]:
            keep = lst[-1]
            e.update(status="uploaded", video_id=keep["id"], at=keep["at"], error=None, synced=True)
            fixed.append(n)
        if len(lst) > 1:
            dups.append((n, [v["id"] for v in lst]))
    state["now"] = None
    if dups:
        alert(state, "فيديوهات مكررة على القناة: " + "; ".join(f"سورة {SURAHS[n]['ar']}: {', '.join(i)}" for n, i in dups))
    log(f"SYNC fixed={fixed} duplicates={dups}")
    save(STATE, state)
    commit("sync with channel")


def run_check():
    """Verify the three secrets work: prints the connected channel only."""
    try:
        ch = youtube.channel(youtube.client())
    except Exception as e:  # noqa: BLE001
        log(f"AUTH FAIL: {str(e)[:300]}")
        sys.exit(1)
    log(f"AUTH OK: channel = {ch['snippet']['title'] if ch else 'NO CHANNEL ON THIS ACCOUNT'}")
    try:
        c = mp3quran_candidates()
        log(f"QUEUE OK: {len(c)} reciters available; next: {', '.join(x['name_ar'] for x in c[:6])}")
    except Exception as e:  # noqa: BLE001
        log(f"QUEUE FAIL: {e}")


def run_stats():
    state = load(STATE, {"reciters": {}})
    ids = [e["video_id"] for rs in state["reciters"].values() for e in rs.get("surahs", {}).values()
           if e.get("video_id")]
    yt = youtube.client()
    ch = youtube.channel(yt)
    details = youtube.video_details(yt, ids) if ids else {}
    stats = {
        "updated": now(),
        "channel": {
            "title": ch["snippet"]["title"] if ch else None,
            "subscribers": int(ch["statistics"].get("subscriberCount", 0)) if ch else 0,
            "views": int(ch["statistics"].get("viewCount", 0)) if ch else 0,
            "videos": int(ch["statistics"].get("videoCount", 0)) if ch else 0,
        },
        "videos": details,
    }
    for vid, d in details.items():
        if d.get("blocked_in") or d.get("rejection"):
            alert(state, f"video {vid}: restriction detected (blocked in {len(d['blocked_in'])} countries, "
                         f"rejection={d.get('rejection')})")
    for rs in state["reciters"].values():
        try:
            sync_playlist(yt, rs)
        except Exception as e:  # noqa: BLE001
            log(f"playlist sync: {e}")
    save(STATS, stats)
    save(STATE, state)
    commit("stats refresh")


def _pub_at(a):
    if not a.publish_at:
        return None
    try:
        return dt.datetime.fromisoformat(a.publish_at.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _cli():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["daily", "single", "test", "stats", "check", "preview", "promote", "update_meta", "delete", "audit", "sync", "style_preview"])
    p.add_argument("--reciter", default="")
    p.add_argument("--surah", default="0")
    p.add_argument("--count", type=int, default=0)
    p.add_argument("--replace", default="false")
    p.add_argument("--publish-at", default="", help="ISO time: render ahead, upload at this time")
    a = p.parse_args()
    _start = now()
    err = None
    try:
        _main(a)
    except SystemExit as e:
        if e.code not in (0, None):
            err = str(e.code) if not isinstance(e.code, int) else "توقف التشغيل بسبب خطأ (راجع الأسباب أعلاه)"
        raise
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:250]}"
        raise
    finally:
        if a.mode in ("daily", "single", "stats", "sync"):
            record_run(_start, a.mode, err)


def _main(a):
    settings = load(SETTINGS, {})
    _st = load(STATE, {})
    if _st.get("delete_queue") and a.mode not in ("check", "sync"):
        _yt = youtube.client()
        for _vid in _st["delete_queue"]:
            try:
                youtube.delete_video(_yt, _vid)
                log(f"deleted {_vid}")
            except Exception as e:  # noqa: BLE001
                log(f"delete {_vid}: {e}")
        _st["delete_queue"] = []
        save(STATE, _st)
        commit("delete queue processed")
    if a.mode == "daily":
        try:
            run_sync()
        except Exception as e:  # noqa: BLE001
            log(f"sync skipped: {e}")
        st0 = load(STATE, {"reciters": {}})
        for item in list(st0.get("replace_queue", [])):  # e.g. [["yasser-aldosari", 3]]
            rid, n = item
            try:
                _run_single(rid, int(n), True)
            except (SystemExit, youtube.QuotaExceeded):
                break
            st1 = load(STATE, {"reciters": {}})
            st1["replace_queue"] = [x for x in st1.get("replace_queue", []) if x != item]
            save(STATE, st1)
            commit(f"replace queue done {rid} {n}")
        if a.count:
            run_daily(a.count, a.reciter or None, _pub_at(a))
            publish_shorts(load(SETTINGS, {}))
        else:  # scheduled: top up to daily_count within a rolling 24h window
            st = load(STATE, {"reciters": {}})
            cut = dt.datetime.now(dt.timezone.utc).timestamp() - 86400
            recent, sids = 0, shorts_ids()
            for rs in st.get("reciters", {}).values():
                for e in rs.get("surahs", {}).values():
                    try:
                        if e.get("video_id") and e["video_id"] not in sids and \
                                dt.datetime.fromisoformat(e["at"].replace("Z", "+00:00")).timestamp() > cut:
                            recent += 1
                    except Exception:  # noqa: BLE001
                        pass
            # public Shorts share the channel's upload limit: count Shorts published in the last 24h, and keep
            # the rest of today's Shorts quota (settings.shorts.daily) free for them
            pend, s24 = 0, 0
            try:
                sh = load(ROOT / "state" / "shorts.json", {"published": []})
                s24 = sum(1 for x in sh.get("published", []) if x.get("video_id") and
                          dt.datetime.fromisoformat(x["at"].replace("Z", "+00:00")).timestamp() > cut)
                log(f"Shorts in last 24h: {s24} (not counted against the reciters' daily quota)")
            except Exception as e:  # noqa: BLE001
                log(f"shorts count skipped: {e}")
            daily = int(settings.get("daily_count", 8))  # fixed khatma quota (8); never auto-raised
            # surplus rule: khatma quota full AND Shorts quota full in 24h with no YouTube limit stop -> YouTube allows
            # more -> the extra capacity goes to Shorts (shorts.daily += shorts_step, up to shorts_max)
            hit_limit = any(r.get("stopped") and r.get("at", "") > dt.datetime.fromtimestamp(cut, dt.timezone.utc).isoformat()
                            for r in st.get("runs", {}).values())
            sc = settings.setdefault("shorts", {})
            sdaily = int(sc.get("daily", 2))
            if recent >= daily and s24 >= sdaily and not hit_limit and sdaily < int(sc.get("max", 20)):
                sdaily += int(sc.get("step", 1))
                sc["daily"] = sdaily
                save(SETTINGS, settings)
                note(f"الفائض من حد يوتيوب يذهب للشورتس: العدد اليومي للشورتس صار {sdaily}")
                commit(f"surplus to Shorts: shorts.daily {sdaily}")
            left = daily - recent  # reciters first: Shorts never take the long videos' share
            log(f"published in last 24h: {recent}; remaining today: {max(left, 0)}")
            if left <= 0:
                note(f"اكتمل العدد اليومي ({recent} خلال آخر 24 ساعة) — لا نشر في هذا التشغيل")
            if left > 0:
                run_daily(left, a.reciter or None, _pub_at(a))
            publish_shorts(settings)  # after the khatma batch (or when today's khatma quota is already full)
    elif a.mode == "single":
        for n in [int(x) for x in str(a.surah).split(",") if x.strip()]:
            run_single(a.reciter, n, a.replace.lower() == "true")
    elif a.mode == "test":
        run_test(a.reciter)
    elif a.mode == "sync":
        run_sync()
    elif a.mode == "audit":
        run_audit(a.reciter)
    elif a.mode == "delete":  # --reciter carries comma-separated video ids of failed uploads
        yt = youtube.client()
        for vid in [x for x in a.reciter.split(",") if x]:
            youtube.delete_video(yt, vid)
            log(f"deleted {vid}")
    elif a.mode == "update_meta":
        run_update_meta(a.reciter)
    elif a.mode == "promote":
        run_promote(a.reciter, int(a.surah))
    elif a.mode == "style_preview":  # --reciter "style|name_ar|name_en"
        st, na, ne = (a.reciter.split("|") + ["", "", ""])[:3]
        run_style_preview(st, na, ne, int(a.surah) or 1)
    elif a.mode == "preview":
        run_preview(a.reciter, int(a.surah))
    elif a.mode == "check":
        run_check()
    else:
        run_stats()


if __name__ == "__main__":
    _cli()
