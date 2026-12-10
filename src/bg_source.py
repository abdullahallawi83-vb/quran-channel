"""Free background videos: Pixabay API (PIXABAY_API_KEY, preferred; Pexels stopped issuing new keys) or Pexels API
(PEXELS_API_KEY). Landscape 4K clips are center-cropped to 9:16.

background spec in config/short_publish.json:
  "assets/..."            local file
  "pexels:<category>"     search by category (CATEGORIES), pick the best unused portrait clip
Each clip is turned into a seamless loop (1 s crossfade) and cached under bg_cache/ (not committed).
"""
import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "bg_cache"
CATEGORIES = {
    "makkah": ["kaaba", "mecca", "makkah", "masjid al haram"],
    "madinah": ["medina", "madinah", "masjid nabawi"],
    "rain_forest": ["rain forest", "rainy forest"],
    "rain_city": ["rain city night", "rainy street"],
    "rain_plains": ["rain green field", "rain meadow"],
    "rain_mountains": ["rain mountains", "misty mountains rain"],
    "clouds": ["clouds timelapse", "sky timelapse", "clouds aerial"],
    "sea_sunset": ["ocean sunset", "sea horizon sunset"],
    "sea_sunrise": ["sea sunrise", "ocean sunrise"],
    "nature": ["waterfall aerial", "mountains drone", "waterfall", "valley aerial", "river drone", "mountains timelapse"],
}
# a clip must carry at least one of these tags (search results alone are not reliable)
MUST = {"makkah": ("mecca", "makkah", "kaaba", "haram"), "madinah": ("medina", "madinah", "nabawi", "prophet's mosque"),
        "rain_forest": ("rain",), "rain_city": ("rain",), "rain_plains": ("rain",), "rain_mountains": ("rain",),
        "clouds": ("cloud",), "sea_sunset": ("sunset",), "sea_sunrise": ("sunrise",),
        "nature": ("waterfall", "mountain", "river", "valley", "lake", "forest")}
PEOPLE_WORDS = ("people", "person", "man", "woman", "girl", "boy", "couple", "crowd", "surfer", "tourist")


def _api(query, page=1):
    url = "https://api.pexels.com/videos/search?" + urllib.parse.urlencode(
        {"query": query, "orientation": "portrait", "size": "medium", "per_page": 40, "page": page})
    req = urllib.request.Request(url, headers={"Authorization": os.environ["PEXELS_API_KEY"],
                                               "User-Agent": "quran-channel"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def _best_file(v):
    files = [f for f in v.get("video_files", []) if f.get("width") and f.get("height")
             and f["height"] > f["width"] and f["width"] >= 1080 and f.get("file_type") == "video/mp4"]
    return min(files, key=lambda f: f["width"]) if files else None  # smallest file that is still >= 1080 wide


def pick(category, used, no_people=True):
    """Return (video_id, file_url, credit) of the best unused clip for the category."""
    for q in CATEGORIES.get(category, [category.replace("_", " ")]):
        for v in _api(q).get("videos", []):
            if v["id"] in used or not 8 <= v.get("duration", 0) <= 60:
                continue
            slug = v.get("url", "").lower()
            if no_people and any(w in slug for w in PEOPLE_WORDS) and not category.startswith(("makkah", "madinah")):
                continue
            f = _best_file(v)
            if f:
                return v["id"], f["link"], f"{v.get('user', {}).get('name', 'Pexels')} – Pexels"
    raise SystemExit(f"no suitable Pexels clip for {category}")


MAX_MB = 400  # refuse very large originals (some 4K/8K files); the clip is then skipped


def download(req, path):
    with urllib.request.urlopen(req, timeout=300) as r:
        size = int(r.headers.get("Content-Length") or 0)
        if size > MAX_MB * 1024 * 1024:
            raise RuntimeError(f"file too large ({size >> 20} MB)")
        with open(path, "wb") as f:
            got = 0
            while chunk := r.read(1 << 20):
                got += len(chunk)
                if got > MAX_MB * 1024 * 1024:
                    raise RuntimeError("file too large")
                f.write(chunk)


def make_loop(src, out):
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", str(src)], capture_output=True, text=True, check=True).stdout)
    d = min(d, 20.0)  # 20 s loop is plenty and keeps 4K decoding fast
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-i", str(src), "-filter_complex",
                    f"[0:v]trim=1:{d},setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=increase,"
                    f"crop=1080:1920,fps=30[a];[1:v]trim=0:1,setpts=PTS-STARTPTS,scale=1080:1920:"
                    f"force_original_aspect_ratio=increase,crop=1080:1920,fps=30[b];"
                    f"[a][b]xfade=transition=fade:duration=1:offset={d - 2:.3f}[v]",
                    "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", str(out)], check=True)
    Path(src).unlink(missing_ok=True)  # raw (possibly 4K) download is not kept


def _pixabay(query):
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(
        {"key": os.environ["PIXABAY_API_KEY"], "q": query, "per_page": 50, "safesearch": "true"})
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "quran-channel"}), timeout=60) as r:
        return json.loads(r.read())


def pick_pixabay(category, used, no_people=True):
    for q in CATEGORIES.get(category, [category.replace("_", " ")]):
        for v in _pixabay(q).get("hits", []):
            vid = f"pixabay-{v['id']}"
            if vid in used or not 8 <= v.get("duration", 0) <= 60:
                continue
            if v.get("type", "film") != "film":  # real footage only, no animations/3D
                continue
            tags = v.get("tags", "").lower()
            if not any(w in tags for w in MUST.get(category, ())) and category in MUST:
                continue
            if no_people and any(w in tags for w in PEOPLE_WORDS) and not category.startswith(("makkah", "madinah")):
                continue
            files = [f for f in v.get("videos", {}).values() if f.get("url") and f.get("width")]
            # 9:16 crop needs >= 1080 px wide crop: portrait >= 1080 wide, or landscape >= 3840 wide (4K)
            ok = [f for f in files if ((f["height"] > f["width"] and f["width"] >= 1080) or f["width"] >= 3840)
                  and (f.get("size") or 0) <= 150 * 1024 * 1024]
            if ok:
                f = min(ok, key=lambda f: (f["width"] > f["height"], f.get("size") or 0))  # portrait first, smallest
                return vid, f["url"], f"{v.get('user', 'Pixabay')} – Pixabay"
    raise SystemExit(f"no suitable Pixabay clip for {category}")


def resolve(spec, used):
    """-> (path to loop video, info dict or None)."""
    if ":" not in spec:
        return ROOT / spec, None
    if spec.startswith("pexels:") and spec.split(":", 1)[1].isdigit():  # user-picked clip by id
        vid = spec.split(":", 1)[1]
        CACHE.mkdir(exist_ok=True)
        raw, loop = CACHE / f"pexels-{vid}.mp4", CACHE / f"pexels-{vid}_loop.mp4"
        try:
            if not loop.exists():
                req = urllib.request.Request(f"https://www.pexels.com/download/video/{vid}/",
                                             headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) quran-channel"})
                download(req, raw)
                make_loop(raw, loop)
            return loop, {"source": "pexels", "id": f"pexels-{vid}", "credit": "Pexels"}
        except Exception as e:  # noqa: BLE001
            print(f"pexels {vid} download failed ({e}) -> stock:nature", flush=True)
            spec = "stock:nature"
    cat = spec.split(":", 1)[1]  # "stock:<category>" (any provider) or legacy "pexels:<category>"
    if os.environ.get("PIXABAY_API_KEY"):
        try:
            vid, link, credit = pick_pixabay(cat, used)
        except SystemExit as e:
            print(f"{e} -> fallback stock:nature", flush=True)
            vid, link, credit = pick_pixabay("nature", used)
    elif os.environ.get("PEXELS_API_KEY"):
        vid, link, credit = pick(cat, used)
    else:
        raise RuntimeError("no stock video API key (PIXABAY_API_KEY)")
    CACHE.mkdir(exist_ok=True)
    raw, loop = CACHE / f"{vid}.mp4", CACHE / f"{vid}_loop.mp4"  # bg_cache/ is never committed
    if not loop.exists():
        download(urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0 (quran-channel)"}), raw)
        make_loop(raw, loop)
    return loop, {"source": credit.rsplit(" ", 1)[-1].lower(), "category": cat, "id": vid, "credit": credit}
