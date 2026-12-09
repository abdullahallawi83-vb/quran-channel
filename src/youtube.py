"""Thin YouTube Data API wrapper: auth from GitHub secrets, resumable upload, thumbnails, playlists, stats."""
import os
import random
import time

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
RETRY_STATUS = {500, 502, 503, 504}


class QuotaExceeded(Exception):
    pass


def client():
    missing = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Missing GitHub secrets: {', '.join(missing)}")
    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"].strip(),
        client_id=os.environ["YT_CLIENT_ID"].strip(),
        client_secret=os.environ["YT_CLIENT_SECRET"].strip(),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _reason(err: HttpError) -> str:
    try:
        return err.error_details[0].get("reason", "") if err.error_details else ""
    except Exception:
        return ""


def _check_quota(err: HttpError):
    text = str(err)
    if _reason(err) in {"quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded", "rateLimitExceeded"} or \
            "exceeded the number of videos" in text or "uploadLimitExceeded" in text or "quotaExceeded" in text:
        raise QuotaExceeded("YouTube daily upload limit reached") from err


def _execute(request, tries=5):
    for attempt in range(tries):
        try:
            return request.execute()
        except HttpError as e:
            _check_quota(e)
            if e.resp.status in RETRY_STATUS and attempt < tries - 1:
                time.sleep(2 ** attempt + random.random())
                continue
            raise


def channel(yt):
    items = _execute(yt.channels().list(part="snippet,statistics", mine=True)).get("items", [])
    return items[0] if items else None


def _fit(text, limit):
    b = text.encode("utf-8")
    return text if len(b) <= limit else b[:limit].decode("utf-8", "ignore")


def upload(yt, path, title, description, tags, privacy="public"):
    body = {
        "snippet": {
            "title": title[:100],
            "description": _fit(description, 5000),
            "tags": tags,
            "categoryId": "22",
            "defaultLanguage": "ar",
            "defaultAudioLanguage": "ar",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
        },
    }
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=32 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)
    resp, attempt = None, 0
    while resp is None:
        try:
            _, resp = req.next_chunk()
        except HttpError as e:
            _check_quota(e)
            if e.resp.status in RETRY_STATUS and attempt < 8:
                attempt += 1
                time.sleep(min(60, 2 ** attempt) + random.random())
                continue
            raise
        except (ConnectionError, TimeoutError, OSError):
            if attempt < 8:
                attempt += 1
                time.sleep(min(60, 2 ** attempt))
                continue
            raise
    return resp


def set_thumbnail(yt, video_id, image_path):
    media = MediaFileUpload(str(image_path), mimetype="image/jpeg")
    return _execute(yt.thumbnails().set(videoId=video_id, media_body=media))


def ensure_playlist(yt, title, description):
    body = {"snippet": {"title": title[:150], "description": description[:5000], "defaultLanguage": "ar"},
            "status": {"privacyStatus": "public"}}
    return _execute(yt.playlists().insert(part="snippet,status", body=body))["id"]


def add_to_playlist(yt, playlist_id, video_id):
    body = {"snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
    return _execute(yt.playlistItems().insert(part="snippet", body=body))


def playlist_items(yt, playlist_id):
    out, token = [], None
    while True:
        r = _execute(yt.playlistItems().list(part="snippet", playlistId=playlist_id, maxResults=50, pageToken=token))
        out += [{"item": i["id"], "video": i["snippet"]["resourceId"]["videoId"]} for i in r.get("items", [])]
        token = r.get("nextPageToken")
        if not token:
            return out


def playlist_put(yt, playlist_id, video_id, position, item_id=None):
    """Insert (item_id None) or move an item to an exact position."""
    body = {"snippet": {"playlistId": playlist_id, "position": position,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
    if item_id:
        body["id"] = item_id
        return _execute(yt.playlistItems().update(part="snippet", body=body))
    return _execute(yt.playlistItems().insert(part="snippet", body=body))


def playlist_remove(yt, item_id):
    return _execute(yt.playlistItems().delete(id=item_id))


def video_details(yt, ids):
    out = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        resp = _execute(yt.videos().list(part="statistics,status,contentDetails", id=",".join(chunk)))
        for it in resp.get("items", []):
            st = it.get("statistics", {})
            out[it["id"]] = {
                "views": int(st.get("viewCount", 0)),
                "likes": int(st.get("likeCount", 0)),
                "comments": int(st.get("commentCount", 0)),
                "privacy": it["status"].get("privacyStatus"),
                "upload_status": it["status"].get("uploadStatus"),
                "rejection": it["status"].get("rejectionReason"),
                "blocked_in": it.get("contentDetails", {}).get("regionRestriction", {}).get("blocked", []),
            }
    return out


def delete_video(yt, video_id):
    return _execute(yt.videos().delete(id=video_id))


def update_video(yt, video_id, title, description, tags, privacy):
    body = {"id": video_id,
            "snippet": {"title": title[:100], "description": _fit(description, 5000), "tags": tags, "categoryId": "22",
                        "defaultLanguage": "ar", "defaultAudioLanguage": "ar"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True}}
    return _execute(yt.videos().update(part="snippet,status", body=body))


def update_description(yt, video_id, description):
    """Replace only the description; keeps the video's current title, tags, category and privacy."""
    cur = _execute(yt.videos().list(part="snippet", id=video_id)).get("items", [])
    if not cur:
        raise RuntimeError(f"video {video_id} not found")
    sn = cur[0]["snippet"]
    body = {"id": video_id, "snippet": {
        "title": sn["title"], "categoryId": sn.get("categoryId", "22"), "description": _fit(description, 5000),
        "tags": sn.get("tags", []), "defaultLanguage": sn.get("defaultLanguage", "ar"),
        "defaultAudioLanguage": sn.get("defaultAudioLanguage", "ar")}}
    return _execute(yt.videos().update(part="snippet", body=body))


def set_privacy(yt, video_id, privacy):
    cur = _execute(yt.videos().list(part="status", id=video_id)).get("items", [])
    if not cur:
        return None
    st = cur[0]["status"]
    st["privacyStatus"] = privacy
    return _execute(yt.videos().update(part="status", body={"id": video_id, "status": {
        "privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": st.get("embeddable", True)}}))


def list_uploads(yt, limit=500):
    ch = _execute(yt.channels().list(part="contentDetails", mine=True))["items"][0]
    pl = ch["contentDetails"]["relatedPlaylists"]["uploads"]
    out, token = [], None
    while len(out) < limit:
        r = _execute(yt.playlistItems().list(part="snippet,status", playlistId=pl, maxResults=50, pageToken=token))
        out += [{"id": i["snippet"]["resourceId"]["videoId"], "title": i["snippet"]["title"],
                 "at": i["snippet"]["publishedAt"], "privacy": i.get("status", {}).get("privacyStatus")}
                for i in r.get("items", [])]
        token = r.get("nextPageToken")
        if not token:
            break
    return out
