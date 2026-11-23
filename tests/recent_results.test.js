'use strict';
// M1: 断线后从「最近结果」补回历史，按文件名去重。直接取 index.html 中的实现运行。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '..', 'panel', 'index.html'), 'utf8');
const start = html.indexOf('const resultName = it =>');
const end = html.indexOf('\n}', html.indexOf('async function waitRecentResult')) + 2;
assert.ok(start > 0 && end > start, 'recent-results helpers not found in index.html');
const source = html.slice(start, end);

function load(responses){
  const saved = [];
  const context = vm.createContext({
    URL, DOMException, setTimeout, clearTimeout, Date, Number, Object, Array, Promise,
    document:{baseURI:'https://panel.example/moss/'},
    HIST_MAX:60, HIST:[], galleryDeletedIds:new Set(), calls:0,
    persistHistory(){}, renderOut(){}, saveGalleryResult(it){ saved.push(it); },
    galleryIdentity:it => it.id || it.url,
    api:async () => { const next = responses.shift(); context.calls++; return next || {ok:true, j:{items:[]}}; },
  });
  vm.runInContext(source + '\nthis.addResult = addResult; this.syncRecentResults = syncRecentResults; this.waitRecentResult = waitRecentResult;', context);
  return {context, saved};
}
const item = (job, name, extra={}) => ({job_id:job, status:'complete', provider:'kaggle', name, id:'kaggle:'+name,
  url:'/moss/files/'+name, prompt:'p', seed:'1', t:1000, ...extra});

test('recent results are added to history once, deduplicated by file name', async () => {
  const a = 'moss_1700000000_aaaaaaaa.png', b = 'moss_1700000001_bbbbbbbb.png';
  const {context} = load([{ok:true, j:{items:[item('j2', b, {t:2000}), item('j1', a)]}}, {ok:true, j:{items:[item('j2', b), item('j1', a)]}}]);
  context.HIST.push({url:'https://panel.example/moss/files/' + a, prompt:'p', t:1000});   // 已由实时流记录
  await context.syncRecentResults();
  await context.syncRecentResults();
  assert.deepEqual(context.HIST.map(h => h.url), [ '/moss/files/' + b, 'https://panel.example/moss/files/' + a ]);
});

test('waiting for a disconnected job returns its result; addResult merges instead of duplicating', async () => {
  const name = 'moss_1700000002_cccccccc.png';
  const {context, saved} = load([{ok:true, j:{items:[]}}, {ok:true, j:{items:[item('job', name)]}}]);
  context.setTimeout = (fn) => setTimeout(fn, 0);
  const found = await context.waitRecentResult('job', undefined);
  assert.equal(found.job_id, 'job'); assert.equal(found.name, name);
  // 另一处同步先把同一张图放进了历史
  context.HIST.push({url:found.url, name, gallerySaved:true, galleryOnly:true});
  context.addResult({url:found.url, name, provider:'kaggle', prompt:'p', basePrompt:'base', wf:'flow', t:5});
  assert.equal(context.HIST.length, 1);
  assert.equal(context.HIST[0].basePrompt, 'base'); assert.equal(context.HIST[0].galleryOnly, false);
  assert.equal(saved.length, 1);
});

test('waiting stops when the panel has no recent-results endpoint (e.g. Cloudflare build)', async () => {
  const {context} = load(Array.from({length:10}, () => ({ok:false, status:404, j:{}})));
  context.setTimeout = (fn) => setTimeout(fn, 0);
  assert.equal(await context.waitRecentResult('job', undefined), null);
  assert.equal(context.calls, 6);
});

test('network outages while waiting do not give up early', async () => {
  const name = 'moss_1700000003_dddddddd.png';
  const {context} = load([]);
  let n = 0;
  context.api = async () => { n++; if (n <= 8) throw new TypeError('offline'); return {ok:true, j:{items:[item('job', name)]}}; };
  context.setTimeout = (fn) => setTimeout(fn, 0);
  const found = await context.waitRecentResult('job', undefined);
  assert.equal(found && found.name, name); assert.equal(n, 9);
});
