"""Run with the Colab CLI's Python interpreter to adopt a single browser VM."""
import json
import requests
from colab_cli.auth import get_credentials, AuthProvider
from colab_cli.client import Client, Prod
from colab_cli.state import SessionState, StateStore

client = Client(Prod(), get_credentials('', AuthProvider.OAUTH2))
assignments = client.list_assignments()
if len(assignments) != 1:
    raise SystemExit('Connect the intended Colab notebook and leave exactly one runtime active')
assignment = assignments[0]
info = assignment.runtime_proxy_info
response = requests.get(info.url.rstrip('/') + '/api/kernels',
                        params={'colab-runtime-proxy-token': info.token}, timeout=45)
response.raise_for_status()
kernels = response.json()
if len(kernels) != 1:
    raise SystemExit('Expected a single existing notebook kernel')
session = SessionState(name='koma-colab', endpoint=assignment.endpoint, token=info.token,
                       url=info.url, token_expires_at=info.expires_at(),
                       variant=assignment.variant.name, accelerator=assignment.accelerator.value,
                       machine_shape=assignment.machine_shape.name, kernel_id=kernels[0]['id'])
StateStore().add(session)
print(json.dumps({'name': session.name, 'endpoint': session.endpoint,
                  'accelerator': session.accelerator, 'adopted_existing_runtime': True}))
