"""Free portrait background videos from the Pexels API (key: PEXELS_API_KEY, decrypted from config/vault in Actions).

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
    "makkah": ["rainfall makkah", "makkah kaaba", "masjid al haram"],
    "madinah": ["madinah", "masjid nabawi", "medina mosque"],
    "rain_forest": ["rain forest", "rainy forest"],
    "rain_city": ["rain city night", "rainy street"],
    "rain_plains": ["rain green field", "rain meadow"],
    "rain_mountains": ["rain mountains", "misty mountains rain"],
    "clouds": ["clouds timelapse", "sky clouds"],
    "sea_sunset": ["ocean sunset", "sea horizon sunset"],
    "sea_sunrise": ["sea sunrise", "ocean sunrise"],
    "nature": ["waterfall", "mountains aerial", "river forest", "valley aerial"],
}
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


def make_loop(src, out):
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", str(src)], capture_output=True, text=True, check=True).stdout)
    d = min(d, 30.0)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-i", str(src), "-filter_complex",
                    f"[0:v]trim=1:{d},setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=increase,"
                    f"crop=1080:1920,fps=30[a];[1:v]trim=0:1,setpts=PTS-STARTPTS,scale=1080:1920:"
                    f"force_original_aspect_ratio=increase,crop=1080:1920,fps=30[b];"
                    f"[a][b]xfade=transition=fade:duration=1:offset={d - 2:.3f}[v]",
                    "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", str(out)], check=True)


def resolve(spec, used):
    """-> (path to loop video, info dict or None)."""
    if not spec.startswith("pexels:"):
        return ROOT / spec, None
    if not os.environ.get("PEXELS_API_KEY"):
        raise RuntimeError("PEXELS_API_KEY missing")
    cat = spec.split(":", 1)[1]
    vid, link, credit = pick(cat, used)
    CACHE.mkdir(exist_ok=True)
    raw, loop = CACHE / f"pexels_{vid}.mp4", CACHE / f"pexels_{vid}_loop.mp4"
    if not loop.exists():
        req = urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0 (quran-channel)"})
        with urllib.request.urlopen(req, timeout=300) as r:
            raw.write_bytes(r.read())
        make_loop(raw, loop)
    return loop, {"source": "pexels", "category": cat, "id": vid, "credit": credit}
