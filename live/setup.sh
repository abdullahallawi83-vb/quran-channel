#!/usr/bin/env bash
# One-time server setup (Ubuntu 22.04/24.04, Oracle Cloud Always Free or any VPS).
# Usage: curl -fsSL https://raw.githubusercontent.com/abdullahallawi83-vb/quran-channel/main/live/setup.sh | sudo bash -s -- YOUR_STREAM_KEY
set -euo pipefail
KEY="${1:?usage: setup.sh STREAM_KEY}"
DIR=/opt/quran-channel

apt-get update -qq
apt-get install -y -qq git ffmpeg python3-venv libraqm0 libfribidi0 >/dev/null

if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q; else git clone -q --depth 1 https://github.com/abdullahallawi83-vb/quran-channel "$DIR"; fi
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q Pillow numpy

id -u quranlive >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin quranlive
mkdir -p /var/lib/quran-live && chown quranlive /var/lib/quran-live
printf 'STREAM_KEY=%s\nLIVE_WORK=/var/lib/quran-live\n' "$KEY" > /etc/quran-live.env
chmod 600 /etc/quran-live.env

cp "$DIR/live/quran-live.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now quran-live
echo "Started. Logs: journalctl -u quran-live -f"
