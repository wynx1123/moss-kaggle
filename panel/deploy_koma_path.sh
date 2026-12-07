#!/bin/bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${KOMA_DEPLOY_ROOT:-/home/ubuntu/koma}"
ENV_FILE="${ROOT}/.panel.env"
UNIT_FILE="/etc/systemd/system/koma-panel.service"
STAGE="$(mktemp -d)"
trap 'rm -rf -- "$STAGE"' EXIT

# Fail before changing the service if required credentials are missing.
python3 "${SCRIPT_DIR}/deploy_config.py" --root "$ROOT" --env-file "$ENV_FILE" \
    --unit-file "$UNIT_FILE" --output-dir "$STAGE"
sudo systemd-analyze verify "${STAGE}/koma-panel.service"
if [[ -f "$ENV_FILE" ]]; then cp -- "$ENV_FILE" "${STAGE}/old.env"; fi
if [[ -f "$UNIT_FILE" ]]; then sudo cp -- "$UNIT_FILE" "${STAGE}/old.service"; fi

rollback() {
    if [[ -f "${STAGE}/old.env" ]]; then
        sudo install -o ubuntu -g ubuntu -m 600 "${STAGE}/old.env" "$ENV_FILE"
    else
        sudo rm -f -- "$ENV_FILE"
    fi
    if [[ -f "${STAGE}/old.service" ]]; then
        sudo install -m 644 "${STAGE}/old.service" "$UNIT_FILE"
        sudo systemctl daemon-reload
        sudo systemctl restart koma-panel || true
    else
        sudo systemctl stop koma-panel || true
        sudo rm -f -- "$UNIT_FILE"
        sudo systemctl daemon-reload
    fi
}
trap 'rollback' ERR
sudo install -o ubuntu -g ubuntu -m 600 "${STAGE}/panel.env" "$ENV_FILE"
sudo install -m 644 "${STAGE}/koma-panel.service" "$UNIT_FILE"
sudo systemctl daemon-reload
sudo systemctl enable koma-panel
sudo systemctl restart koma-panel
sleep 3
sudo systemctl is-active --quiet koma-panel
curl --fail --silent --max-time 8 http://127.0.0.1:25678/healthz >/dev/null
trap - ERR
echo "koma-panel ready; private settings: $ENV_FILE"
