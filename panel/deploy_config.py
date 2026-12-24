"""Prepare private settings and a systemd unit without changing a live service."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import secrets
import shlex

REQUIRED = ("KOMA_PANEL_PASSWORD", "KOMA_GATEWAY_KEY")
KEYS = (*REQUIRED, "KOMA_API_KEY", "KOMA_SECRET", "KOMA_NTFY", "KOMA_BASE_PATH",
        "KAGGLE_CONFIG_DIR", "KOMA_BATCH_DIR", "KOMA_FORCE_URL", "KOMA_SECRET_FILE", "KOMA_WORKFLOW_LIBRARY", "KOMA_POWER_STATE_FILE", "KOMA_PROXY_TIMEOUT",
        "KOMA_RUNTIME_PROVIDER", "KOMA_RUNTIME_URL", "KOMA_PROVIDER_LINKS",
        "ARTIST_LIBRARY_DB", "KOMA_GALLERY_DB", "KOMA_IMAGE_CACHE")


def read_environment(path: pathlib.Path, unit: bool = False) -> dict[str, str]:
    result = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if unit:
            if not line.startswith("Environment="):
                continue
            line = line.removeprefix("Environment=")
        if not line or line.startswith("#"):
            continue
        for part in shlex.split(line):
            key, sep, value = part.partition("=")
            if sep:
                result[key] = value
    return result


def quote(value: str) -> str:
    if any(c in value for c in ("\n", "\r", "\0")):
        raise ValueError("配置值不能包含换行或 NUL")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_path(path: pathlib.Path) -> str:
    value = str(path.resolve())
    quote(value)  # Reject line breaks and NUL before inserting a unit directive.
    # These systemd path directives retain quote characters literally.
    return value.replace('%', '%%')


def prepare(root: pathlib.Path, env_file: pathlib.Path, unit_file: pathlib.Path,
            output: pathlib.Path, overrides: dict[str, str]) -> None:
    root = root.resolve()
    if (root / "panel.py").is_file():
        module = "panel:app"
    elif (root / "panel" / "panel.py").is_file():
        module = "panel.panel:app"
    else:
        raise ValueError("缺少控制台入口 panel.py 或 panel/panel.py")
    old = {**read_environment(unit_file, unit=True), **read_environment(env_file)}
    values = {key: old[key] for key in KEYS if key in old}
    values.update({key: overrides[key] for key in KEYS if key in overrides})
    for key in REQUIRED:
        if not values.get(key, "").strip():
            raise ValueError(f"缺少必填配置 {key}；现有服务未修改")
    if (not values.get("KOMA_SECRET") or
            (old.get("KOMA_PANEL_PASSWORD") != values["KOMA_PANEL_PASSWORD"] and "KOMA_SECRET" not in overrides)):
        values["KOMA_SECRET"] = secrets.token_urlsafe(32)
    values.setdefault("KOMA_API_KEY", secrets.token_urlsafe(32))
    values.setdefault("KOMA_NTFY", "koma-" + secrets.token_hex(16))
    values.setdefault("KOMA_BASE_PATH", "/koma")
    values.setdefault("KAGGLE_CONFIG_DIR", "/home/ubuntu/.kaggle")
    values["KOMA_BATCH_DIR"] = str(root / "batch")
    metadata = json.loads((root / "batch" / "kernel-metadata.json").read_text(encoding="utf-8"))
    values["KOMA_KERNEL"] = metadata["id"]
    lines = "".join(f"{key}={quote(value)}\n" for key, value in sorted(values.items()))
    unit = f"""[Unit]
Description=MOSS control panel (authenticated, behind nginx /koma/)
After=network-online.target
Wants=network-online.target

[Service]
User=ubuntu
WorkingDirectory={unit_path(root)}
EnvironmentFile={unit_path(env_file)}
Environment=PYTHONUTF8=1
ExecStart=/usr/bin/python3 -m uvicorn {module} --host 127.0.0.1 --port 25678
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
    if not (root / "koma_security.py").is_file():
        raise ValueError("缺少 koma_security.py；请同时部署共享鉴权模块")
    if not (root / 'koma_power.py').is_file():
        raise ValueError('缺少 koma_power.py；请同时部署持久化电源与启动保护模块')
    library_module = root / ("workflow_library.py" if module == "panel:app" else "panel/workflow_library.py")
    if not (root / "workflow_support.py").is_file() or not library_module.is_file():
        raise ValueError("缺少 workflow_support.py / workflow_library.py；请同时部署工作流模块")
    output.mkdir(parents=True, exist_ok=True)
    staged_env = output / "panel.env"
    staged_env.write_text(lines, encoding="utf-8")
    staged_env.chmod(0o600)
    (output / "koma-panel.service").write_text(unit, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path("/home/ubuntu/koma"))
    parser.add_argument("--env-file", type=pathlib.Path, default=pathlib.Path("/home/ubuntu/koma/.panel.env"))
    parser.add_argument("--unit-file", type=pathlib.Path, default=pathlib.Path("/etc/systemd/system/koma-panel.service"))
    parser.add_argument("--output-dir", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args.root, args.env_file, args.unit_file, args.output_dir, dict(os.environ))
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
