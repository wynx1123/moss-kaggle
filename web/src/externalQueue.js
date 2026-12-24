export function createImageQueue(execute, onChange) {
  let jobs = [];
  let sequence = 0;
  let limit = 2;
  const running = new Map();
  const publish = () => onChange(jobs.map(job => ({ ...job })));
  async function run(job, controller) {
    try {
      const result = await execute(job, controller.signal, () => {
        controller.signal.throwIfAborted();
        job.status = 'saving';
        publish();
      });
      controller.signal.throwIfAborted();
      Object.assign(job, { status: 'done', result });
    } catch (error) {
      job.status = controller.signal.aborted ? 'cancelled' : 'failed';
      job.error = error.message;
    } finally {
      running.delete(job.id);
      pump();
    }
  }
  function pump() {
    for (const job of jobs) {
      if (running.size >= limit) break;
      if (job.status !== 'queued') continue;
      const controller = new AbortController();
      running.set(job.id, controller);
      job.status = 'running';
      void run(job, controller);
    }
    publish();
  }
  return {
    setLimit(value) {
      limit = Math.max(1, Math.min(4, Math.trunc(value) || 1));
      pump();
    },
    add(config, options, count) {
      for (let index = 0; index < count; index++) {
        const seed = options.seed === '' ? crypto.getRandomValues(new Uint32Array(1))[0] : (Number(options.seed) + index) >>> 0;
        jobs.push({ id: ++sequence, status: 'queued', config: { ...config }, options: { ...options, seed } });
      }
      pump();
    },
    cancel(id) {
      const job = jobs.find(entry => entry.id === id);
      if (job?.status === 'running') running.get(id)?.abort();
      if (job?.status === 'queued') job.status = 'cancelled';
      publish();
    },
    clear() {
      jobs = jobs.filter(job => running.has(job.id) || job.status === 'queued');
      publish();
    },
  };
}
