"""Offline prompt data provenance and browser-side composition/import behavior."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scripts.build_prompt_catalog import build
from test_regressions import services

ROOT = Path(__file__).resolve().parents[1]


def test_bundled_catalog_matches_pinned_sources_and_retains_licenses():
    catalog = json.loads((ROOT / "panel/prompt_catalog.json").read_text(encoding="utf-8"))
    assert build() == catalog
    assert len(catalog["entries"]) == 954
    ids = [e["id"] for e in catalog["entries"]]
    assert len(ids) == len(set(ids))
    assert {p["license"] for p in catalog["packs"]} == {"MIT"}
    assert all(p["commit"] in p["license_url"] for p in catalog["packs"])
    assert all(e["source_url"].startswith("https://github.com/") for e in catalog["entries"])
    assert any(e["target"] == "negative" for e in catalog["entries"])
    assert any(e["kind"] == "style" and "{prompt}" in e["prompt"] for e in catalog["entries"])
    for pack in catalog["packs"]:
        original = ROOT / "third_party/prompts" / pack["author"] / "LICENSE"
        assert pack["license_text"] == original.read_text(encoding="utf-8")
        assert "Permission is hereby granted" in pack["license_text"]


def test_catalog_and_script_require_login_and_gzip_decodes(services):
    _, panel = services
    client = TestClient(panel.app)
    cookie = {"Cookie": "koma_session=" + panel.make_session_token()}
    assert client.get("/api/prompt-library").status_code == 401
    assert client.get("/prompt-library.js", follow_redirects=False).status_code == 302
    r = client.get("/api/prompt-library", headers={**cookie, "Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert len(r.json()["entries"]) == 954
    assert client.get("/prompt-library.js", headers=cookie).status_code == 200


def test_missing_prompt_data_has_actionable_error(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, "BASE", tmp_path)
    r = TestClient(panel.app).get("/api/prompt-library", headers={"Cookie": "koma_session=" + panel.make_session_token()})
    assert r.status_code == 503 and "prompt_catalog.json" in r.json()["error"]


def test_prompt_composition_import_search_and_roundtrip():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is only needed for browser-side prompt behavior tests")
    code = r'''
const assert = require('node:assert/strict');
const tools = require('./panel/prompt_library.js');
assert.equal(tools.append('1girl, silver hair','silver hair'),'1girl, silver hair');
assert.equal(tools.append('1girl','(blue eyes:1.2), (soft light:1.1)'), '1girl, (blue eyes:1.2), (soft light:1.1)');
assert.deepEqual(tools.apply({kind:'style',prompt:'anime {prompt}, vibrant',negative_prompt:'blurry'},'1girl','watermark'),{positive:'anime 1girl, vibrant',negative:'watermark, blurry'});
assert.deepEqual(tools.apply({kind:'tag',prompt:'',negative_prompt:'bad anatomy'},'1girl',''),{positive:'1girl',negative:'bad anatomy'});
const pack = tools.normalize({name:'My pack',license:'MIT',url:'https://example.com',entries:[{name:'银发',category:'头发',prompt:'silver hair'},{name:'水彩',prompt:'watercolor {prompt}'}]});
assert.equal(pack.entries[1].kind,'style');
assert.deepEqual(tools.normalize(JSON.parse(JSON.stringify(pack))),pack);
const packs = new Map(pack.packs.map(p => [p.id,p]));
assert.equal(tools.filter(pack.entries,packs,'银 HAIR').length,1);
assert.equal(tools.filter(pack.entries,packs,'','', '头发').length,1);
assert.equal(tools.filter(pack.entries,packs,'','', '',new Set([pack.entries[1].id])).length,1);
assert.equal(tools.normalize([{name:'style',prompt:'painting {prompt}',negative_prompt:'photo'}]).entries[0].kind,'style');
for(const bad of [[],{entries:[]},[{name:'x',prompt:[]}],[{name:'x'}],[{prompt:'x'}],{entries:[{name:'x',prompt:'a'.repeat(10001)}]}]) assert.throws(() => tools.normalize(bad));
console.log('Prompt composition, import/export, search and favorites passed');
'''
    result = subprocess.run([node, "-e", code], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
