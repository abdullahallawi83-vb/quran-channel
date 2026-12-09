"""24/7 live stream: one continuous khatma (Al-Fatihah -> An-Nas, then again) with rotating reciters.

Rules (config/live.json):
  * surahs always in mushaf order; a new khatma starts after An-Nas
  * reciter picked at random per surah, never the same reciter twice in a row when switching
  * a reciter keeps the following surahs until his accumulated time passes min_seconds (Juz' Amma is short)
  * screen = Dosari's videos look: Makkah theme + falling drops loop, with reciter and surah text
    redrawn at every switch

Design: one long-lived ffmpeg encoder. Video = the drops loop (rendered once, looped forever) with the
text layer on top; the text PNG is re-read twice a second and atomically replaced on switch. Audio = raw PCM written by this script at real-time pace, so there are no timestamp joins between
surahs. If RTMP drops, only the encoder restarts; the khatma position is saved and survives reboots.

Usage:
  STREAM_KEY=xxxx python live/stream.py          # stream
  python live/stream.py --check                  # show each reciter's audio source and coverage
  python live/stream.py --plan 40                # print the next 40 items without streaming
"""
import argparse
import json
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

CONFIG = Path(os.environ.get("LIVE_CONFIG", ROOT / "config" / "live.json"))
SURAHS = {s["n"]: s for s in json.loads((ROOT / "data" / "surahs.json").read_text(encoding="utf-8"))}
WORK = Path(os.environ.get("LIVE_WORK", ROOT / "live" / "work"))
STATE = WORK / "state.json"
SOURCES = WORK / "sources.json"
OVERLAY = WORK / "overlay.png"
BG_LOOP = WORK / "bg_loop.mp4"
RATE, CH = 44100, 2
BPS = RATE * CH * 2  # bytes per second of s16le
UA = {"User-Agent": "quran-channel-live/1.0"}


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def save_json(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.load(r)


# ---------------------------------------------------------------- sources
def archive_files(archive_id):
    meta = get_json(f"https://archive.org/metadata/{urllib.parse.quote(archive_id)}")
    found = {}
    for f in meta.get("files", []):
        name = f.get("name", "")
        m = re.match(r"^(\d{3})(?!\d)", Path(name).name)
        if not name.lower().endswith(".mp3") or not m:
            continue
        n = int(m.group(1))
        if 1 <= n <= 114 and (n not in found or f.get("source") == "original"):
            found[n] = f"https://archive.org/download/{urllib.parse.quote(archive_id)}/{urllib.parse.quote(name)}"
    return found


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def mp3quran_files(name):
    """Fallback when no archive.org item is set: Hafs murattal, complete mushaf, matched by Arabic name."""
    for rec in get_json("https://www.mp3quran.net/api/v3/reciters?language=ar")["reciters"]:
        if _norm(name) not in _norm(rec["name"]):
            continue
        for m in rec.get("moshaf", []):
            if m.get("rewaya_id") == 1 and "مرتل" in m.get("name", ""):
                return {int(n): f"{m['server']}{int(n):03d}.mp3" for n in str(m["surah_list"]).split(",") if n.strip()}
    return {}


def resolve_sources(cfg, max_age=24 * 3600):
    """reciter id -> {surah: url}. archive.org first; mp3quran.net only if the archive item is unset or incomplete."""
    cache = load_json(SOURCES, {})
    if cache and time.time() - cache.get("_at", 0) < max_age and \
            all(r["id"] in cache for r in cfg["reciters"]):
        return {k: {int(n): u for n, u in v["files"].items()} for k, v in cache.items() if k != "_at"}
    out = {"_at": time.time()}
    for r in cfg["reciters"]:
        files, src = {}, ""
        if r.get("archive_id"):
            try:
                files, src = archive_files(r["archive_id"]), "archive.org/" + r["archive_id"]
            except Exception as e:  # noqa: BLE001
                log(f"archive.org {r['id']}: {e}")
        if len(files) < 114 and r.get("mp3quran"):
            try:
                alt = mp3quran_files(r["mp3quran"])
                if len(alt) > len(files):
                    files, src = alt, "mp3quran.net"
            except Exception as e:  # noqa: BLE001
                log(f"mp3quran {r['id']}: {e}")
        old = cache.get(r["id"])
        if not files and old:  # network hiccup: keep yesterday's list
            out[r["id"]] = old
            continue
        out[r["id"]] = {"source": src, "files": {str(n): u for n, u in files.items()}}
    save_json(SOURCES, out)
    return {k: {int(n): u for n, u in v["files"].items()} for k, v in out.items() if k != "_at"}


# ---------------------------------------------------------------- planning
class Planner:
    """Decides (surah, reciter) in order. State = what is needed to continue exactly after a restart."""

    def __init__(self, cfg, avail, st):
        self.cfg, self.avail = cfg, avail
        self.ids = [r["id"] for r in cfg["reciters"]]
        self.min = float(cfg.get("min_seconds", 600))
        self.khatma = int(st.get("khatma", 1))
        self.n = int(st.get("n", 1))
        self.prev = st.get("prev")          # reciter of the item before self.n
        self.acc = float(st.get("acc", 0))  # prev reciter's accumulated seconds in his current run
        self.forced = st.get("reciter")     # reciter of self.n when resuming mid-khatma

    def choose(self, exclude=()):
        n = self.n
        ok = [i for i in self.ids if n in self.avail.get(i, {}) and i not in exclude]
        if not ok:
            return None
        if self.forced in ok:
            return self.forced
        if self.prev in ok and self.acc < self.min:
            return self.prev
        fresh = [i for i in ok if i != self.prev]
        return random.choice(fresh or ok)

    def commit(self, rid, seconds):
        """Item (self.n, rid) is ready; advance. Returns the state to persist when this item starts playing."""
        before = {"khatma": self.khatma, "n": self.n, "reciter": rid, "prev": self.prev, "acc": self.acc}
        self.acc = self.acc + seconds if rid == self.prev else seconds
        self.prev, self.forced = rid, None
        self.n += 1
        if self.n > 114:
            self.n, self.khatma = 1, self.khatma + 1
        return before


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1",
                          str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def download(url, dest):
    tmp = Path(str(dest) + ".part")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    if tmp.stat().st_size < 10_000:
        raise IOError("file too small")
    secs = duration(tmp)  # also validates the file decodes
    os.replace(tmp, dest)
    return secs


def producer(cfg, planner, avail, q, stop):
    """Downloads ahead, in order. Never skips a surah: if a reciter's file fails, another reciter reads it."""
    by_id = {r["id"]: r for r in cfg["reciters"]}
    while not stop.is_set():
        tried = []
        while not stop.is_set():
            rid = planner.choose(exclude=tried)
            if rid is None:
                log(f"surah {planner.n}: no reciter available, retrying in 30s")
                tried = []
                time.sleep(30)
                continue
            dest = WORK / f"{rid}-{planner.n:03d}.mp3"
            try:
                secs = duration(dest) if dest.exists() else download(avail[rid][planner.n], dest)
                break
            except Exception as e:  # noqa: BLE001
                log(f"download {rid} {planner.n:03d}: {e}")
                dest.unlink(missing_ok=True)
                tried.append(rid)
                planner.forced = None
        else:
            return
        n = planner.n
        st = planner.commit(rid, secs)
        q.put({"n": n, "r": by_id[rid], "file": dest, "secs": secs, "state": st})  # blocks while 2 are ready


# ---------------------------------------------------------------- output
def make_background(cfg):
    """Theme + drops loop without text, same renderer and density as the published videos. Rendered once."""
    if BG_LOOP.exists():
        return
    import render
    from PIL import Image
    bg = WORK / "bg.jpg"
    render.cover(Image.open(render.THEME).convert("RGB")).save(bg, quality=95)
    log("rendering background loop (one time)")
    tmp = WORK / "bg_loop.tmp.mp4"
    render.make_loop(bg, tmp, float(cfg.get("effect_density", 0.6)))
    os.replace(tmp, BG_LOOP)


def make_card(cfg, r, n):
    """Text layer only (reciter + surah + watermark), channel card layout, transparent elsewhere."""
    import render
    s = SURAHS[n]
    photo = next((p for p in (ROOT / "reciters" / r["id"]).glob("photo.*")), None) if r.get("photo", True) else None
    tmp = WORK / "overlay.next.png"
    render.make_card(s["ar"], s["en"], r["name_ar"], r["name_en"], WORK / "card.jpg", photo, None,
                     watermark=bool(cfg.get("watermark", True)), overlay_out=tmp)
    os.replace(tmp, OVERLAY)  # the encoder re-reads this file


def encoder_cmd(cfg, key):
    v, a = cfg.get("video", {}), cfg.get("audio", {})
    fps, br = int(v.get("fps", 24)), v.get("bitrate", "4000k")
    kbps = int(re.sub(r"\D", "", br))
    return ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
            "-re", "-stream_loop", "-1", "-thread_queue_size", "64", "-i", str(BG_LOOP),
            "-re", "-thread_queue_size", "64", "-f", "image2", "-loop", "1", "-framerate", "2", "-i", str(OVERLAY),
            "-thread_queue_size", "512", "-f", "s16le", "-ar", str(RATE), "-ac", str(CH), "-i", "pipe:0",
            "-filter_complex", f"[0:v][1:v]overlay=0:0,scale={v.get('width', 1920)}:{v.get('height', 1080)},"
                               f"fps={fps},format=yuv420p[v]",
            "-map", "[v]", "-map", "2:a",
            "-c:v", "libx264", "-preset", v.get("preset", "veryfast"),
            "-r", str(fps), "-g", str(fps * 2), "-keyint_min", str(fps * 2), "-sc_threshold", "0",
            "-b:v", br, "-maxrate", br, "-bufsize", f"{kbps * 2}k", "-x264-params", "nal-hrd=cbr",
            "-c:a", "aac", "-b:a", a.get("bitrate", "128k"), "-ar", str(RATE),
            "-f", "flv", os.environ.get("LIVE_OUT") or f"{cfg.get('rtmp_url', 'rtmp://a.rtmp.youtube.com/live2').rstrip('/')}/{key}"]


class Output:
    """Real-time PCM writer into the encoder; restarts the encoder if the connection drops."""
    LEAD = 0.5  # seconds of audio kept ahead of the wall clock

    def __init__(self, cfg, key):
        self.cfg, self.key, self.proc = cfg, key, None
        self.start()

    def start(self):
        if self.proc:
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass
        self.proc = subprocess.Popen(encoder_cmd(self.cfg, self.key), stdin=subprocess.PIPE)
        self.t0, self.sent = time.monotonic(), 0
        log("encoder started")

    def write(self, chunk):
        while True:
            try:
                if self.proc.poll() is not None:
                    raise BrokenPipeError("encoder exited")
                self.proc.stdin.write(chunk)
                break
            except (BrokenPipeError, OSError) as e:
                log(f"encoder down ({e}); restarting in 5s")
                time.sleep(5)
                self.start()
        self.sent += len(chunk)
        ahead = self.sent / BPS - (time.monotonic() - self.t0)
        if ahead > self.LEAD:
            time.sleep(ahead - self.LEAD)
        elif ahead < -3:  # fell behind (slow disk/CPU): re-anchor instead of bursting
            self.t0 = time.monotonic() - self.sent / BPS

    def silence(self, seconds):
        step = int(BPS * 0.1) // 4 * 4
        for _ in range(int(seconds * 10)):
            self.write(b"\0" * step)


def play(cfg, out, item):
    af = ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"] if cfg.get("audio", {}).get("loudnorm", True) else []
    dec = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(item["file"]),
                            *af, "-f", "s16le", "-ar", str(RATE), "-ac", str(CH), "pipe:1"], stdout=subprocess.PIPE)
    while chunk := dec.stdout.read(BPS // 10 // 4 * 4):
        out.write(chunk)
    dec.wait()


def run(args):
    cfg = load_json(CONFIG, {})
    WORK.mkdir(parents=True, exist_ok=True)
    key = os.environ.get("STREAM_KEY", "").strip()
    if not key:
        raise SystemExit("STREAM_KEY is not set")
    avail = resolve_sources(cfg)
    st = load_json(STATE, {})
    planner = Planner(cfg, avail, st.get("resume", {}))
    log(f"resume: khatma {planner.khatma}, surah {planner.n}, reciter {planner.forced or '-'}")
    q, stop = queue.Queue(maxsize=2), threading.Event()
    threading.Thread(target=producer, args=(cfg, planner, avail, q, stop), daemon=True).start()
    make_background(cfg)
    first = q.get()
    make_card(cfg, first["r"], first["n"])
    out = Output(cfg, key)
    item, last_file = first, None
    while True:
        save_json(STATE, {"resume": item["state"], "now": {
            "khatma": item["state"]["khatma"], "surah": item["n"], "surah_ar": SURAHS[item["n"]]["ar"],
            "reciter": item["r"]["id"], "reciter_ar": item["r"]["name_ar"], "seconds": round(item["secs"]),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}})
        log(f"▶ khatma {item['state']['khatma']} | {item['n']:03d} {SURAHS[item['n']]['ar']} | "
            f"{item['r']['name_ar']} | {item['secs'] / 60:.1f} min")
        if last_file and last_file != item["file"]:
            last_file.unlink(missing_ok=True)
        play(cfg, out, item)
        last_file = item["file"]
        nxt = None
        while nxt is None:
            try:
                nxt = q.get(timeout=0.2)
            except queue.Empty:
                out.silence(0.2)  # keep the stream alive while the next file finishes downloading
        make_card(cfg, nxt["r"], nxt["n"])
        out.silence(float(cfg.get("gap_seconds", 1.5)))
        item = nxt


def check():
    cfg = load_json(CONFIG, {})
    WORK.mkdir(parents=True, exist_ok=True)
    SOURCES.unlink(missing_ok=True)
    avail = resolve_sources(cfg)
    src = load_json(SOURCES, {})
    for r in cfg["reciters"]:
        have = avail.get(r["id"], {})
        miss = [n for n in range(1, 115) if n not in have]
        log(f"{r['name_ar']}: {len(have)}/114 from {src.get(r['id'], {}).get('source') or 'none'}"
            + (f" | missing {miss[:15]}" if miss else ""))


def plan(count):
    """Dry run of the selection rules with real durations unknown: assumes 3 min per surah after 77."""
    cfg = load_json(CONFIG, {})
    est = {n: (90 if n > 77 else 900) for n in range(1, 115)}
    avail = {r["id"]: {n: "" for n in range(1, 115)} for r in cfg["reciters"]}
    p = Planner(cfg, avail, {"n": int(os.environ.get("PLAN_FROM", 1))})
    for _ in range(count):
        rid, n = p.choose(), p.n
        p.commit(rid, est[n])
        print(f"{n:03d} {SURAHS[n]['ar']:<10} {rid:<16} run={p.acc / 60:.1f}m")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--plan", type=int, default=0)
    a = ap.parse_args()
    if a.check:
        check()
    elif a.plan:
        plan(a.plan)
    else:
        run(a)
