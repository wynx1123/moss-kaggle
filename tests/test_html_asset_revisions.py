"""A previously cached helper must not survive a server frontend update."""
import hashlib
import html
import os
import re
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from test_regressions import services


def script_url(page, name):
    return html.unescape(re.search(r'src="([^"<>]*' + re.escape(name) + r'[^"<>]*)"', page)[1])


def test_cached_script_url_changes_after_hot_update(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, 'BASE', tmp_path)
    (tmp_path / 'index.html').write_text('<script src="power_controls.js?v=3.0.0"></script>')
    helper = tmp_path / 'power_controls.js'
    helper.write_bytes(b'window.oldHelper = true;'.ljust(len(b'window.KomaRuntimeStatus = {};'), b' '))
    client = TestClient(panel.app)
    cookie = {'Cookie': 'koma_session=' + panel.make_session_token()}
    first_page = client.get('/', headers=cookie)
    assert first_page.headers['cache-control'] == 'no-store'
    first = script_url(first_page.text, 'power_controls.js')
    cached = client.get('/' + first, headers=cookie).content
    old_stat = helper.stat()
    helper.write_bytes(b'window.KomaRuntimeStatus = {};')
    os.utime(helper, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))
    second = script_url(client.get('/', headers=cookie).text, 'power_controls.js')
    assert second != first
    assert cached != client.get('/' + second, headers=cookie).content
    assert parse_qs(urlsplit(second).query)['v'] == ['3.0.0']
    assert parse_qs(urlsplit(second).query)['koma_rev'] == [hashlib.sha256(helper.read_bytes()).hexdigest()[:16]]


def test_login_and_admin_include_local_revisions_and_keep_external_links(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, 'BASE', tmp_path)
    monkeypatch.setattr(panel, 'BASE_PATH', '/koma-colab')
    (tmp_path / 'studio.css').write_text('body{}')
    (tmp_path / 'studio.js').write_text('window.studio = {};')
    (tmp_path / 'prompt_library.js').write_text('window.prompts = {};')
    markup = ('<base href="__BASE__/">'
              '<link href="studio.css?v=1" rel="stylesheet">'
              '<script src="/koma-colab/studio.js?v=1&amp;keep=a%26b#m"></script>'
              '<script src="prompt-library.js"></script>'
              '<script src="https://example.com/studio.js?v=1"></script>'
              '<script src="//example.com/studio.js?v=1"></script>'
              '<script src="../private.js"></script>')
    for name in ('login.html', 'admin.html'):
        (tmp_path / name).write_text(markup)
        result = panel._html(name)
        assert '<base href="/koma-colab/">' in result
        assert result.count('koma_rev=') == 3
        assert 'src="https://example.com/studio.js?v=1"' in result
        assert 'src="//example.com/studio.js?v=1"' in result
        assert 'src="../private.js"' in result
        revised = script_url(result, 'studio.js')
        assert parse_qs(urlsplit(revised).query)['keep'] == ['a&b']
        assert urlsplit(revised).fragment == 'm'


def test_unchanged_assets_reuse_digest_and_missing_assets_keep_page(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, 'BASE', tmp_path)
    (tmp_path / 'studio.js').write_text('window.studio = {};')
    (tmp_path / 'login.html').write_text('<script src="studio.js"></script><script src="progress.js"></script>')
    first = panel._html('login.html')
    original = type(tmp_path).read_bytes
    def no_repeat(path):
        if path == tmp_path / 'studio.js':
            raise AssertionError('unchanged script was read again')
        return original(path)
    monkeypatch.setattr(type(tmp_path), 'read_bytes', no_repeat)
    assert panel._html('login.html') == first
    assert 'src="progress.js"' in first
