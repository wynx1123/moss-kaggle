#!/bin/bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${MOSS_DEPLOY_ROOT:-/home/ubuntu/moss}"
STAGE="$(mktemp -d)"
trap 'rm -rf -- "$STAGE"' EXIT
# Validate credentials before installing dependencies or replacing a unit.
python3 "${SCRIPT_DIR}/deploy_config.py" --root "$ROOT" --env-file "${ROOT}/.panel.env" \
    --output-dir "$STAGE"
python3 -c 'import fastapi,uvicorn,httpx,pydantic; assert int(pydantic.__version__.split(".")[0]) >= 2' 2>/dev/null || \
    pip3 install --break-system-packages -q 'fastapi>=0.115' uvicorn httpx 'pydantic>=2,<3'
python3 -c 'import kaggle' 2>/dev/null || \
    pip3 install --break-system-packages -q 'kaggle>=1.6,<2'
chmod 600 /home/ubuntu/.kaggle/kaggle.json
bash "${SCRIPT_DIR}/deploy_moss_path.sh" "$@"
