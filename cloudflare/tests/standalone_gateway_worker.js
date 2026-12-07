// Real DO generation receipts, alarms, GPU gateway, D1, R2 and KV. The fixture
// only replaces platform allocation with an already-running local GPU gateway.
import { handleGeneration } from '../src/standalone/gateway.js';
import { KomaRuntime, handleRuntimeApi } from '../src/standalone/runtime.js';
import { checkWorkflow, installWorkflow, activateRuntimeWorkflow, offRuntimeWorkflow } from '../src/standalone/workflows.js';
import { ensureSchema, readImage, getActiveWorkflow, putWorkflow, setActiveWorkflow, handleStorageApi } from '../src/standalone/storage.js';

export class FixtureRuntime extends KomaRuntime {
  async fixtureConfigure(origin, online = true) {
    await this.controller.initialize('colab');
    return this.controller.update({ phase: online ? 'ready' : 'off', desired: online ? 'on' : 'off',
      url: online ? this.controller.env.GPU_URL : '', gateway_key: 'standalone-fixture-gateway-key',
      instance: 'local-fixture-instance', origin, base: '/koma-colab', control_url: origin + '/koma-colab' });
  }
  async alarm() {
    const state = await this.controller.read();
    if (state.phase !== 'ready') return;
    try { await this.controller.drainJobs(state); }
    finally {
      const jobs = await this.controller.listGenerations();
      if (jobs.some(job => !['complete', 'error'].includes(job.phase))) await this.controller.schedule(100);
    }
  }
}

export default {
  async fetch(request, bindings, ctx) {
    const env = bindings, runtime = env.KOMA_RUNTIMES.getByName('colab');
    const url = new URL(request.url), context = { request, env, provider: 'colab', base: '/koma-colab', origin: url.origin, ctx };
    await ensureSchema(env);
    if (url.pathname === '/__fixture/off') { await runtime.fixtureConfigure(url.origin, false); return Response.json({ ok: true }); }
    if (url.pathname === '/__fixture/on') { await runtime.fixtureConfigure(url.origin); return Response.json({ ok: true }); }
    if (url.pathname === '/__fixture/jobs') return Response.json(await Promise.all((await runtime.listGenerations()).map(job => runtime.getGeneration(job.id))));
    if (url.pathname === '/__fixture/native') {
      const state = await runtime.snapshot('colab');
      return Response.json({ provider: state.provider, has_gateway_key: Boolean(state.gateway_key) });
    }
    if (url.pathname === '/__fixture/snapshot') {
      const provider = url.searchParams.get('provider') || 'colab', stub = env.KOMA_RUNTIMES.getByName(provider);
      return Response.json(await stub.publicSnapshot(provider));
    }
    if (url.pathname === '/__fixture/settings') {
      const provider = url.searchParams.get('provider') || 'colab', stub = env.KOMA_RUNTIMES.getByName(provider);
      return Response.json(await stub.settings(provider, request.method === 'POST' ? await request.json() : undefined));
    }
    if (url.pathname.startsWith('/api/runtime-')) return await handleRuntimeApi(context, url.pathname);
    if (url.pathname === '/__fixture/workflows') {
      const body = await request.json();
      if (body.action === 'save') return Response.json(await putWorkflow(env, body.name, body.workflow));
      if (body.action === 'check') return Response.json(await checkWorkflow(context, body.workflow));
      if (body.action === 'use') { await activateRuntimeWorkflow(context, body.workflow, body.name); await setActiveWorkflow(env, 'colab', body.name); return Response.json({ ok: true }); }
      if (body.action === 'install') return Response.json(await installWorkflow(context, body.workflow, body.credentials));
      if (body.action === 'off') return Response.json(await offRuntimeWorkflow(context));
      if (body.action === 'active') return Response.json(await getActiveWorkflow(env, 'colab'));
    }
    if (url.pathname.startsWith('/koma-colab/files/')) return readImage(context, 'colab', url.pathname.split('/').at(-1));
    const path = url.pathname.replace('/koma-colab', '');
    return await handleStorageApi(context, path) ?? await handleGeneration(context, path) ?? new Response('Not found', { status: 404 });
  },
};
