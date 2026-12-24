"""Build a source-only Colab archive, including checkouts without Git metadata."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]

# Older extracted source archives contain a manifest from the former root layout.
RELOCATIONS = {
    **{name: f"docs/{name}" for name in (
        "API_COMPATIBILITY.md", "DATASET.md", "PROMPT_LIBRARY.md",
        "THIRD_PARTY_NOTICES.md", "WORKFLOWS.md")},
    **{name: f"docs/archive/{name}" for name in (
        "HANDOFF.md", "HANDOFF_PROMPT.md", "REVIEW.md")},
    **{name: f"scripts/legacy/{name}" for name in (
        "_dryrun_mount.py", "_dryrun_real.py", "_poll_kernel.py", "_probe_cancel.py",
        "_probe_grpc.py", "_probe_host.py", "_probe_sdk2.py", "_probe_sid.py",
        "_scan_mirror.py", "_watch_upload.py", "walk2.py", "walk_mirror.py")},
    **{name: f"scripts/{name}" for name in (
        "fetch_models.py", "fetch_civitai.py", "cancel_kernel.py")},
    "mock_comfy.py": "tests/support/mock_comfy.py",
    **{name: f"examples/images/{name}" for name in (
        "marker_out.png", "out_512.png", "out_api_anime.png", "out_nai_image_0.png",
        "out_wf_real.png", "sample_anime_8step.webp")},
    "mirror_files.json": "examples/diagnostics/mirror_files.json",
    "mirror_hits.json": "examples/diagnostics/mirror_hits.json",
    "req_openai.json": "examples/requests/req_openai.json",
}


def source_path(root, relative):
    """Reject missing, private, generated and escaping paths in any manifest."""
    if not isinstance(relative, str):
        return None
    relative = relative.replace("\\", "/")
    name = PurePosixPath(relative)
    if name.is_absolute() or ".." in name.parts or ":" in relative:
        return None
    migrated = RELOCATIONS.get(relative)
    if migrated and (root / migrated).is_file():
        relative = migrated
    name = PurePosixPath(relative)
    if name.is_relative_to("scripts/legacy") or name.is_relative_to("docs/archive") or name.as_posix() in {
        "scripts/cancel_kernel.py", "docs/GEMINI_REVIEW_CHECKLIST.md", "docs/GEMINI_REVIEW_HANDOVER.md",
    }:
        return None
    excluded = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "output", ".kaggle",
                "node_modules", "dist", ".wrangler", "test-results", "_klog", ".wfout",
                ".playwright-mcp", "workflow_data", "server-data", "colab-private", "kaggle-private",
                "credentials", "docker-data", ".gradle", "build", "demo-dist", "koma-notebook-runtime",
                "koma-local-llm", "mobile", "__screenshots__", "private-run", "panel-data"}
    if excluded.intersection(part.lower() for part in name.parts) or relative.lower().startswith("dataset/moss-models/"):
        return None
    filename = name.name.lower()
    if (filename in {"local.properties", "kaggle.json", ".secret", ".panel.env", ".colab-panel.env", ".env", ".dev.vars",
                     ".deploy.secrets.json", "wrangler.deploy.jsonc", "wrangler.local.jsonc",
                     "runtime-source.tar.gz", "runtime-source-manifest.json", "access.json", "panel-access.json",
                     "node.token", "node.json", ".panel-secret", "panel.env", "launcher-access.json",
                     "colab-credentials.json", "studio.secrets.json", "engine-setup.json", "cloud-gallery.json",
                     "cloud_gallery.json", "google-authorized-user.json"}
            or re.fullmatch(r"(?:node|kaggle|colab-credentials) \(\d+\)\.json", filename)
            or filename.startswith("koma-studio-backup") and filename.endswith(".json")
            or filename.endswith((".tar.gz", ".sqlite-wal", ".sqlite-shm", ".sqlite3-wal", ".sqlite3-shm"))
            or filename.startswith(".env.") and filename != ".env.example"
            or filename.startswith(".dev.vars.") and filename != ".dev.vars.example"
            or name.suffix.lower() in {".pyc", ".pyo", ".pem", ".key", ".safetensors", ".gguf", ".ckpt", ".pt", ".pth",
                                      ".sqlite", ".sqlite3", ".db", ".log", ".zip", ".jks", ".keystore"}):
        return None
    path = root / relative
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        return None
    return relative


def source_files(root):
    try:
        candidates = subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root, stderr=subprocess.DEVNULL).decode("utf-8").split("\0")
    except (subprocess.CalledProcessError, FileNotFoundError):
        candidates = json.loads((root / "colab/source-files.json").read_text(encoding="utf-8"))
    candidates.extend(path.relative_to(root).as_posix()
                      for path in (root / "colab").rglob("*") if path.is_file())
    paths = {relative for candidate in candidates if (relative := source_path(root, candidate))}
    paths.discard("colab/source-files.json")
    return sorted(paths)


def build_model_manifest(root):
    manifest_path = root / "colab/model-manifest.json"
    if manifest_path.exists():
        return
    model_root = root / "dataset/moss-models"
    models = []
    for path in sorted(model_root.rglob("*.safetensors")):
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        models.append({"path": path.relative_to(model_root).as_posix(),
                       "bytes": path.stat().st_size, "sha256": digest})
        print("Verified", path.name, flush=True)
    if len(models) != 9:
        raise SystemExit("Expected the nine existing workflow models")
    manifest_path.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")


def build_archive(root=ROOT):
    build_model_manifest(root)
    paths = source_files(root)
    manifest = json.dumps(paths, ensure_ascii=False, indent=2).encode("utf-8")
    # Keep fallback available in GitHub downloads as well as nested Colab archives.
    # Inside read-only containers (/app owned by root), skip mutating the source tree
    # and embed colab/source-files.json directly inside the archive stream.
    manifest_path = root / "colab/source-files.json"
    try:
        descriptor, temporary = tempfile.mkstemp(prefix='.sources-', dir=manifest_path.parent)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(manifest)
        Path(temporary).replace(manifest_path)
    except OSError:
        pass
    output = Path(os.environ.get('KOMA_COLAB_BUNDLE_PATH') or str(Path(os.environ.get('KOMA_COLAB_OUTPUT_DIR', str(root / 'output/colab'))) / 'koma-project.tar.gz'))
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.bundle-', dir=output.parent)
    os.close(descriptor)
    with tarfile.open(temporary, "w:gz") as archive:
        for relative in paths:
            archive.add(root / relative, arcname=relative, recursive=False)
        info = tarfile.TarInfo("colab/source-files.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    Path(temporary).replace(output)
    return {"archive": str(output), "files": len(paths), "bytes": output.stat().st_size}


if __name__ == "__main__":
    print(json.dumps(build_archive()))
