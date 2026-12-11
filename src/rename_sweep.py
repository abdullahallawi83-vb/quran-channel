"""One-time sweep: remove the old channel name / handle from titles + descriptions of already published
videos (long + Shorts) and from playlist titles/descriptions. Only text changes; nothing else is touched.

Quota-safe: at most MAX_UPDATES edits per run (videos.update = 50 units); progress in state/rename_sweep.json.
Exit 3 = work left (the workflow re-runs itself later).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline  # noqa: E402
import youtube  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "state" / "rename_sweep.json"
MAX_UPDATES = 20  # 20 x 50 units per run, ~4 runs a day: leaves the API quota to the uploads
log = pipeline.log

REPL = [  # order matters
    ("@AlQuranKamel", "@AlQuranAlSawti"),
    ("AlQuranKamel", "AlQuranAlSawti"),
    ("«قناة القرآن الكريم كاملاً»", "«القرآن الصوتي»"),
    ("قناة القرآن الكريم كاملاً", "القرآن الصوتي"),
    ("القرآن_الكريم_كاملاً", "القرآن_الصوتي"),
    ("القرآن الكريم كاملاً بأصوات جميع القرّاء", "تلاوات القرآن الكريم بأصوات جميع القرّاء"),
]
PLAYLIST_TITLE = re.compile(r"^القرآن الكريم كاملاً الشيخ (.+?) - Full Quran – Sheikh (.+)$")


def fix(text, title=False):
    out = text or ""
    if title:
        m = PLAYLIST_TITLE.match(out)
        if m:
            out = f"الشيخ {m.group(1)} – تلاوة القرآن الكريم | Sheikh {m.group(2)} – Full Quran"
    for a, b in REPL:
        out = out.replace(a, b)
    out = out.replace("القرآن الكريم كاملاً", "القرآن الكريم")  # any remaining form of the old name
    return out


def quota_hit(e):
    return isinstance(e, youtube.QuotaExceeded) or "quota" in str(e).lower()


def main():
    st = pipeline.load(OUT, {"done": [], "changed": [], "playlists_done": False})
    done = set(st["done"])
    yt = youtube.client()
    budget, ids = MAX_UPDATES, None
    try:
        if not st.get("playlists_done"):
            req = yt.playlists().list(part="snippet", mine=True, maxResults=50)
            while req is not None:
                resp = req.execute()
                for p in resp.get("items", []):
                    sn = p["snippet"]
                    t, d = fix(sn["title"], title=True), fix(sn.get("description", ""))
                    if (t, d) != (sn["title"], sn.get("description", "")):
                        yt.playlists().update(part="snippet", body={"id": p["id"], "snippet": {
                            "title": t[:150], "description": d[:5000],
                            "defaultLanguage": sn.get("defaultLanguage", "ar")}}).execute()
                        budget -= 1
                        st["changed"].append({"playlist": p["id"], "title": t})
                        log(f"playlist: {sn['title']} -> {t}")
                req = yt.playlists().list_next(req, resp)
            st["playlists_done"] = True

        uploads = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0][
            "contentDetails"]["relatedPlaylists"]["uploads"]
        ids, req = [], yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50)
        while req is not None:
            resp = req.execute()
            ids += [i["contentDetails"]["videoId"] for i in resp.get("items", [])]
            req = yt.playlistItems().list_next(req, resp)
        todo = [v for v in ids if v not in done]
        log(f"videos: {len(ids)} total, {len(todo)} not checked yet")
        for i in range(0, len(todo), 50):
            for v in yt.videos().list(part="snippet", id=",".join(todo[i:i + 50])).execute().get("items", []):
                sn = v["snippet"]
                t, d = fix(sn["title"]), fix(sn.get("description", ""))
                if (t, d) != (sn["title"], sn.get("description", "")):
                    if budget <= 0:
                        raise StopIteration
                    body = {"id": v["id"], "snippet": {
                        "title": t[:100], "description": d[:5000], "categoryId": sn.get("categoryId", "22"),
                        "tags": sn.get("tags", []), "defaultLanguage": sn.get("defaultLanguage", "ar"),
                        "defaultAudioLanguage": sn.get("defaultAudioLanguage", "ar")}}
                    yt.videos().update(part="snippet", body=body).execute()
                    budget -= 1
                    st["changed"].append({"video": v["id"], "title": t})
                    log(f"video {v['id']}: updated")
                done.add(v["id"])
    except StopIteration:
        log("update budget for this run used; continuing next run")
    except Exception as e:  # noqa: BLE001
        if not quota_hit(e):
            raise
        log(f"quota reached ({e}); continuing next run")
    st["done"] = sorted(done)
    st["at"] = pipeline.now()
    st["remaining"] = None if ids is None else len([v for v in ids if v not in done])
    pipeline.save(OUT, st)
    pipeline.commit("rename sweep progress")
    log(f"remaining unchecked videos: {st['remaining']}; changed so far: {len(st['changed'])}")
    return 3 if st["remaining"] is None or st["remaining"] > 0 or not st.get("playlists_done") else 0


if __name__ == "__main__":
    sys.exit(main())
