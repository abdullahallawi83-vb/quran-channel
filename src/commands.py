"""Dashboard commands arrive as GitHub issues opened by the repo owner (no token needed in the browser).

Titles:
  cmd: add <id>            body: ```json {...reciter} ```  + images (1st = photo, 2nd = theme)
  cmd: update <id>         same as add; missing fields keep their value
  cmd: photo <id>          images (1st = photo, 2nd = theme)
  cmd: start <id> | cmd: pause <id>
  cmd: settings            body: ```json {...settings} ```
  cmd: run <mode> [reciter] [surah]
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "reciters.json"
SETTINGS = ROOT / "config" / "settings.json"
ALLOWED_RECITER_KEYS = {"name_ar", "name_en", "archive_id", "bio_ar", "bio_en", "effect", "density", "keep_copy",
                        "add_basmala", "basmala_end", "tags_ar_extra", "tags_en_extra", "riwayah_ar", "riwayah_en"}
ALLOWED_SETTINGS = {"daily_count", "privacy", "description_footer", "title_prefix", "order"}
MODES = {"daily", "single", "test", "stats", "check", "preview", "promote", "update_meta"}


def load(p, d):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else d


def save(p, o):
    p.write_text(json.dumps(o, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def body_json(body):
    m = re.search(r"```json\s*(\{.*?\})\s*```", body, re.S)
    return json.loads(m.group(1)) if m else {}


def images(body):
    urls = re.findall(r"!\[[^\]]*\]\((https://[^)\s]+)\)", body)
    urls += re.findall(r'<img[^>]+src="(https://[^"]+)"', body)
    return urls


def fetch(url, dest):
    subprocess.run(["curl", "-sSfL", "--max-time", "60", "-o", str(dest), url], check=True)
    from PIL import Image
    im = Image.open(dest).convert("RGB")
    out = dest.with_suffix(".jpg")
    im.save(out, quality=92)
    if out != dest:
        dest.unlink(missing_ok=True)
    return out


def save_images(rid, body):
    d = ROOT / "reciters" / rid
    d.mkdir(parents=True, exist_ok=True)
    got = []
    for i, url in enumerate(images(body)[:2]):
        name = "photo" if i == 0 else "theme"
        for old in d.glob(f"{name}.*"):
            old.unlink()
        fetch(url, d / f"{name}.img")
        got.append(name)
    return got


def run(title, body):
    parts = title.split()
    if len(parts) < 2 or parts[0] != "cmd:":
        return "ليس أمراً للوحة."
    op, args = parts[1], parts[2:]
    cfg = load(CONFIG, [])
    if op in ("add", "update"):
        rid = re.sub(r"[^a-z0-9-]", "", (args[0] if args else "").lower())
        if not rid:
            return "معرّف القارئ مفقود."
        data = {k: v for k, v in body_json(body).items() if k in ALLOWED_RECITER_KEYS}
        cur = next((r for r in cfg if r["id"] == rid), None)
        if op == "add" and cur:
            return f"القارئ {rid} موجود مسبقاً."
        if op == "update" and not cur:
            return f"القارئ {rid} غير موجود."
        if cur:
            cur.update(data)
        else:
            for k in ("name_ar", "name_en", "archive_id"):
                if not data.get(k):
                    return f"الحقل {k} مطلوب."
            cfg.append({"id": rid, **data, "status": "new"})
        save(CONFIG, cfg)
        got = save_images(rid, body)
        return f"تم حفظ القارئ {rid}" + (f" مع: {', '.join(got)}" if got else " (بدون صور جديدة)") + "."
    if op == "photo":
        rid = args[0]
        if not any(r["id"] == rid for r in cfg):
            return f"القارئ {rid} غير موجود."
        got = save_images(rid, body)
        return f"تم حفظ: {', '.join(got)}." if got else "لم أجد صورة في الرسالة."
    if op in ("start", "pause"):
        rid = args[0]
        r = next((x for x in cfg if x["id"] == rid), None)
        if not r:
            return f"القارئ {rid} غير موجود."
        r["status"] = "approved" if op == "start" else "paused"
        save(CONFIG, cfg)
        return f"الحملة {'بدأت' if op == 'start' else 'توقفت'}: {r['name_ar']}."
    if op == "settings":
        st = load(SETTINGS, {})
        st.update({k: v for k, v in body_json(body).items() if k in ALLOWED_SETTINGS})
        save(SETTINGS, st)
        return "تم حفظ الإعدادات."
    if op == "run":
        mode = args[0] if args else ""
        if mode not in MODES:
            return f"وضع غير معروف: {mode}"
        cmd = ["gh", "workflow", "run", "pipeline.yml", "-f", f"mode={mode}"]
        if len(args) > 1:
            cmd += ["-f", f"reciter={args[1]}"]
        if len(args) > 2:
            cmd += ["-f", f"surah={args[2]}"]
        if len(args) > 3 and args[3] == "replace":
            cmd += ["-f", "replace=true"]
        subprocess.run(cmd, cwd=ROOT, check=True)
        return f"بدأ التشغيل: {mode} {' '.join(args[1:])}"
    return f"أمر غير معروف: {op}"


if __name__ == "__main__":
    msg = run(os.environ.get("ISSUE_TITLE", ""), os.environ.get("ISSUE_BODY", ""))
    print(msg)
    Path(os.environ.get("RESULT_FILE", "/tmp/result.txt")).write_text(msg, encoding="utf-8")
    sys.exit(0)
