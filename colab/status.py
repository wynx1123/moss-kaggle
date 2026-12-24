"""Execute via Colab CLI to inspect setup and services without printing credentials."""
import json
import pathlib
import urllib.request

work = pathlib.Path('/content/koma-runtime')
state = work / 'setup-state.json'
print('SETUP', state.read_text() if state.exists() else '{}')
for name, port, path in [('comfy', 8188, '/system_stats'), ('gateway', 8000, '/health'),
                         ('panel', 8081, '/healthz')]:
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=3) as response:
            data = json.loads(response.read())
        print(name.upper(), json.dumps(data, ensure_ascii=False)[:1400])
    except Exception:
        print(name.upper(), 'not ready')
