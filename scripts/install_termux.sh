#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
if ! printenv PREFIX >/dev/null || [[ "$PREFIX" != /data/data/com.termux/* ]]; then
  echo 'Run this installer inside Termux.' >&2
  exit 1
fi
pkg update -y
pkg install -y python python-pillow libjpeg-turbo libwebp cloudflared ffmpeg git
task_repo="$HOME/koma-studio"
if printenv KOMA_INSTALL_DIR >/dev/null; then task_repo="$KOMA_INSTALL_DIR"; fi
if [[ ! -f "$task_repo/scripts/launch.py" ]]; then
  git clone --depth 1 https://github.com/wynx1123/moss-kaggle.git "$task_repo"
fi
cd "$task_repo"
python -m venv --system-site-packages server-data/launcher-venv
python scripts/launch.py --no-browser "$@"
