"""Offline video/SeedVR2 preflight boundaries; no GPU allocation or generation."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from panel.queue_store import QueueError, QueueStore, validate_snapshot
from panel.video_constraints import (
    calculate_stitch_plan, frames_to_seconds, get_video_capabilities,
    is_valid_frame_count, is_valid_seedvr2_batch_size, seconds_to_frames,
    snap32, snap_frame_count, validate_video_request,
)
from test_regressions import services  # noqa: F401


@pytest.fixture
def video_client(services):
    _, panel = services
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    client.headers['Origin'] = 'http://testserver'
    return client


@pytest.mark.parametrize('method,path', [
    ('GET', '/api/video/profiles'), ('POST', '/api/video/validate'),
])
@pytest.mark.parametrize('authorization', [None, 'Bearer client-key'])
def test_video_preflight_requires_cookie(services, method, path, authorization):
    _, panel = services
    client = TestClient(panel.app)
    headers = {'Authorization': authorization} if authorization else {}
    result = client.request(method, path, json={}, headers=headers)
    assert result.status_code == 401
    assert result.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('headers', [
    {'Origin': 'https://foreign.example'}, {'Origin': ''},
    {'Sec-Fetch-Site': 'cross-site'},
    {'Origin': 'https://testserver/'}, {'Origin': 'https://testserver/path'},
    {'Origin': 'https://testserver?query=1'}, {'Origin': 'https://testserver?'},
    {'Origin': 'https://testserver#fragment'}, {'Origin': 'https://testserver#'},
    {'Origin': 'https://user:pass@testserver'}, {'Origin': 'null'},
    {'Origin': 'ftp://testserver'}, {'Origin': 'https://[invalid'},
    {'Origin': 'https://foreign.example', 'X-Forwarded-Host': 'foreign.example',
     'X-Forwarded-Proto': 'https'},
])
def test_video_preflight_rejects_foreign_origin(video_client, headers):
    result = video_client.post('/api/video/validate', json={},
                               headers=headers)
    assert result.status_code == 403
    assert result.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('host', ['testserver', 'studio.example'])
def test_video_preflight_accepts_public_https_origin_behind_internal_http(video_client, host):
    result = video_client.post('/api/video/validate', json=VIDEO, headers={
        'Host': host, 'Origin': f'https://{host}',
    })
    assert result.status_code == 200
    assert result.json()['ok'] is True
    assert result.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('content_type', ['text/plain', 'application/x-www-form-urlencoded', ''])
def test_video_preflight_requires_json_content_type(video_client, content_type):
    result = video_client.post('/api/video/validate', content=b'{}',
                               headers={'Content-Type': content_type})
    assert result.status_code == 415
    assert result.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('raw', [
    b'not-json-private-request', b'[]', b'null', b'42', b'"private-request"',
    b'{"width":NaN}', b'{"width":Infinity}', b'{"width":-Infinity}',
    b'{"width":', bytes([255]),
    '{}'.encode('utf-16'), '{}'.encode('utf-32'),
    bytes([0xef, 0xbb, 0xbf]) + b'{}',
])
def test_video_preflight_rejects_invalid_json_without_echo(video_client, raw):
    result = video_client.post('/api/video/validate', content=raw,
                               headers={'Content-Type': 'application/json'})
    assert result.status_code == 400
    assert result.headers['cache-control'] == 'no-store'
    assert 'private-request' not in result.text


@pytest.mark.parametrize('streamed', [False, True])
def test_video_preflight_body_is_bounded(video_client, streamed):
    raw = json.dumps({'private': 'x' * 16384}).encode()
    content = iter([raw[:8000], raw[8000:]]) if streamed else raw
    result = video_client.post('/api/video/validate', content=content,
                               headers={'Content-Type': 'application/json'})
    assert result.status_code == 413
    assert result.headers['cache-control'] == 'no-store'


def test_video_preflight_rejects_huge_declared_body_without_integer_conversion(video_client):
    result = video_client.post('/api/video/validate', content=b'{}', headers={
        'Content-Type': 'application/json', 'Content-Length': '9' * 5000,
    })
    assert result.status_code == 413
    assert result.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('job_type', ['video', 'seedvr2', 'other', '', None, True, 1])
def test_image_queue_rejects_other_job_types(job_type, tmp_path):
    store = QueueStore(tmp_path / 'queue.sqlite3')
    with pytest.raises(QueueError) as failure:
        store.enqueue([{'prompt': 'image', 'job_type': job_type}])
    assert failure.value.status == 400
    assert store.list_jobs()['items'] == []


def test_image_queue_retains_legacy_and_explicit_image_snapshots():
    for snapshot in ({'prompt': 'legacy'}, {'prompt': 'image', 'job_type': 'image'}):
        assert validate_snapshot(snapshot)['prompt'] == snapshot['prompt']


def test_mixed_image_video_batch_is_atomic(tmp_path):
    store = QueueStore(tmp_path / 'queue.sqlite3')
    with pytest.raises(QueueError):
        store.enqueue([{'prompt': 'image', 'job_type': 'image'},
                       {'prompt': 'video', 'job_type': 'video'}])
    assert store.list_jobs()['items'] == []


def test_queue_api_cannot_dispatch_video(video_client, services):
    _, panel = services
    result = video_client.post('/api/queue', json={'prompt': 'video', 'job_type': 'video'})
    assert result.status_code == 400  # Incomplete media snapshots remain invalid.
    assert panel.QUEUE_STORE.list_jobs()['items'] == []


VIDEO = {'job_type': 'video', 'profile': 'minimax-h3', 'width': 512,
         'height': 896, 'frames': 124, 'fps': 24}


def test_video_preflight_never_allocates_or_dispatches_gpu(video_client, services, monkeypatch):
    _, panel = services
    def forbidden(*args, **kwargs):
        pytest.fail('Parameter preflight must not touch GPU or queue')
    monkeypatch.setattr(panel.QUEUE_STORE, 'enqueue', forbidden)
    monkeypatch.setattr(panel, '_execute_queue_job_sync', forbidden)
    monkeypatch.setattr(panel, '_activate_colab_control', forbidden)
    profiles = video_client.get('/api/video/profiles')
    assert profiles.status_code == 200
    assert profiles.json() == {**get_video_capabilities(), 'preflight_only': True}
    assert profiles.headers['cache-control'] == 'no-store'
    result = video_client.post('/api/video/validate', json={**VIDEO, 'vram_gb': 15})
    assert result.status_code == 200
    assert result.json() == {**validate_video_request({**VIDEO, 'vram_gb': 15}), 'preflight_only': True}
    assert result.headers['cache-control'] == 'no-store'
    invalid = video_client.post('/api/video/validate', json={**VIDEO, 'width': 513})
    assert invalid.status_code == 400
    assert invalid.json()['preflight_only'] is True
    assert invalid.json()['parameters'] is None
    seedvr2 = video_client.post('/api/video/validate', json={'job_type': 'seedvr2', 'media_type': 'video'})
    assert seedvr2.status_code == 200
    assert seedvr2.json()['parameters'] == {'media_type': 'video', 'scale': 2}


@pytest.mark.parametrize('method,path', [
    ('POST', '/api/video/profiles'), ('GET', '/api/video/validate'),
    ('DELETE', '/api/video/validate'),
])
def test_video_preflight_rejects_wrong_methods(video_client, method, path):
    result = video_client.request(method, path)
    assert result.status_code == 405
    assert result.headers['cache-control'] == 'no-store'


def test_video_capabilities_are_isolated_copies():
    first = get_video_capabilities()
    first['profiles'][0]['fps'].append(60)
    first['profiles'][0]['frame_step'] = 1
    first['seedvr2']['scales'].append(8)
    second = get_video_capabilities()
    assert second['generation_available'] is False
    assert second['duration_convention'] == 'frames / fps'
    assert second['profiles'][0]['fps'] == [24]
    assert second['profiles'][0]['frame_step'] == 17
    assert second['seedvr2']['scales'] == [1.5, 2, 4]


def test_video_dimensions_snap_deterministically_without_coercion():
    for value, nearest, floor, ceil in [(1, 32, 32, 32), (512, 512, 512, 512),
                                      (528, 544, 512, 544), (895, 896, 864, 896),
                                      (8192, 8192, 8192, 8192)]:
        assert snap32(value) == nearest
        assert snap32(value, 'floor') == floor
        assert snap32(value, 'ceil') == ceil
    for value in [float('nan'), float('inf'), -float('inf'), -1, 0, 8193, '512', True, None, [], {}]:
        with pytest.raises(ValueError):
            snap32(value)
    with pytest.raises(ValueError):
        snap32(512, 'truncate')


def test_video_frame_grid_and_snapping_cover_all_profile_counts():
    for profile in get_video_capabilities()['profiles']:
        for value in range(1, 4097):
            for mode in ('nearest', 'floor', 'ceil'):
                snapped = snap_frame_count(value, profile['id'], mode)
                assert is_valid_frame_count(snapped, profile['id'])
                assert snap_frame_count(snapped, profile['id'], mode) == snapped
    assert is_valid_frame_count(13, 'ltx-video') is False
    assert is_valid_frame_count(22, 'wan') is False
    assert snap_frame_count(30.5, 'minimax-h3') == 39
    assert snap_frame_count(30.5, 'minimax-h3', 'floor') == 22
    assert snap_frame_count(30.5, 'minimax-h3', 'ceil') == 39
    for value in [True, '25', None, float('nan'), float('inf'), -1, 0, 4097]:
        with pytest.raises(ValueError):
            snap_frame_count(value, 'wan')
        assert is_valid_frame_count(value, 'wan') is False
    with pytest.raises(ValueError):
        snap_frame_count(25, 'missing')
    with pytest.raises(ValueError):
        is_valid_frame_count(25, 'missing')
    with pytest.raises(ValueError):
        snap_frame_count(25, 'wan', 'truncate')


def test_video_playback_duration_and_seconds_to_frames():
    assert frames_to_seconds(124, 24) == 5.166667
    assert frames_to_seconds(81, 16) == 5.0625
    assert frames_to_seconds(125, 25) == 5
    assert seconds_to_frames(5.166667, 24, 'minimax-h3') == 124
    assert seconds_to_frames(5, 16, 'wan') == 81
    assert seconds_to_frames(5, 25, 'ltx-video') == 129
    assert seconds_to_frames(5, 25, 'ltx-video', 'floor') == 121
    assert seconds_to_frames(5, 25, 'ltx-video', 'ceil') == 129
    for frames, fps in [(0, 24), (float('inf'), 24), (True, 24), (1.5, 24), (1, 30), (262145, 24)]:
        with pytest.raises(ValueError):
            frames_to_seconds(frames, fps)
    for seconds, fps, profile in [(0, 24, 'wan'), (float('nan'), 24, 'wan'),
                                  (float('inf'), 24, 'wan'), (True, 24, 'wan'),
                                  ('5', 24, 'wan'), (200, 24, 'wan'), (5, 16, 'minimax-h3'),
                                  (5, 30, 'wan'), (5, 24, 'bad')]:
        with pytest.raises(ValueError):
            seconds_to_frames(seconds, fps, profile)


def test_stitch_plan_preserves_one_copy_and_rejects_invalid_trims():
    assert calculate_stitch_plan([73, 73, 90], [5, 9], 24) == {
        'frame_counts': [73, 73, 90], 'overlap_frames': [5, 9],
        'trim_start_frames': [0, 5, 9], 'kept_frames': [73, 68, 81],
        'total_frames': 222, 'duration_sec': 9.25,
    }
    assert calculate_stitch_plan([22, 39], 5)['total_frames'] == 56
    assert calculate_stitch_plan([1, 1], 0, 16)['total_frames'] == 2
    assert calculate_stitch_plan([39])['total_frames'] == 39
    assert calculate_stitch_plan([4096] * 64)['total_frames'] == 262144
    for counts, overlaps, fps in [([], 0, 24), (None, 0, 24), ([22] * 65, 0, 24),
                                  ([0], 0, 24), ([4097], 0, 24), ([True], 0, 24),
                                  ([2.5], 0, 24), ([5, 9], 5, 24), ([9, 5], 5, 24),
                                  ([5, 9], -1, 24), ([5, 9], 0.5, 24), ([5, 9], True, 24),
                                  ([5, 9], [], 24), ([5], [1], 24), ([5], -1, 24),
                                  ([5], float('nan'), 24), ([5], 0, 30)]:
        with pytest.raises(ValueError):
            calculate_stitch_plan(counts, overlaps, fps)
    counts, overlaps = [22, 39], [5]
    plan = calculate_stitch_plan(counts, overlaps)
    plan['frame_counts'][0] = 0
    plan['overlap_frames'][0] = 0
    assert counts == [22, 39]
    assert overlaps == [5]


def test_strict_video_request_types_and_memory_warnings():
    assert validate_video_request(VIDEO)['ok'] is True
    for field in ('width', 'height', 'frames', 'fps'):
        for value in [None, True, '24', float('nan'), float('inf'), [], {}]:
            invalid = validate_video_request({**VIDEO, field: value})
            assert invalid['ok'] is False
            assert invalid['parameters'] is None
            assert any(error['field'] == field for error in invalid['errors'])
    for value in [None, [], True, 'video', 1]:
        assert validate_video_request(value)['ok'] is False
    private = validate_video_request({**VIDEO, 'secret': 'private-value'})
    assert 'private-value' not in json.dumps(private)
    assert 'secret' not in json.dumps(private)
    for patch in [{'profile': 'unknown'}, {'width': 513}, {'height': 31}, {'frames': 125},
                  {'frames': 21}, {'frames': 4097}, {'fps': 16}, {'vram_gb': 0},
                  {'vram_gb': 1025}, {'vae_tiling': 1}, {'offload': 'true'}]:
        assert validate_video_request({**VIDEO, **patch})['ok'] is False
    assert [w['code'] for w in validate_video_request({**VIDEO, 'vram_gb': 15})['warnings']] == ['low_vram']
    assert [w['code'] for w in validate_video_request({**VIDEO, 'vram_gb': 22.5, 'width': 1280, 'height': 1024})['warnings']] == ['high_workload']
    assert [w['code'] for w in validate_video_request({**VIDEO, 'vram_gb': 15, 'frames': 141})['warnings']] == ['low_vram', 'high_workload']
    assert validate_video_request({**VIDEO, 'vram_gb': 40, 'frames': 141})['warnings'] == []
    assert validate_video_request({**VIDEO, 'vram_gb': 15, 'width': 513})['warnings'] == []


def test_seedvr2_controls_and_batch_rules():
    for batch in range(1, 258):
        assert is_valid_seedvr2_batch_size(batch) is (batch % 4 == 1)
    for batch in [True, '5', None, 0, 258, -3, float('inf'), float('nan'), 5.5]:
        assert is_valid_seedvr2_batch_size(batch) is False
    base = {'job_type': 'seedvr2', 'media_type': 'image'}
    assert validate_video_request(base)['parameters'] == {
        'media_type': 'image', 'scale': 2,
    }
    for color in ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none']:
        explicit = {**base, 'scale': 2, 'denoise': 0.5, 'color_correction': color,
                    'tile_size': 512, 'batch_size': 1}
        assert validate_video_request(explicit)['parameters'] == {
            key: value for key, value in explicit.items() if key != 'job_type'}
    for scale in [1.5, 2, 4]:
        assert validate_video_request({**base, 'scale': scale})['ok'] is True
    for tile in [0, 128, 512, 2048]:
        assert validate_video_request({**base, 'tile_size': tile})['ok'] is True
    for patch in [{'media_type': 'audio'}, {'color_correction': 'other'}, {'denoise': -0.1},
                  {'denoise': 1.1}, {'denoise': True}, {'tile_size': 64}, {'tile_size': 129},
                  {'tile_size': 2049}, {'tile_size': 1.5}, {'batch_size': 0}, {'batch_size': 258},
                  {'batch_size': 4}, {'batch_size': 5}, {'scale': 3}, {'scale': True},
                  {'target_short_edge': 127}, {'target_short_edge': 8193},
                  {'target_short_edge': 512, 'scale': 2}]:
        assert validate_video_request({**base, **patch})['ok'] is False
    assert validate_video_request({**base, 'target_short_edge': 2160, 'denoise': 1,
                                   'color_correction': 'adain'})['parameters']['target_short_edge'] == 2160


_GOLDEN = json.loads((Path(__file__).parent / 'fixtures' / 'video_preflight_cases.json').read_text(encoding='utf-8'))


def test_shared_golden_capabilities():
    assert get_video_capabilities() == _GOLDEN['capabilities']


@pytest.mark.parametrize('entry', _GOLDEN['cases'], ids=lambda entry: entry['name'])
def test_shared_golden_preflight_contract(entry):
    assert validate_video_request(entry['input']) == entry['expected']


@pytest.mark.parametrize('entry', [case for case in _GOLDEN['cases'] if isinstance(case['input'], dict)],
                         ids=lambda entry: entry['name'])
def test_preflight_api_matches_golden_contract(video_client, entry):
    result = video_client.post('/api/video/validate', json=entry['input'])
    assert result.status_code == (200 if entry['expected']['ok'] else 400)
    assert result.json() == {**entry['expected'], 'preflight_only': True}
    assert result.headers['cache-control'] == 'no-store'
