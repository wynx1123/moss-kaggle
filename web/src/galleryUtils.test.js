import test from 'node:test';
import assert from 'node:assert/strict';
import {
  collectGalleryTags,
  filterGalleryItems,
  formatShareLink,
  mergeProjectSummaries,
  parseTagInput,
  validateProjectName,
} from './galleryUtils.js';
import {
  resolveGalleryDeleteUrl,
  resolveGalleryImageUrl,
  resolveGalleryPreviewUrl,
  resolveGalleryThumbUrl,
} from './api.js';

test('validateProjectName trims valid names and rejects empty, too-long, slashes, control chars, and reserved names', () => {
  assert.deepEqual(validateProjectName('  赛博海报 2026  '), {
    ok: true,
    name: '赛博海报 2026',
    error: '',
  });
  assert.equal(validateProjectName('a'.repeat(80)).ok, true);
  assert.equal(validateProjectName('a'.repeat(81)).ok, false);
  assert.equal(validateProjectName('').ok, false);
  assert.equal(validateProjectName('   ').ok, false);
  assert.equal(validateProjectName(null).ok, false);
  assert.equal(validateProjectName('foo/bar').ok, false);
  assert.equal(validateProjectName('foo\\bar').ok, false);
  assert.equal(validateProjectName('bad\x00name').ok, false);
  assert.equal(validateProjectName('bad\nname').ok, false);
  assert.equal(validateProjectName('bad\x7fname').ok, false);
  assert.equal(validateProjectName('.').ok, false);
  assert.equal(validateProjectName('..').ok, false);
  assert.equal(validateProjectName('__none__').ok, false);
});

test('parseTagInput splits comma, Chinese comma, space, and newline, deduplicates, truncates to 40 chars, and caps at 30', () => {
  assert.deepEqual(
    parseTagInput(' anime, 角色设计，Cyberpunk\nANIME   插画  \t  光影 '),
    ['anime', '角色设计', 'Cyberpunk', '插画', '光影'],
  );

  const longTag = 'x'.repeat(55);
  assert.deepEqual(parseTagInput(longTag), ['x'.repeat(40)]);

  const fortyTags = Array.from({ length: 40 }, (_, i) => `tag_${i + 1}`).join(', ');
  const parsed = parseTagInput(fortyTags);
  assert.equal(parsed.length, 30);
  assert.equal(parsed[0], 'tag_1');
  assert.equal(parsed[29], 'tag_30');
});

test('formatShareLink generates url, markdown with sanitized alt, and bbcode formats', () => {
  const url = 'https://img.example.com/file/koma_01.png';
  assert.equal(formatShareLink(url, 'url'), url);
  assert.equal(formatShareLink(url), url);
  assert.equal(formatShareLink(url, 'markdown', 'Neon [City]\nPoster'), '![Neon City Poster](https://img.example.com/file/koma_01.png)');
  assert.equal(formatShareLink(url, 'markdown', '[]'), '![MOSS image](https://img.example.com/file/koma_01.png)');
  assert.equal(formatShareLink(url, 'bbcode'), '[img]https://img.example.com/file/koma_01.png[/img]');
  assert.equal(formatShareLink('', 'markdown'), '');
});

test('filterGalleryItems filters by project, uncategorized, provider, tag, favorite, cloud, and search query', () => {
  const items = [
    {
      provider: 'kaggle',
      name: 'koma_1.png',
      prompt: 'cyberpunk rainy street',
      project: '海报企划',
      tags: ['Cyberpunk', '夜景'],
      favorite: true,
      cloud_url: 'https://cdn.example.com/1.png',
      seed: '1001',
    },
    {
      provider: 'colab',
      name: 'koma_2.png',
      prompt: 'watercolor forest cottage',
      project: '',
      tags: ['水彩', '风景'],
      favorite: false,
      cloud_url: '',
      seed: '2002',
    },
    {
      provider: 'kaggle',
      name: 'koma_3.png',
      prompt: 'mecha hangar blueprint',
      wf: 'moss_sft',
      project: '角色设定',
      tags: ['机甲', 'cyberpunk'],
      favorite: false,
      cloud_url: 'https://cdn.example.com/3.png',
      seed: '3003',
    },
  ];

  assert.equal(filterGalleryItems(items, { projectFilter: 'all' }).length, 3);
  assert.deepEqual(
    filterGalleryItems(items, { projectFilter: '__none__' }).map((i) => i.name),
    ['koma_2.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { projectFilter: '海报企划' }).map((i) => i.name),
    ['koma_1.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { tagFilter: 'cyberpunk' }).map((i) => i.name),
    ['koma_1.png', 'koma_3.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { onlyCloud: true, providerFilter: 'kaggle' }).map((i) => i.name),
    ['koma_1.png', 'koma_3.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { onlyFav: true }).map((i) => i.name),
    ['koma_1.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { query: 'moss_sft' }).map((i) => i.name),
    ['koma_3.png'],
  );
  assert.deepEqual(
    filterGalleryItems(items, { query: '水彩' }).map((i) => i.name),
    ['koma_2.png'],
  );
});

test('collectGalleryTags and mergeProjectSummaries aggregate counts accurately', () => {
  const items = [
    { name: 'a.png', project: '企划A', tags: ['插画', '角色'] },
    { name: 'b.png', project: '企划A', tags: ['插画', '夜景'] },
    { name: 'c.png', project: '', tags: ['角色'] },
  ];
  const tags = collectGalleryTags(items);
  assert.equal(tags[0].count, 2);
  assert.equal(tags.length, 3);

  const summary = mergeProjectSummaries(items, [
    { name: '空项目', count: 0 },
    { name: '企划A', count: 99 },
  ]);
  assert.equal(summary.total, 3);
  assert.equal(summary.uncategorized, 1);
  assert.deepEqual(
    summary.projects.map((p) => [p.name, p.count]),
    [['空项目', 0], ['企划A', 2]],
  );
});

test('three-tier gallery media URLs resolve cleanly for Python Server and Cloudflare providerBases', () => {
  const item = { provider: 'colab', name: 'koma_1700000000_a1b2c3d4.png' };
  // Relative server mode
  assert.equal(
    resolveGalleryThumbUrl(item, 'kaggle', {}),
    'api/gallery/colab/koma_1700000000_a1b2c3d4.png/thumbnail',
  );
  assert.equal(
    resolveGalleryPreviewUrl(item, 'kaggle', {}),
    'api/gallery/colab/koma_1700000000_a1b2c3d4.png/preview',
  );
  assert.equal(
    resolveGalleryImageUrl(item, 'kaggle', {}),
    'files/koma_1700000000_a1b2c3d4.png',
  );

  // Cloudflare providerBases mode
  const cfEdge = { deployment: 'cloudflare', providerBases: { kaggle: '/kaggle', colab: '/colab/' } };
  assert.equal(
    resolveGalleryThumbUrl(item, 'kaggle', cfEdge),
    '/colab/api/gallery/colab/koma_1700000000_a1b2c3d4.png/thumbnail',
  );
  assert.equal(
    resolveGalleryPreviewUrl(item, 'kaggle', cfEdge),
    '/colab/api/gallery/colab/koma_1700000000_a1b2c3d4.png/preview',
  );
  assert.equal(
    resolveGalleryImageUrl(item, 'kaggle', cfEdge),
    '/colab/files/koma_1700000000_a1b2c3d4.png',
  );
  assert.equal(
    resolveGalleryDeleteUrl(item, 'kaggle', cfEdge),
    '/colab/api/gallery/colab/koma_1700000000_a1b2c3d4.png',
  );

  // Fallback when item has no filename
  const blobItem = { url: 'https://example.com/temp.png' };
  assert.equal(resolveGalleryThumbUrl(blobItem, 'kaggle', {}), 'https://example.com/temp.png');
  assert.equal(resolveGalleryPreviewUrl(blobItem, 'kaggle', {}), 'https://example.com/temp.png');
});
