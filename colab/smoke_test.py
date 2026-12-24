"""Verify real OpenAI and NovelAI generation through the deployed web panel."""
import base64
import hashlib
import io
import json
from pathlib import Path
import time
import zipfile

from PIL import Image
import requests

WORK = Path('/content/koma-runtime')
access = json.loads((WORK / 'access.json').read_text())
session = requests.Session()
result = session.post('http://127.0.0.1:8081/login', data={'password': access['password']}, timeout=20)
result.raise_for_status()
for _ in range(20):
    status = session.get('http://127.0.0.1:8081/api/status', timeout=20).json()
    if status.get('phase') == 'ready':
        break
    time.sleep(2)
assert status['phase'] == 'ready', status
assert status['runtime_provider'] == 'colab'
assert session.post('http://127.0.0.1:8081/api/power', json={'action': 'off'}, timeout=20).status_code == 409
assert requests.post('http://127.0.0.1:8000/v1/images/generations', json={'prompt': 'test'}, timeout=20).status_code == 401

prompt = 'an anime key visual, an adult woman with long silver hair, amber eyes, white hoodie, rooftop at dusk, city skyline, dramatic rim light, cel shaded'
base = {'prompt': prompt, 'size': '512x512', 'steps': 8, 'seed': 12345,
        'upscale': False, 'response_format': 'b64_json'}
started = time.monotonic()
print('Generating OpenAI image', flush=True)
response = session.post('http://127.0.0.1:8081/v1/images/generations', json=base, timeout=1800)
if response.status_code != 200:
    raise RuntimeError(f'OpenAI generation failed: HTTP {response.status_code} {response.text[:700]}')
image_bytes = base64.b64decode(response.json()['data'][0]['b64_json'])
with Image.open(io.BytesIO(image_bytes)) as image:
    assert image.size == (512, 512)
    image.verify()
output = WORK / 'openai-smoke.png'
output.write_bytes(image_bytes)
records = [{'protocol': 'OpenAI', 'seconds': round(time.monotonic() - started, 2),
            'bytes': len(image_bytes), 'sha256': hashlib.sha256(image_bytes).hexdigest(),
            'dimensions': [512, 512], 'file': str(output)}]
(WORK / 'smoke-receipt.json').write_text(json.dumps(records, indent=2))
print(json.dumps(records[-1]), flush=True)

print('Generating NovelAI image', flush=True)
started = time.monotonic()
response = session.post('http://127.0.0.1:8081/ai/generate-image', json={
    'input': prompt, 'model': 'nai-diffusion-4-5-full', 'action': 'generate',
    'parameters': {'width': 512, 'height': 512, 'steps': 8, 'scale': 1.0,
                   'seed': 12346, 'n_samples': 1, 'upscale': False}}, timeout=1800)
if response.status_code != 200:
    raise RuntimeError(f'NovelAI generation failed: HTTP {response.status_code} {response.text[:700]}')
with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
    files = [name for name in archive.namelist() if name.endswith('.png')]
    assert len(files) == 1
    image_bytes = archive.read(files[0])
with Image.open(io.BytesIO(image_bytes)) as image:
    assert image.size == (512, 512)
    image.verify()
output = WORK / 'novelai-smoke.png'
output.write_bytes(image_bytes)
records.append({'protocol': 'NovelAI', 'seconds': round(time.monotonic() - started, 2),
                'bytes': len(image_bytes), 'sha256': hashlib.sha256(image_bytes).hexdigest(),
                'dimensions': [512, 512], 'file': str(output)})
(WORK / 'smoke-receipt.json').write_text(json.dumps(records, indent=2))
print(json.dumps(records[-1]), flush=True)
print('Both real generation protocols passed', flush=True)

print('Verifying browser progress and authenticated image download', flush=True)
started = time.monotonic()
response = session.post('http://127.0.0.1:8081/api/generate-stream',
                        json={**base, 'seed': 12347}, stream=True, timeout=1800)
response.raise_for_status()
final = None
for line in response.iter_lines():
    if line.startswith(b'data: '):
        packet = json.loads(line[6:])
        if packet.get('message'):
            raise RuntimeError(packet['message'])
        if packet.get('data'):
            final = packet
            break
response.close()
assert final is not None, 'Progress stream ended without an image'
image_url = final['data'][0]['url']
assert image_url.startswith('http://127.0.0.1:8081/files/'), image_url
assert requests.get(image_url, allow_redirects=False, timeout=20).status_code == 302
response = session.get(image_url, timeout=30)
response.raise_for_status()
image_bytes = response.content
with Image.open(io.BytesIO(image_bytes)) as image:
    assert image.size == (512, 512)
    image.verify()
output = WORK / 'browser-smoke.png'
output.write_bytes(image_bytes)
records.append({'protocol': 'Browser SSE', 'seconds': round(time.monotonic() - started, 2),
                'bytes': len(image_bytes), 'sha256': hashlib.sha256(image_bytes).hexdigest(),
                'dimensions': [512, 512], 'file': str(output)})
(WORK / 'smoke-receipt.json').write_text(json.dumps(records, indent=2))
print(json.dumps(records[-1]), flush=True)
print('Browser progress and image download passed', flush=True)
