#!/bin/bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${KOMA_DEPLOY_ROOT:-/home/ubuntu/koma}"
STAGE="$(mktemp -d)"
trap 'rm -rf -- "$STAGE"' EXIT
# Validate credentials before installing dependencies or replacing a unit.
python3 "${SCRIPT_DIR}/deploy_config.py" --root "$ROOT" --env-file "${ROOT}/.panel.env" \
    --output-dir "$STAGE"
if [[ -f "${ROOT}/requirements.txt" ]]; then
    pip3 install --break-system-packages -q -r "${ROOT}/requirements.txt"
else
    python3 -c 'import fastapi,uvicorn,httpx,pydantic,multipart,PIL; assert int(pydantic.__version__.split(".")[0]) >= 2' 2>/dev/null || \
        pip3 install --break-system-packages -q 'fastapi>=0.115,<1' 'uvicorn>=0.30,<1' 'httpx>=0.27,<1' 'pydantic>=2,<3' 'anyio>=4,<5' 'websockets>=15,<17' 'requests>=2.32,<3' 'python-multipart>=0.0.9,<1' 'Pillow>=10,<12' 'imageio-ffmpeg>=0.6,<1'
fi
python3 -c 'import kaggle' 2>/dev/null || \
    pip3 install --break-system-packages -q 'kaggle>=1.6,<2'
if [[ -f "${KAGGLE_CONFIG_DIR:-/home/ubuntu/.kaggle}/kaggle.json" ]]; then
    chmod 600 "${KAGGLE_CONFIG_DIR:-/home/ubuntu/.kaggle}/kaggle.json"
fi
bash "${SCRIPT_DIR}/deploy_koma_path.sh" "$@"
