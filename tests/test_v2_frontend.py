"""Verify Koma Studio v2.0 React/Vite assets and PWA manifest on Python panel."""
from fastapi.testclient import TestClient
from test_regressions import services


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
