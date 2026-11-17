"""Durable cross-provider gallery metadata, including stale-import deletion."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from panel.gallery_library import GalleryLibrary, GalleryError, MAX_SEED


NAME = 'moss_1700000000_1234abcd.png'


def test_providers_share_durable_gallery_but_same_name_is_independent(tmp_path):
    path = tmp_path / 'gallery.sqlite3'
    colab, kaggle = GalleryLibrary(path), GalleryLibrary(path)
    colab.record('colab', NAME, {'prompt': 'lake', 'size': '512x512', 't': 5})
    kaggle.record('kaggle', NAME, {'prompt': 'forest', 'size': '1024x1024', 't': 10})
    page = GalleryLibrary(path).listing()
    assert page['total'] == 2
    assert [(item['provider'], item['prompt'], item['size']) for item in page['items']] == [
        ('kaggle', 'forest', '1024x1024'), ('colab', 'lake', '512x512')]
    assert all(item['name'] == NAME for item in page['items'])


def test_cache_scan_and_partial_old_hist_import_preserve_saved_parameters(tmp_path):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    artist = {'id': 'a', 'name': 'Watercolor', 'prompt': '(artist:a:1.2)'}
    original = library.record('colab', NAME, {'prompt': 'full prompt', 'basePrompt': 'lake', 'neg': 'text',
        'artist': artist, 'steps': 8, 'seed': MAX_SEED, 'wf': 'six-lora', 'favorite': True, 'upscale': True,
        'size': '512x512', 't': 1700000000000})
    assert original['seed'] == str(MAX_SEED)
    merged = library.record('colab', NAME, {'size': '512x512', 'prompt': '', 'basePrompt': None,
        'neg': '  ', 'artist': {'id': '', 'name': '', 'prompt': None}, 'favorite': False, 'upscale': False})
    assert merged['prompt'] == 'full prompt' and merged['basePrompt'] == 'lake'
    assert merged['neg'] == 'text' and merged['artist'] == artist
    assert merged['seed'] == str(MAX_SEED) and merged['steps'] == 8 and merged['wf'] == 'six-lora'
    assert merged['t'] == original['t'] and merged['favorite'] is False and merged['upscale'] is False
    assert library.record('colab', NAME) == merged


def test_legacy_artist_text_and_nested_partial_snapshot_are_supported(tmp_path):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    item = library.record('colab', NAME, {'artist': 'artist:a', 'seed': '00042'})
    assert item['artist'] == 'artist:a' and item['seed'] == '42'
    library.record('colab', NAME, {'artist': {'name': 'A', 'prompt': 'artist:a'}})
    item = library.record('colab', NAME, {'artist': {'id': 'a'}})
    assert item['artist'] == {'id': 'a', 'name': 'A', 'prompt': 'artist:a'}


def test_identity_and_time_order_support_stable_pagination(tmp_path):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    first = library.record('colab', NAME, {'prompt': 'first'})
    assert first['t'] == 1700000000000
    library.record('colab', 'moss_1700000010_1234abcd.png')
    library.record('kaggle', 'moss_1700000020_1234abcd.png')
    assert library.listing(limit=1, offset=1)['items'][0]['t'] == 1700000010000
    assert library.listing(limit=1, offset=100) == {'items': [], 'total': 3}


def test_old_hist_urls_and_private_unknown_fields_are_never_persisted(tmp_path):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    result = library.record('colab', NAME, {'prompt': 'lake', 'url': 'https://evil.example/private',
        'src': 'data:image/png;base64,secret', 'path': '/private/access.json', 'credentials': 'private-key',
        'artist': {'id': 'a', 'name': 'A', 'prompt': 'artist:a', 'token': 'private-token'}})
    assert set(result) == {'provider', 'name', 't', 'prompt', 'artist'}
    text = json.dumps(library.listing())
    assert 'private' not in text and 'evil' not in text and 'base64' not in text


def test_two_panel_processes_do_not_lose_disjoint_concurrent_metadata(tmp_path):
    path = tmp_path / 'gallery.sqlite3'
    panels = [GalleryLibrary(path), GalleryLibrary(path)]
    panels[0].record('colab', NAME, {'prompt': 'lake'})
    barrier = threading.Barrier(2)
    def update(index):
        barrier.wait()
        return panels[index].record('colab', NAME, {'favorite': True} if index == 0 else {'size': '1024x1024'})
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(update, range(2)))
    item = panels[0].listing()['items'][0]
    assert item['prompt'] == 'lake' and item['favorite'] and item['size'] == '1024x1024'


@pytest.mark.parametrize('provider,name', [
    ('other', NAME), ('colab', '../'+NAME), ('kaggle', 'https://example.com/'+NAME),
    ('colab', NAME.upper()), ('colab', 'moss_１７００００００００_1234abcd.png'),
    ('colab', 'moss_1700000000_1234abcd.png?token=x'), ('colab', '/tmp/'+NAME), ('colab', None),
])
def test_invalid_identity_rejected_without_touching_database(tmp_path, provider, name):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    for operation in (lambda: library.record(provider, name), lambda: library.delete(provider, name),
                      lambda: library.is_deleted(provider, name)):
        with pytest.raises(GalleryError): operation()
    assert library.listing()['total'] == 0


@pytest.mark.parametrize('metadata', [
    [], {'prompt': 'x'*20001}, {'neg': 7}, {'wf': '\x00'}, {'artist': []},
    {'artist': {'prompt': 'x'*10001}}, {'steps': True}, {'steps': 0}, {'steps': 1001},
    {'seed': MAX_SEED+1}, {'seed': True}, {'seed': '0x42'}, {'seed': '-2'},
    {'favorite': 1}, {'upscale': 'yes'}, {'size': '0x512'}, {'size': '65536x512'},
    {'size': [512, 512]}, {'t': -1}, {'t': True}, {'t': float('nan')},
])
def test_invalid_parameters_leave_existing_metadata_unchanged(tmp_path, metadata):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    previous = library.record('colab', NAME, {'prompt': 'lake'})
    with pytest.raises(GalleryError): library.record('colab', NAME, metadata)
    assert library.listing()['items'] == [previous]


@pytest.mark.parametrize('limit,offset', [(0, 0), (501, 0), (True, 0), (200, -1), (200, True)])
def test_invalid_pagination(tmp_path, limit, offset):
    with pytest.raises(GalleryError): GalleryLibrary(tmp_path / 'gallery.sqlite3').listing(limit, offset)


def test_delete_is_persistent_idempotent_and_does_not_affect_other_provider(tmp_path):
    path = tmp_path / 'gallery.sqlite3'
    library = GalleryLibrary(path)
    library.record('colab', NAME, {'prompt': 'lake'})
    library.record('kaggle', NAME, {'prompt': 'forest'})
    assert library.delete('colab', NAME) is True
    assert library.delete('colab', NAME) is False
    reopened = GalleryLibrary(path)
    assert reopened.is_deleted('colab', NAME) and not reopened.is_deleted('kaggle', NAME)
    with pytest.raises(GalleryError, match='已从图库删除'):
        reopened.record('colab', NAME, {'prompt': 'old browser import'})
    assert reopened.listing()['total'] == 1 and reopened.listing()['items'][0]['provider'] == 'kaggle'


def test_delete_unknown_image_blocks_a_late_old_cache_scan(tmp_path):
    library = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    assert library.delete('colab', NAME) is False
    assert library.is_deleted('colab', NAME)
    with pytest.raises(GalleryError): library.record('colab', NAME, {'size': '512x512'})


def test_concurrent_delete_and_old_import_cannot_resurrect_image(tmp_path):
    path = tmp_path / 'gallery.sqlite3'
    panels = [GalleryLibrary(path), GalleryLibrary(path)]
    panels[0].record('colab', NAME, {'prompt': 'lake'})
    barrier = threading.Barrier(2)
    def operation(index):
        barrier.wait()
        if index == 0:
            return panels[index].delete('colab', NAME)
        try:
            return panels[index].record('colab', NAME, {'favorite': True})
        except GalleryError:
            return 'deleted first'
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(operation, range(2)))
    assert panels[0].listing() == {'items': [], 'total': 0}
    assert panels[1].is_deleted('colab', NAME)
    with pytest.raises(GalleryError): panels[1].record('colab', NAME)
