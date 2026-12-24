import test from 'node:test';
import assert from 'node:assert/strict';
import { applyArtistPrompt, resolveArtistReuse } from './promptTools.js';

const artist = { id: 'a1', name: 'Ink', prompt: 'ink, fine lines' };
const item = { basePrompt: 'sunrise', prompt: 'sunrise, ink, fine lines', artist };

test('reuse restores an unchanged artist once, even after renaming it', () => {
  const renamed = { ...artist, name: 'Renamed' };
  const reused = resolveArtistReuse(item, [renamed]);
  assert.deepEqual(reused, { prompt: 'sunrise', artistId: artist.id });
  assert.equal(applyArtistPrompt(reused.prompt, renamed), item.prompt);
});

test('reuse clears the current artist for images without an artist or with incomplete metadata', () => {
  for (const record of [{ prompt: 'sunrise', artist: null }, { prompt: item.prompt }, { prompt: item.prompt, artist }]) {
    assert.deepEqual(resolveArtistReuse(record, [artist]), { prompt: record.prompt, artistId: null });
  }
});

test('reuse keeps the generated prompt when the artist was deleted or edited in place', () => {
  for (const entries of [[], [{ ...artist, prompt: 'watercolor' }]]) {
    assert.deepEqual(resolveArtistReuse(item, entries), { prompt: item.prompt, artistId: null });
  }
});

test('reuse preserves storyboard character tags omitted from the base prompt', () => {
  const prompt = 'sunrise, silver hair, ink, fine lines';
  assert.deepEqual(resolveArtistReuse({ ...item, prompt }, [artist]), { prompt, artistId: null });
});

test('a reference image without prompt metadata supplies no replacement text for image editing', () => {
  for (const reference of [{ url: '/frame.png' }, { basePrompt: '', prompt: '', artist }]) {
    assert.deepEqual(resolveArtistReuse(reference, [artist]), { prompt: '', artistId: null });
  }
});

test('reuse can rebuild missing final text from the frozen artist, including legacy strings', () => {
  for (const saved of [artist, artist.prompt]) {
    const reused = resolveArtistReuse({ basePrompt: item.basePrompt, artist: saved }, []);
    assert.deepEqual(reused, { prompt: item.prompt, artistId: null });
  }
});
