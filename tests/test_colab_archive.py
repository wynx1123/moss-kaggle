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
    write(tmp_path, "moss_api.py")
    write(tmp_path, "docs/WORKFLOWS.md")
    write(tmp_path, "tests/support/mock_comfy.py")
    write(tmp_path, "cloudflare/.dev.vars.example")
    # Git can still report deleted tracked paths alongside their untracked destinations.
    candidates = ["moss_api.py", "WORKFLOWS.md", "docs/WORKFLOWS.md", "mock_comfy.py", "gone.py"]
    private = [".panel.env", "kaggle.json", "colab/.env", "colab/__pycache__/secret.pyc",
               "colab/output/secrets.txt", "cloudflare/.dev.vars", "cloudflare/node_modules/private.js",
               "output/result.png", "panel/workflow_data/private.json",
               "dataset/moss-models/loras/style.safetensors", "colab/model.safetensors"]
    for name in private:
        write(tmp_path, name, "private")
    candidates += private + ["../outside", str(tmp_path / "moss_api.py"), "cloudflare/.dev.vars.example"]
    monkeypatch.setattr(build_bundle.subprocess, "check_output", lambda *a, **k: "\0".join(candidates).encode())
    names = archive_contents(tmp_path)
    assert names == {"moss_api.py", "docs/WORKFLOWS.md", "tests/support/mock_comfy.py",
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
