"""Verify Koma Studio v2.0 React/Vite assets and PWA manifest on Python panel."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
from test_regressions import services


def test_distributed_scripts_retain_project_and_third_party_notices():
    root = Path(__file__).resolve().parents[1]
    app = (root / "panel/studio-app.js").read_text(encoding="utf-8")
    assert app == (root / "cloudflare/dist/studio-app.js").read_text(encoding="utf-8")
    manifest = json.loads((root / "workflows/minimax-h3-t2v.manifest.json").read_text(encoding="utf-8"))
    assert app.count((root / "LICENSE").read_text(encoding="utf-8").strip()) == 1
    assert app.count(manifest["derived_from"]["workflow_license_text"].strip()) == 1
    lock = json.loads((root / "web/package-lock.json").read_text(encoding="utf-8"))
    for package in ("react", "react-dom", "scheduler", "lucide-react", "fflate"):
        directory = f"node_modules/{package}"
        version = lock["packages"][directory]["version"]
        assert f"{package}@{version}" in app
        # Python-only checkouts can still check the versioned attribution.
        license_file = root / "web" / directory / "LICENSE"
        if license_file.is_file():
            assert app.count(license_file.read_text(encoding="utf-8").strip()) == 1


def test_v2_studio_assets_and_manifest_served_with_revisions(services):
    _, panel = services
    client = TestClient(panel.app)
    cookie = {"Cookie": "koma_session=" + panel.make_session_token()}

    page = client.get("/", headers=cookie)
    assert page.status_code == 200
    assert '<div id="root"></div>' in page.text
    assert 'studio-app.js?v=2.0.0&amp;koma_rev=' in page.text or 'studio-app.js?v=2.0.0&koma_rev=' in page.text
    assert 'studio-app.css?v=2.0.0&amp;koma_rev=' in page.text or 'studio-app.css?v=2.0.0&koma_rev=' in page.text
    assert 'manifest.webmanifest' in page.text

    for path, media in (
        ("/studio-app.js", "text/javascript"),
        ("/studio-app.css", "text/css"),
        ("/manifest.webmanifest", "application/manifest+json"),
    ):
        resp = client.get(path, headers=cookie)
        assert resp.status_code == 200, path
        assert resp.headers["content-type"].startswith(media), path
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert len(resp.content) > 100
