"""Tests for Koma Studio Docker deployment (entrypoint, healthcheck, manifests, and security)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import threading

import pytest

from colab import build_bundle
from scripts import setup_server

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENTRYPOINT = _load_module("koma_docker_entrypoint_test", "docker/entrypoint.py")
HEALTHCHECK = _load_module("koma_docker_healthcheck_test", "docker/healthcheck.py")


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_docker_files_enforce_non_root_tini_and_secret_exclusions():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "FROM node:22-alpine AS web-builder" in dockerfile
    assert "FROM python:3.12-slim AS runtime" in dockerfile
    assert "openssh-client" in dockerfile
    assert "COPY workflows/ ./workflows/" in dockerfile
    assert "COPY LICENSE /build/LICENSE" in dockerfile
    assert "COPY LICENSE ./" in dockerfile
    assert "COPY --from=web-builder /build/panel/ /app/panel/" in dockerfile
    assert "chown -R koma:koma /app" not in dockerfile
    assert "USER koma" in dockerfile
    assert 'ENTRYPOINT ["/usr/bin/tini", "--", "/opt/venv/bin/python", "/app/docker/entrypoint.py"]' in dockerfile
    assert "/app/docker/healthcheck.py" in dockerfile

    for excluded in (".env", "credentials/", "docker-data/", "server-data/", "kaggle.json", "mobile/", "web/tests/", "web/demo-dist/"):
        assert excluded in dockerignore

    assert "no-new-privileges:true" in compose
    assert "koma_data:/data" in compose
    assert "KOMA_PANEL_PASSWORD" in compose and "KOMA_PANEL_PASSWORD=" in env_example


def test_colab_archive_excludes_docker_credentials_and_keeps_docker_sources(tmp_path):
    for rel in ("Dockerfile", "docker-compose.yml", ".env.example", "docker/entrypoint.py", "docker/healthcheck.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("ok", encoding="utf-8")
        assert build_bundle.source_path(tmp_path, rel) == rel

    for private in ("credentials/kaggle.json", "credentials/colab-credentials.json", "docker-data/server.json", ".env"):
        target = tmp_path / private
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("secret", encoding="utf-8")
        assert build_bundle.source_path(tmp_path, private) is None


def test_auto_mode_without_credentials_boots_direct_panel_with_persistent_secret(tmp_path):
    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    creds_dir.mkdir()

    with pytest.raises(setup_server.SetupError, match="KOMA_PANEL_PASSWORD"):
        ENTRYPOINT.build_launch_plan(data_dir, creds_dir, {}, build_batch=False)

    env_in = {"KOMA_PANEL_PASSWORD": "strong-pass-123", "KOMA_PORT": "9000"}
    mode1, cmd1, env1 = ENTRYPOINT.build_launch_plan(data_dir, creds_dir, env_in, build_batch=False)
    assert mode1 == "panel"
    assert cmd1[1:4] == ["-m", "uvicorn", "panel.panel:app"]
    assert "--host" in cmd1 and "0.0.0.0" in cmd1
    assert "--port" in cmd1 and "9000" in cmd1
    assert env1["KOMA_GALLERY_DB"].endswith("gallery.sqlite3")
    assert env1["KOMA_CLOUD_GALLERY_CONFIG"].endswith("cloud-gallery.json")
    assert (data_dir / "shared/.secret").is_file()

    # Second boot reuses the persisted session secret instead of rotating logins.
    mode2, _, env2 = ENTRYPOINT.build_launch_plan(data_dir, creds_dir, env_in, build_batch=False)
    assert mode2 == "panel"
    assert env2["KOMA_SECRET"] == env1["KOMA_SECRET"]
    # Panel mode keeps internal gateway key isolated from public client KOMA_API_KEY.
    _, _, env_api = ENTRYPOINT.build_launch_plan(
        tmp_path / "data-api",
        creds_dir,
        {"KOMA_PANEL_PASSWORD": "strong-pass-123", "KOMA_API_KEY": "client-public-key"},
        build_batch=False,
    )
    assert env_api["KOMA_GATEWAY_KEY"] != "client-public-key"


def test_auto_mode_with_credentials_generates_dual_provider_config_and_preserves_keys(tmp_path):
    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    _write_json(creds_dir / "kaggle.json", {"username": "artist", "key": "kg-secret-1"})
    _write_json(
        creds_dir / "colab-credentials.json",
        {
            "type": "authorized_user",
            "client_id": "cid",
            "client_secret": "csec",
            "refresh_token": "rtok",
        },
    )
    fake_colab = tmp_path / "bin/colab"
    fake_colab.parent.mkdir(parents=True)
    fake_colab.write_text("#!/bin/sh\n", encoding="utf-8")

    env_in = {
        "KOMA_PANEL_PASSWORD": "docker-password",
        "KOMA_PUBLIC_URL": "https://koma.example.com",
        "KOMA_PROVIDERS": "auto",
        "KOMA_PORT": "8765",
    }
    mode, cmd, _ = ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        env_in,
        python_exe=sys.executable,
        colab_exe=str(fake_colab),
        build_batch=False,
    )
    assert mode == "managed"
    assert str(ROOT / "scripts/run_server.py") in cmd
    assert "--in-venv" in cmd

    saved = json.loads((data_dir / "server.json").read_text(encoding="utf-8"))
    assert saved["enabled"] == ["kaggle", "colab"]
    assert saved["host"] == "0.0.0.0"
    assert saved["port"] == 8765
    assert saved["python"] == sys.executable
    assert saved["shared"]["KOMA_CLOUD_GALLERY_CONFIG"] == str((data_dir / "shared/cloud-gallery.json").resolve())
    assert saved["providers"]["colab"]["env"]["KOMA_COLAB_CLI"] == str(fake_colab)
    assert saved["providers"]["colab"]["env"]["KOMA_COLAB_PYTHON"] == sys.executable

    first_secret = saved["shared"]["KOMA_SECRET"]
    first_api_key = saved["shared"]["KOMA_API_KEY"]
    first_gw_key = saved["providers"]["kaggle"]["env"]["KOMA_GATEWAY_KEY"]

    # Restart preserves secrets and gateway keys.
    ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        env_in,
        python_exe=sys.executable,
        colab_exe=str(fake_colab),
        build_batch=False,
    )
    reloaded = json.loads((data_dir / "server.json").read_text(encoding="utf-8"))
    assert reloaded["shared"]["KOMA_SECRET"] == first_secret
    assert reloaded["shared"]["KOMA_API_KEY"] == first_api_key
    assert reloaded["providers"]["kaggle"]["env"]["KOMA_GATEWAY_KEY"] == first_gw_key

    # Explicitly overriding KOMA_GATEWAY_KEY and KOMA_SECRET stays consistent with colab/access.json across restarts.
    gateway_key, session_secret = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    env_override = {**env_in, "KOMA_GATEWAY_KEY": gateway_key, "KOMA_SECRET": session_secret}
    ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        env_override,
        python_exe=sys.executable,
        colab_exe=str(fake_colab),
        build_batch=False,
    )
    # A subsequent boot must not crash with Colab access.json mismatch.
    ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        env_override,
        python_exe=sys.executable,
        colab_exe=str(fake_colab),
        build_batch=False,
    )
    updated = json.loads((data_dir / "server.json").read_text(encoding="utf-8"))
    colab_access = json.loads((data_dir / "colab/access.json").read_text(encoding="utf-8"))
    assert updated["shared"]["KOMA_SECRET"] == session_secret
    assert updated["providers"]["colab"]["env"]["KOMA_GATEWAY_KEY"] == gateway_key
    assert colab_access["api_key"] == gateway_key
    assert colab_access["session_secret"] == session_secret


def test_auto_mode_colab_only_when_no_public_url(tmp_path):
    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    _write_json(
        creds_dir / "colab-credentials.json",
        {
            "type": "authorized_user",
            "client_id": "cid",
            "client_secret": "csec",
            "refresh_token": "rtok",
        },
    )
    mode, _, _ = ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        {"KOMA_PANEL_PASSWORD": "pass"},
        python_exe=sys.executable,
        build_batch=False,
    )
    assert mode == "managed"
    saved = json.loads((data_dir / "server.json").read_text(encoding="utf-8"))
    assert saved["enabled"] == ["colab"]
    assert saved["model_dataset"] == "huggingface"
    assert not (data_dir / "credentials/kaggle.json").exists()


def test_auto_mode_stays_in_panel_mode_after_web_ui_oauth_setup(tmp_path):
    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    creds_dir.mkdir()
    _write_json(data_dir / "shared/engine-setup.json", {"runtime_provider": "colab"})
    _write_json(
        data_dir / "credentials/google-authorized-user.json",
        {
            "type": "authorized_user",
            "client_id": "cid",
            "client_secret": "csec",
            "refresh_token": "rtok",
        },
    )
    mode, _, _ = ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        {"KOMA_PANEL_PASSWORD": "strong-password"},
        python_exe=sys.executable,
        build_batch=False,
    )
    assert mode == "panel"
    assert not (data_dir / "server.json").exists()


def test_existing_server_json_from_wizard_repairs_container_executables(tmp_path):
    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    creds_dir.mkdir()
    _write_json(
        data_dir / "server.json",
        {
            "version": 1,
            "root": str(ROOT),
            "data_dir": str(data_dir),
            "python": "/nonexistent/.venv/bin/python",
            "enabled": ["colab"],
            "host": "127.0.0.1",
            "port": 8765,
            "shared": {
                "KOMA_PANEL_PASSWORD": "keep-password",
                "KOMA_SECRET": "keep-secret",
                "KOMA_API_KEY": "keep-api",
            },
            "providers": {
                "colab": {
                    "env": {
                        "KOMA_GATEWAY_KEY": "keep-gw",
                        "KOMA_COLAB_PYTHON": "/nonexistent/.venv/bin/python",
                        "KOMA_COLAB_CLI": "/nonexistent/.venv/bin/colab",
                    }
                }
            },
        },
    )
    fake_colab = tmp_path / "bin/colab"
    fake_colab.parent.mkdir(parents=True)
    fake_colab.write_text("#!/bin/sh\n", encoding="utf-8")

    mode, _, _ = ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        {"KOMA_DOCKER_AUTO_CONFIG": "0", "KOMA_PORT": "8765"},
        python_exe=sys.executable,
        colab_exe=str(fake_colab),
        build_batch=False,
    )
    assert mode == "managed"
    repaired = json.loads((data_dir / "server.json").read_text(encoding="utf-8"))
    assert repaired["python"] == sys.executable
    assert repaired["host"] == "0.0.0.0"
    assert repaired["providers"]["colab"]["env"]["KOMA_COLAB_PYTHON"] == sys.executable
    assert repaired["providers"]["colab"]["env"]["KOMA_COLAB_CLI"] == str(fake_colab)
    assert repaired["shared"]["KOMA_SECRET"] == "keep-secret"


def test_healthcheck_probes_koma_routes_and_ignores_proxy(monkeypatch):
    served_paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            served_paths.append(self.path)
            code = 200 if self.path == "/koma/healthz" else 404
            self.send_response(code)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    try:
        assert HEALTHCHECK.check(port) is True
        assert "/koma/healthz" in served_paths
        assert HEALTHCHECK.check(port, "/nonexistent") is True
    finally:
        server.shutdown()
        server.server_close()


def test_entrypoint_panel_mode_launches_live_uvicorn_and_passes_healthcheck(tmp_path):
    import os
    import socket
    import subprocess
    import time
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    data_dir = tmp_path / "data"
    creds_dir = tmp_path / "creds"
    creds_dir.mkdir()
    mode, cmd, env = ENTRYPOINT.build_launch_plan(
        data_dir,
        creds_dir,
        {
            **{k: v for k, v in os.environ.items() if not k.startswith("KOMA_") and not k.upper().endswith("PROXY")},
            "KOMA_PANEL_PASSWORD": "live-docker-password",
            "KOMA_HOST": "127.0.0.1",
            "KOMA_PORT": str(port),
            "KOMA_DOCKER_MODE": "panel",
        },
        python_exe=sys.executable,
        build_batch=False,
    )
    assert mode == "panel"
    proc = subprocess.Popen(
        cmd,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            assert proc.poll() is None, f"uvicorn exited early: {proc.stdout.read().decode(errors='replace')}"
            if HEALTHCHECK.check(port):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("Docker panel mode did not become healthy in time")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/login", timeout=3) as resp:
            body = resp.read().decode("utf-8")
            assert resp.status == 200 and "Koma Studio" in body
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()
