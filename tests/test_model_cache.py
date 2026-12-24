import asyncio
import hashlib
from types import SimpleNamespace

import httpx
import pytest
from model_cache import ModelCache, CacheError


def test_p1_5_download_without_size_uses_capacity(tmp_path,monkeypatch):
    import model_cache
    data = b'verified weights'
    capacity = 30 * 1024**3
    cache = ModelCache(tmp_path / 'cache')
    cache.configure({'max_bytes': capacity, 'min_free_bytes': 0})
    # Exercise the exact capacity boundary independently of the runner's free space.
    monkeypatch.setattr(model_cache.shutil, 'disk_usage', lambda path: SimpleNamespace(free=capacity))
    monkeypatch.setattr(model_cache,'public_https',lambda url:None)
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(lambda req:httpx.Response(200,content=data)),**kw))
    entry={'name':'tiny.gguf','source':'r2','url':'https://assets.example/tiny.gguf','sha256':hashlib.sha256(data).hexdigest()}
    assert cache.validate(entry)[1] == capacity
    assert asyncio.run(cache.fetch(entry))['ok']
    assert (cache.root/'tiny.gguf').read_bytes()==data


@pytest.mark.parametrize('headers',[{'Content-Length':'101'},{}])
def test_p1_5_download_capacity_bounds_headers_and_stream(tmp_path,monkeypatch,headers):
    import model_cache
    cache=ModelCache(tmp_path/'cache');cache.configure({'max_bytes':100,'min_free_bytes':0})
    monkeypatch.setattr(model_cache,'public_https',lambda url:None)
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):yield b'x'*101
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(lambda req:httpx.Response(200,headers=headers,stream=Stream())),**kw))
    with pytest.raises(CacheError):asyncio.run(cache.fetch({'name':'tiny.gguf','source':'r2','url':'https://assets.example/tiny.gguf','sha256':'a'*64}))
    assert not list(cache.root.rglob('*.part'))
