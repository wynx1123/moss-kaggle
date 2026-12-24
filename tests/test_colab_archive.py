"""Colab deployment archives must survive file moves and omit local runtime data."""
import json
import subprocess
import tarfile

import pytest

from colab import build_bundle


def write(root, relative, content="source"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def archive_contents(root):
    result = build_bundle.build_archive(root)
    with tarfile.open(result["archive"]) as archive:
        names = set(archive.getnames())
        manifest = json.load(archive.extractfile("colab/source-files.json"))
    assert names == set(manifest) | {"colab/source-files.json"}
    assert manifest == json.loads((root / "colab/source-files.json").read_text(encoding="utf-8"))
    return names


def test_build_archive_handles_staged_moves_and_excludes_runtime_data(tmp_path, monkeypatch):
    write(tmp_path, "colab/model-manifest.json", "[]")
    write(tmp_path, "koma_api.py")
    write(tmp_path, "docs/WORKFLOWS.md")
    write(tmp_path, "tests/support/mock_comfy.py")
    write(tmp_path, "cloudflare/.dev.vars.example")
    # Git can still report deleted tracked paths alongside their untracked destinations.
    candidates = ["koma_api.py", "WORKFLOWS.md", "docs/WORKFLOWS.md", "mock_comfy.py", "gone.py"]
    private = [".panel.env", "kaggle.json", "colab/.env", "colab/__pycache__/secret.pyc",
               "colab/output/secrets.txt", "cloudflare/.dev.vars", "cloudflare/node_modules/private.js",
               "output/result.png", "panel/workflow_data/private.json",
               "cloudflare/.deploy.secrets.json", "cloudflare/wrangler.deploy.jsonc", "cloudflare/wrangler.local.jsonc",
               ".colab-panel.env", "colab/colab-private/oauth-adc.json", "kaggle-private/session.json", "server-data/gallery.sqlite",
               "colab/.kaggle/credentials.txt", "cloudflare/runtime-source.tar.gz", "cloudflare/runtime-source-manifest.json",
               "dataset/moss-models/loras/style.safetensors", "colab/model.safetensors",
               "koma-notebook-runtime/access.json", "koma-notebook-runtime/node.json",
               "koma-local-llm/llm-config.json", "other-work/panel-access.json", "other-work/access.json",
               "other-work/node.token", "other-work/node.json", "other-work/.panel-secret", "cache/model.gguf"]
    for name in private:
        write(tmp_path, name, "private")
    candidates += private + ["../outside", str(tmp_path / "koma_api.py"), "cloudflare/.dev.vars.example"]
    monkeypatch.setattr(build_bundle.subprocess, "check_output", lambda *a, **k: "\0".join(candidates).encode())
    names = archive_contents(tmp_path)
    assert names == {"koma_api.py", "docs/WORKFLOWS.md", "tests/support/mock_comfy.py",
                     "colab/model-manifest.json", "colab/source-files.json", "cloudflare/.dev.vars.example"}


@pytest.mark.parametrize("moved", [False, True])
def test_build_archive_rebuilds_old_fallback_manifest_with_or_without_migration(tmp_path, monkeypatch, moved):
    write(tmp_path, "colab/model-manifest.json", "[]")
    document = "docs/WORKFLOWS.md" if moved else "WORKFLOWS.md"
    mock = "tests/support/mock_comfy.py" if moved else "mock_comfy.py"
    write(tmp_path, document)
    write(tmp_path, mock)
    write(tmp_path, "colab/bootstrap.py")
    write(tmp_path, "colab/source-files.json", json.dumps(["WORKFLOWS.md", "mock_comfy.py", "gone.py"]))

    def unavailable(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(build_bundle.subprocess, "check_output", unavailable)
    expected = {document, mock, "colab/bootstrap.py", "colab/model-manifest.json", "colab/source-files.json"}
    assert archive_contents(tmp_path) == expected
    # The newly emitted fallback list can rebuild the same archive again.
    assert archive_contents(tmp_path) == expected


def test_no_git_archive_filters_private_paths_even_when_old_manifest_lists_them(tmp_path, monkeypatch):
    private = ["cloudflare/.deploy.secrets.json", "cloudflare/wrangler.deploy.jsonc", "cloudflare/wrangler.local.jsonc",
               ".colab-panel.env", "colab-private/oauth-adc.json", "kaggle-private/session.json", "server-data/images/photo.png",
               "COLAB-PRIVATE/key.json", "cloudflare/.DEPLOY.SECRETS.JSON", "colab/colab-credentials.json",
               "node (1).json", "colab/kaggle (2).json", "panel/.env.production", "colab/panel.env",
               "private-run/result.json", "gallery.sqlite3", "gallery.sqlite3-wal", "studio.secrets.json",
               "koma-studio-backup-2026-12-22.json", "launcher-access.json", "koma-gallery-export.zip",
               "koma-data-backup.tar.gz", "notebooks/bootstrap.log", "google-authorized-user.json",
               "mobile-release.jks", "scripts/legacy/diagnostic.py", "docs/archive/notes.md"]
    safe = ["colab/model-manifest.json", "cloudflare/scripts/setup.mjs", "scripts/setup_server.py", "cloudflare/.dev.vars.example"]
    for filename in private + safe:
        write(tmp_path, filename, "[]" if filename == "colab/model-manifest.json" else "source")
    write(tmp_path, "colab/source-files.json", json.dumps(private + safe))

    def unavailable(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(build_bundle.subprocess, "check_output", unavailable)
    assert archive_contents(tmp_path) == set(safe) | {"colab/source-files.json"}


def test_build_archive_excludes_mobile_screenshots_and_survives_readonly_manifest_dir(tmp_path, monkeypatch):
    write(tmp_path, "colab/model-manifest.json", "[]")
    write(tmp_path, "koma_api.py")
    write(tmp_path, "mobile/android/gradle/wrapper/gradle-wrapper.jar")
    write(tmp_path, "web/tests/e2e/__screenshots__/desktop/chat.png")
    candidates = [
        "colab/model-manifest.json",
        "koma_api.py",
        "mobile/android/gradle/wrapper/gradle-wrapper.jar",
        "web/tests/e2e/__screenshots__/desktop/chat.png",
    ]
    monkeypatch.setattr(build_bundle.subprocess, "check_output", lambda *a, **k: "\0".join(candidates).encode())
    monkeypatch.setenv("KOMA_COLAB_OUTPUT_DIR", str(tmp_path / "out"))
    real_mkstemp = build_bundle.tempfile.mkstemp

    def readonly_sources(*args, **kwargs):
        if kwargs.get("prefix") == ".sources-":
            raise PermissionError("read-only /app")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(build_bundle.tempfile, "mkstemp", readonly_sources)
    result = build_bundle.build_archive(tmp_path)
    with tarfile.open(result["archive"]) as archive:
        names = set(archive.getnames())
    assert names == {"colab/model-manifest.json", "koma_api.py", "colab/source-files.json"}
    assert not (tmp_path / "colab/source-files.json").exists()
