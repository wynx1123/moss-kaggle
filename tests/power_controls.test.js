'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {providerOf,errorMessage,presentation,isQueued,phaseLabel,powerBadge} = require('../panel/power_controls.js');

test('Colab stopping uses Google confirmation and Colab official link despite a stale Kaggle URL', () => {
  const view = presentation({runtime_provider:'colab', phase:'stopping', stop_requested:true,
    kaggle_url:'https://www.kaggle.com/code/stale/kernel', runtime_url:'https://colab.research.google.com/drive/owned?token=private',
    last_error:{type:'RuntimeApiError',status:403}});
  assert.equal(view.provider,'colab'); assert.equal(view.showStopLink,true);
  assert.equal(view.stopLink,'https://colab.research.google.com/drive/owned');
  for (const text of [view.stopLabel, view.stopHint, view.policyHint, view.powerSummary, view.queueStopHint]) {
    assert.doesNotMatch(text,/Kaggle|Cancel Run/);
  }
  assert.match(view.stopHint,/Google/);
  assert.equal(view.error,'平台接口请求失败（HTTP 403）');
});

test('Edge provider fills missing status fields and only official platform URLs are accepted', () => {
  assert.equal(providerOf({}, {currentProvider:'colab'}),'colab');
  assert.equal(providerOf({runtime_provider:'kaggle'}, {currentProvider:'colab'}),'kaggle');
  const view = presentation({phase:'stopping',runtime_url:'https://colab.research.google.com.attacker.example/drive'}, {currentProvider:'colab'});
  assert.equal(view.stopLink,'https://colab.research.google.com/');
  assert.equal(view.showStopLink,true);
  assert.equal(presentation({runtime_provider:'kaggle',phase:'off'}).showStopLink,false);
  assert.equal(presentation({runtime_provider:'kaggle',phase:'stopping',runtime_url:'https://www.kaggle.com/code/owner/kernel'}).stopLink,
    'https://www.kaggle.com/code/owner/kernel');
});

test('Structured errors produce readable messages and do not stringify arbitrary private fields', () => {
  assert.equal(errorMessage({error:{message:'运行时连接失败'}}),'运行时连接失败');
  assert.equal(errorMessage({detail:[{msg:'需要有效凭据'}, {message:'请重新登录'}]}),'需要有效凭据；请重新登录');
  assert.equal(errorMessage({type:'ModelDatasetAccessError'}),'模型数据集不可访问');
  assert.equal(errorMessage({token:'private'}),'操作失败，请刷新状态后重试');
  const cycle = {}; cycle.message=cycle;
  assert.doesNotMatch(errorMessage(cycle),/\[object Object\]|private/);
});

test('Both pages load runtime helper before inline status code and all inline JavaScript compiles', () => {
  for(const name of ['index','admin']) {
    const html = fs.readFileSync(require.resolve('../panel/'+name+'.html'),'utf8');
    assert.equal((html.match(/src="power_controls\.js\?v=3\.0\.0"/g)||[]).length,1);
    assert.ok(html.indexOf('src="power_controls.js?v=3.0.0"') < html.indexOf('window.KomaRuntimeStatus.presentation(s)'));
    let count=0;
    for(const match of html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)) {
      new vm.Script(match[1], {filename:name+'.html:inline'+count++});
    }
    assert.ok(count>0);
    assert.doesNotMatch(html,/"最近错误：" \+ s\.last_error/);
  }
});

test('Power badge names every phase; stop and off win over stale task counts', () => {
  const kaggle = extra => ({runtime_provider:'kaggle', settings:{idle_minutes:30}, ...extra});
  assert.equal(powerBadge(kaggle({phase:'checking'})),'检查状态中');
  assert.equal(powerBadge(kaggle({phase:'booting'})),'开机中');
  assert.equal(powerBadge(kaggle({phase:'deploying'})),'部署中');
  assert.equal(powerBadge(kaggle({phase:'error'})),'引擎异常');
  assert.equal(powerBadge(kaggle({phase:'booting',kaggle:'QUEUED'})),'排队中');
  assert.equal(powerBadge(kaggle({phase:'ready'})),'就绪');
  assert.equal(powerBadge(kaggle({phase:'ready',activity:{ready:true,pending:0,idle_seconds:600}})),'空闲关机剩余 20 分钟');
  assert.equal(powerBadge(kaggle({phase:'ready',settings:{idle_minutes:0},activity:{ready:true,pending:0,idle_seconds:600}})),'空闲关机已关闭');
  assert.equal(powerBadge(kaggle({phase:'ready',activity:{ready:true,pending:2,idle_seconds:0}})),'2 项任务 · 暂停空闲计时');
  assert.equal(powerBadge(kaggle({phase:'deploying',activity:{ready:false,pending:1,idle_seconds:0}})),'部署中 · 1 项任务');
  for (const phase of ['stopping','off']) {
    const label = powerBadge(kaggle({phase,kaggle:'QUEUED',activity:{ready:true,pending:3,idle_seconds:0}}));
    assert.equal(label, phase === 'off' ? '已关机' : '等待平台确认停止');
  }
});

test('Kaggle queue is shown for panel booting, Cloudflare deploying and a still-serving old instance', () => {
  assert.equal(isQueued({runtime_provider:'kaggle',phase:'booting',kaggle:'QUEUED'}),true);
  assert.equal(isQueued({runtime_provider:'kaggle',phase:'deploying',kaggle:'QUEUED'}),true);
  assert.equal(phaseLabel({runtime_provider:'kaggle',phase:'deploying',kaggle:'QUEUED'}),'排队中');
  const serving = {runtime_provider:'kaggle',phase:'ready',kaggle:'QUEUED',settings:{idle_minutes:30},activity:{ready:true,pending:0,idle_seconds:0}};
  assert.equal(phaseLabel(serving),'就绪 · 新实例排队中');
  assert.equal(powerBadge(serving),'空闲关机剩余 30 分钟 · 新实例排队中');
  const view = presentation(serving);
  assert.equal(view.queued,true); assert.match(view.phaseHint,/当前实例仍可出图/);
  for (const phase of ['stopping','off','error','checking']) assert.equal(isQueued({runtime_provider:'kaggle',phase,kaggle:'QUEUED'}),false,phase);
  assert.equal(isQueued({runtime_provider:'colab',phase:'booting',kaggle:'QUEUED'}),false);
  assert.equal(presentation({runtime_provider:'kaggle',phase:'booting',kaggle:'RUNNING'}).queued,false);
});
