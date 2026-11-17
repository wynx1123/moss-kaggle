import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));

// Preserve the deployed code/assets/vars while preventing Wrangler from using
// a production route's hostname for local requests and generated image URLs.
export async function localConfig({ vars, build = true } = {}) {
  const production = JSON.parse(await readFile(path.join(root, 'wrangler.jsonc'), 'utf8'));
  const config = {
    ...production,
    main: path.resolve(root, production.main),
    ...(production.assets ? { assets: { ...production.assets, directory: path.resolve(root, production.assets.directory) } } : {}),
    routes: [], workers_dev: false, preview_urls: false,
    dev: { ip: '127.0.0.1', port: 8787, local_protocol: 'http' },
    vars: vars ?? { MOSS_BACKEND_URL: 'http://127.0.0.1:25678', MOSS_PUBLIC_BASE_PATH: '/moss', MOSS_SHARED_SESSION: 'false' },
  };
  delete config.env;
  if (build && production.build) config.build = { ...production.build, cwd: root };
  else delete config.build;
  return config;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  // Keep the generated configuration beside the user's .dev.vars so
  // Wrangler's normal private dotenv loading still finds that file.
  const destination = path.join(root, 'wrangler.local.jsonc');
  await mkdir(path.dirname(destination), { recursive: true });
  await writeFile(destination, JSON.stringify(await localConfig(), null, 2) + '\n');
  console.log('Prepared local Wrangler configuration at 127.0.0.1:8787');
}
