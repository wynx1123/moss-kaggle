"""Exercise notebook downloads with tiny in-memory HTTP responses only."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import re
import threading
import urllib.error

import pytest

import download_utils


DATA = bytes(range(19))
SHA = hashlib.sha256(DATA).hexdigest()
URL = 'https://example.invalid/weights'


class Reply(BytesIO):
    def __init__(self, body, status=200, content_range=None):
        super().__init__(body)
        self.status = status
        self.headers = {'Content-Range': content_range}


def ranged(header, data=DATA):
    start, end = map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', header).groups())
    return Reply(data[start:end + 1], 206, f'bytes {start}-{end}/{len(data)}')


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('unexpected network access')

    monkeypatch.setattr(download_utils.urllib.request, 'urlopen', unexpected)
    monkeypatch.setattr(download_utils, 'RANGE_BYTES', 8)


def fetch(monkeypatch, dest, respond, *, url=URL, sha=SHA):
    def open_request(request, timeout):
        assert request.get_header('Accept-encoding') == 'identity'
        return respond(request.get_header('Range'))

    monkeypatch.setattr(download_utils.urllib.request, 'urlopen', open_request)
    updates = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        download_utils.download_ranges(url, dest, len(DATA), sha, pool,
                                       lambda **info: updates.append(info))
    return updates


@pytest.mark.parametrize('same_identity', [True, False])
def test_resume_only_verified_identity_across_urls(monkeypatch, tmp_path, same_identity):
    dest = tmp_path / 'weights'
    seen = []

    def interrupted(header):
        if header == 'bytes=0-7':
            return ranged(header)
        raise urllib.error.HTTPError(URL, 403, 'denied', {}, None)

    with pytest.raises(urllib.error.HTTPError):
        fetch(monkeypatch, dest, interrupted, url=URL + '?private=example',
              sha=SHA.upper() if same_identity else '0' * 64)
    assert not dest.exists()
    state = (tmp_path / 'weights.ranges.json').read_text(encoding='ascii')
    assert 'private' not in state and 'example' not in state
    assert json.loads(state)[1] == [0]

    def resume(header):
        seen.append(header)
        return ranged(header)

    result = fetch(monkeypatch, dest, resume)[-1]
    expected = ['bytes=8-15', 'bytes=16-18']
    if not same_identity:
        expected.append('bytes=0-7')
    assert sorted(seen) == sorted(expected)
    assert result['resumed_bytes'] == (8 if same_identity else 0)
    assert result['downloaded_bytes'] == result['model_bytes'] == len(DATA)
    assert dest.read_bytes() == DATA and list(tmp_path.iterdir()) == [dest]


def test_retry_short_read_from_first_missing_byte(monkeypatch, tmp_path):
    seen = []

    def respond(header):
        seen.append(header)
        if len(seen) == 1:
            return Reply(DATA[:3], 206, 'bytes 0-7/19')
        return ranged(header)

    dest = tmp_path / 'weights'
    result = fetch(monkeypatch, dest, respond)[-1]
    assert seen[:2] == ['bytes=0-7', 'bytes=3-7']
    assert result['retries'] == 1 and result['downloaded_bytes'] == len(DATA)
    assert dest.read_bytes() == DATA


def test_range_ignored_falls_back_once_without_appending(monkeypatch, tmp_path):
    dest = tmp_path / 'weights'
    (tmp_path / 'weights.part').write_bytes(b'old')
    seen = []

    def respond(header):
        seen.append(header)
        return Reply(DATA)

    result = fetch(monkeypatch, dest, respond)[-1]
    assert seen == ['bytes=0-7', 'bytes=3-']
    assert result['fallback_connections'] == 1
    assert dest.read_bytes() == DATA and list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize('body,header', [
    (DATA[:8], 'bytes 0-7/20'),
    (DATA[:8], 'bytes 1-8/19'),
    (DATA[:9], 'bytes 0-7/19'),
])
def test_bad_range_does_not_overwrite_destination(monkeypatch, tmp_path, body, header):
    dest = tmp_path / 'weights'
    dest.write_bytes(b'original')
    with pytest.raises(ValueError, match='range'):
        fetch(monkeypatch, dest, lambda _: Reply(body, 206, header))
    assert dest.read_bytes() == b'original'
    assert not (tmp_path / 'weights.ranges.json').exists()


def test_corrupt_response_discards_all_ranges(monkeypatch, tmp_path):
    dest = tmp_path / 'weights'
    with pytest.raises(ValueError, match='SHA256 mismatch'):
        fetch(monkeypatch, dest, lambda header: ranged(header, DATA[::-1]))
    assert not list(tmp_path.iterdir())


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv('KOMA_NOTEBOOK_WORK', str(tmp_path))
    monkeypatch.setenv('KOMA_MODEL_SOURCE', 'huggingface')
    for name in ('KOMA_DOWNLOAD_CONNECTIONS', 'KOMA_DEPLOY_MODELS', 'HF_ENDPOINT'):
        monkeypatch.delenv(name, raising=False)
    from colab import runtime_setup

    monkeypatch.setattr(runtime_setup, 'ROOT', tmp_path)
    monkeypatch.setattr(runtime_setup, 'WORK', tmp_path)
    monkeypatch.setattr(runtime_setup, 'PROFILE', 'hybrid')
    monkeypatch.setattr(runtime_setup, '_install_model', lambda source, model: None)
    monkeypatch.setattr(download_utils, 'PARALLEL_MIN_BYTES', 16)
    entries = [{'path': name, 'url': f'https://huggingface.co/test/repo/resolve/main/{name}',
                'bytes': len(DATA), 'sha256': SHA} for name in ('first', 'second')]
    (tmp_path / 'colab').mkdir()
    (tmp_path / 'colab' / 'model-manifest-huggingface.json').write_text(json.dumps(entries))
    return runtime_setup


@pytest.mark.parametrize('override,expected', [(None, 128), ('2', 2), ('1', 1)])
def test_one_transfer_pool_for_all_files(runtime, monkeypatch, override, expected):
    if override is not None:
        monkeypatch.setenv('KOMA_DOWNLOAD_CONNECTIONS', override)
    pools = []
    calls = []
    both_files = threading.Barrier(2, timeout=5)

    def make_pool(max_workers):
        pools.append(max_workers)
        return ThreadPoolExecutor(max_workers=max_workers)

    def respond(request, timeout):
        header = request.get_header('Range')
        calls.append((request.full_url.split('/')[-1], header))
        if header == 'bytes=0-7':
            both_files.wait()
        return ranged(header) if header else Reply(DATA)

    monkeypatch.setattr(runtime.concurrent.futures, 'ThreadPoolExecutor', make_pool)
    monkeypatch.setattr(download_utils.urllib.request, 'urlopen', respond)
    runtime.weights()
    assert pools == [expected, 2]  # Transfer pool and two file coordinators.
    state = json.loads((runtime.WORK / 'setup-state.json').read_text(encoding='utf-8'))
    assert state['models'] == 'ready' and state['download_connections'] == expected
    headers = ['bytes=0-7', 'bytes=8-15', 'bytes=16-18'] if expected > 1 else [None]
    for name in ('first', 'second'):
        assert sorted(header for file, header in calls if file == name) == sorted(headers)
        assert (runtime.WORK / 'models' / name).read_bytes() == DATA
    calls.clear()
    runtime.weights()
    assert not calls


@pytest.mark.parametrize('value', ['0', '129', 'invalid'])
def test_invalid_budget_rejected_before_transfer(runtime, monkeypatch, value):
    monkeypatch.setenv('KOMA_DOWNLOAD_CONNECTIONS', value)
    with pytest.raises(ValueError):
        runtime.weights()
    assert not (runtime.WORK / 'models').exists()
