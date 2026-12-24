"""Artist strings persist across provider processes without losing concurrent edits."""
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location('artist_library', Path(__file__).parents[1] / 'panel' / 'artist_library.py')
artists = module_from_spec(spec)
spec.loader.exec_module(artists)


def test_providers_share_saved_library_and_reject_stale_updates(tmp_path):
    kaggle = artists.ArtistLibrary(tmp_path / 'artists.sqlite3')
    colab = artists.ArtistLibrary(tmp_path / 'artists.sqlite3')
    assert kaggle.snapshot() == {'revision': 0, 'entries': []}
    entry = {'id': 'a', 'name': '水彩', 'prompt': 'artist:a, (artist:b:1.2)'}
    assert kaggle.save([entry], 0)['revision'] == 1
    assert colab.snapshot()['entries'] == [entry]
    with pytest.raises(artists.ArtistLibraryConflict):
        colab.save([], 0)
    assert kaggle.snapshot()['entries'] == [entry]


def test_concurrent_revision_writes_have_one_winner(tmp_path):
    panels = [artists.ArtistLibrary(tmp_path / 'artists.sqlite3') for _ in range(2)]
    def write(index):
        try:
            panels[index].save([{'id': str(index), 'name': str(index), 'prompt': 'artist:' + str(index)}], 0)
            return 'saved'
        except artists.ArtistLibraryConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, range(2))) == ['conflict', 'saved']
    assert panels[0].snapshot()['revision'] == 1


@pytest.mark.parametrize('entries', [[{'id': 'x', 'name': 'x', 'prompt': ''}],
                                   [{'id': 'x', 'name': 'x', 'prompt': 'a'}] * 2,
                                   [{'id': 'x', 'name': 'x', 'prompt': 'a' * 10001}]])
def test_invalid_library_does_not_replace_saved_entries(tmp_path, entries):
    library = artists.ArtistLibrary(tmp_path / 'artists.sqlite3')
    with pytest.raises(ValueError):
        library.save(entries, 0)
    assert library.snapshot() == {'revision': 0, 'entries': []}
