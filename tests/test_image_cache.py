"""Cold image recovery and private offline reads for managed Colab panels."""
import stat
import struct
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from panel.image_cache import ImageCache, ImageFetchError, MAX_IMAGE_BYTES


NAME = 'koma_1234567890_a1b2c3d4.png'
URL = 'https://gpu-test.trycloudflare.com'
KEY = 'private-gateway-test-key'


def chunk(kind, value):
    return struct.pack('>I', len(value)) + kind + value + struct.pack('>I', zlib.crc32(kind + value) & 0xffffffff)


PNG = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b'\x00\xff\x00\x00')) + chunk(b'IEND', b'')


def mock_http(monkeypatch, handler):
    real_client = httpx.Client
    settings = []
    def client(**kwargs):
        settings.append(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx, 'Client', client)
    return settings


@pytest.mark.parametrize('failure', [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError])
def test_cold_network_failure_retries_once_and_caches_private_png(tmp_path, monkeypatch, failure):
    calls = []
    def response(request):
        calls.append(request)
        if len(calls) == 1:
            raise failure('secret upstream URL ' + URL + ' key ' + KEY, request=request)
        return httpx.Response(200, content=PNG, headers={'content-type': 'image/png'})
    settings = mock_http(monkeypatch, response)
    cache = ImageCache(tmp_path / 'images')
    output = cache.fetch(URL, NAME, KEY)
    assert len(calls) == 2
    assert str(calls[0].url) == URL + '/files/' + NAME
    assert calls[0].headers['host'] == 'gpu-test.trycloudflare.com'
    assert calls[0].headers['authorization'] == 'Bearer ' + KEY
    assert settings[0]['timeout'].connect == settings[0]['timeout'].read == 12
    assert output.read_bytes() == PNG
    assert not list(output.parent.glob('.image-*'))
    if stat.S_IMODE(output.stat().st_mode) != 0o666:  # Windows chmod supports the read-only bit only.
        assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_cached_png_is_available_offline_without_any_network_client(tmp_path, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=PNG))
    cache = ImageCache(tmp_path / 'images')
    output = cache.fetch(URL, NAME, KEY)
    def unavailable(**kwargs):
        raise AssertionError('Cached reads must not create an HTTP client')
    monkeypatch.setattr(httpx, 'Client', unavailable)
    assert cache.fetch(None, NAME, None) == output
    assert ImageCache(output.parent).fetch('', NAME, '') == output


def test_404_is_not_retried_or_cached(tmp_path, monkeypatch):
    calls = []
    mock_http(monkeypatch, lambda request: (calls.append(request) or httpx.Response(404)))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 404
    assert len(calls) == 1
    assert not (tmp_path / NAME).exists()


def test_5xx_retries_once_then_returns_a_public_error(tmp_path, monkeypatch):
    calls = []
    mock_http(monkeypatch, lambda request: (calls.append(request) or httpx.Response(503, content=KEY.encode())))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 502
    assert len(calls) == 2
    assert URL not in str(failure.value) and KEY not in str(failure.value)


def test_repeated_timeout_returns_504_without_leaking_connection_details(tmp_path, monkeypatch):
    calls = []
    def response(request):
        calls.append(request)
        raise httpx.ReadTimeout(URL + ' ' + KEY, request=request)
    mock_http(monkeypatch, response)
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 504
    assert len(calls) == 2
    assert URL not in str(failure.value) and KEY not in str(failure.value)


@pytest.mark.parametrize('data,content_type', [(b'<html>login</html>', 'text/html'),
                                             (b'not a png', 'image/png'),
                                             (b'\x89PNG\r\n\x1a\n', 'image/png'),
                                             (PNG[:-5], 'image/png'),
                                             (PNG[:-1] + b'X', 'image/png')])
def test_invalid_images_are_not_cached_or_retried(tmp_path, monkeypatch, data, content_type):
    calls = []
    mock_http(monkeypatch, lambda request: (calls.append(request) or httpx.Response(200, content=data, headers={'content-type': content_type})))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 502
    assert len(calls) == 1
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('name', ['../' + NAME, 'sub/' + NAME, '..\\' + NAME, NAME + '?x=1', 'koma_123_DEADBEEF.png', 'anything.png'])
def test_invalid_filenames_never_touch_the_network(tmp_path, monkeypatch, name):
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: pytest.fail('Invalid path contacted upstream'))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, name, KEY)
    assert failure.value.status == 404
    assert not list(tmp_path.iterdir())


def test_oversized_content_length_is_rejected_before_caching(tmp_path, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=PNG, headers={'content-length': str(MAX_IMAGE_BYTES + 1)}))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 413
    assert not list(tmp_path.iterdir())


def test_offline_cache_miss_is_actionable(tmp_path):
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(None, NAME, None)
    assert failure.value.status == 503


def test_simultaneous_readers_download_one_complete_image(tmp_path, monkeypatch):
    calls = []
    mock_http(monkeypatch, lambda request: (calls.append(request) or httpx.Response(200, content=PNG)))
    cache = ImageCache(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda _: cache.fetch(URL, NAME, KEY), range(4)))
    assert len(calls) == 1
    assert all(output.read_bytes() == PNG for output in outputs)


def test_timeout_partway_through_stream_restarts_without_partial_cache(tmp_path, monkeypatch):
    calls = []
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield PNG[:40]
            raise httpx.ReadTimeout('upstream body stalled ' + KEY)
    def response(request):
        calls.append(request)
        return httpx.Response(200, stream=Interrupted()) if len(calls) == 1 else httpx.Response(200, content=PNG)
    mock_http(monkeypatch, response)
    output = ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert output.read_bytes() == PNG
    assert len(calls) == 2
    assert list(tmp_path.iterdir()) == [output]


def test_stream_size_limit_does_not_depend_on_content_length(tmp_path, monkeypatch):
    class Chunks(httpx.SyncByteStream):
        def __iter__(self):
            yield PNG[:40]
            yield PNG[40:]
    import panel.image_cache as cache_module
    monkeypatch.setattr(cache_module, 'MAX_IMAGE_BYTES', len(PNG) - 1)
    mock_http(monkeypatch, lambda request: httpx.Response(200, stream=Chunks()))
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 413
    assert not list(tmp_path.iterdir())


def test_atomic_replace_failure_cleans_private_temporary_file(tmp_path, monkeypatch):
    import panel.image_cache as cache_module
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=PNG))
    def cannot_replace(*args):
        raise OSError('private filesystem path')
    monkeypatch.setattr(cache_module.os, 'replace', cannot_replace)
    with pytest.raises(ImageFetchError) as failure:
        ImageCache(tmp_path).fetch(URL, NAME, KEY)
    assert failure.value.status == 503
    assert not list(tmp_path.iterdir())
    assert 'private filesystem path' not in str(failure.value)


def test_discard_waits_for_same_name_download_and_removes_complete_png(tmp_path, monkeypatch):
    downloading, release, deleting = threading.Event(), threading.Event(), threading.Event()
    def respond(request):
        downloading.set()
        assert release.wait(3), 'Test failed to release the download'
        return httpx.Response(200, content=PNG)
    mock_http(monkeypatch, respond)
    cache = ImageCache(tmp_path)
    def discard():
        deleting.set()
        return cache.discard(NAME)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fetched = pool.submit(cache.fetch, URL, NAME, KEY)
        assert downloading.wait(3)
        deleted = pool.submit(discard)
        assert deleting.wait(3)
        release.set()
        assert fetched.result(timeout=3) == tmp_path/NAME
        assert deleted.result(timeout=3) is True
    assert not (tmp_path/NAME).exists()
    assert cache.discard(NAME) is False
    assert not list(tmp_path.glob('.image-*'))


def test_discard_invalid_path_preserves_neighbor_and_valid_image(tmp_path):
    cache = ImageCache(tmp_path/'images')
    (cache.path/NAME).write_bytes(PNG)
    neighbor = tmp_path/'neighbor.png'
    neighbor.write_bytes(PNG)
    with pytest.raises(ImageFetchError) as failure:
        cache.discard('../neighbor.png')
    assert failure.value.status == 404
    assert neighbor.read_bytes() == PNG and (cache.path/NAME).read_bytes() == PNG
