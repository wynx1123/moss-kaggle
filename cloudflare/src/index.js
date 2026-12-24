// Keep test helpers out of the deployed module's named Worker entrypoints.
import worker from './standalone/router.js';
export { KomaRuntime } from './standalone/runtime.js';

export default {
  async fetch(request, env, ctx) {
    try {
      return await worker.fetch(request, env, ctx);
    } catch (error) {
      // Diagnose entry-handler failures without logging requests, bindings,
      // exception messages, credentials, or upstream response bodies.
      const name = error instanceof Error ? error.name : 'Error';
      const frames = error instanceof Error ? String(error.stack ?? '').split('\n').slice(1).join('\n') : '';
      console.error('KOMA_ENTRY_FAILURE', name, frames);
      return new Response(JSON.stringify({ error: 'KOMA_ENTRY_FAILURE' }), {
        status: 502, headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
      });
    }
  },
};
