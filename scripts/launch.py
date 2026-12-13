"""First-run desktop launcher; all private state stays in server-data/."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import urllib.request
import venv
import webbrowser

ROOT = Path(__file__).resolve().parents[1]


def launcher_plan(root=ROOT):
    root = Path(root).resolve()
    environment = root/'server-data'/'launcher-venv'
    python = environment/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    return {'root':root, 'data':root/'server-data', 'venv':environment, 'python':python,
            'install':[str(python),'-m','pip','install','-r',str(root/'requirements.txt'), 'kaggle>=1.6,<2',
                       *(['google-colab-cli==0.8.0'] if sys.version_info >= (3,12) and not os.environ.get('PREFIX','').startswith('/data/data/com.termux/') else [])]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--port',type=int,default=8765)
    args=parser.parse_args(argv)
    if not 1<=args.port<=65535:
        parser.error('port must be between 1 and 65535')
    plan=launcher_plan()
    if args.dry_run:
        print(json.dumps({key:str(value) if isinstance(value,Path) else value for key,value in plan.items()}))
        return 0
    if sys.version_info<(3,10):
        raise SystemExit('Python 3.10+ required; use Python 3.12+ for Colab.')
    if not plan['python'].is_file():
        venv.EnvBuilder(with_pip=True).create(plan['venv'])
    marker=plan['venv']/'requirements.sha256'
    import hashlib
    revision=hashlib.sha256((ROOT/'requirements.txt').read_bytes()+json.dumps(plan['install']).encode()).hexdigest()
    if not marker.exists() or marker.read_text()!=revision:
        subprocess.run(plan['install'],check=True,cwd=ROOT)
        marker.write_text(revision)
    plan['data'].mkdir(exist_ok=True)
    private=plan['data']/'launcher-access.json'
    if not private.exists():
        password=getpass.getpass('Set Koma Studio login password (at least 8 characters): ')
        if len(password)<8 or password!=getpass.getpass('Repeat password: '):
            raise SystemExit('Passwords must match and contain at least 8 characters.')
        values={'KOMA_PANEL_PASSWORD':password,'KOMA_SECRET':secrets.token_urlsafe(32),
                'KOMA_GATEWAY_KEY':secrets.token_urlsafe(32),'KOMA_API_KEY':secrets.token_urlsafe(32)}
        with private.open('x',encoding='utf-8') as output:
            json.dump(values,output)
        private.chmod(0o600)
    values=json.loads(private.read_text(encoding='utf-8'))
    env=dict(os.environ,**values,PYTHONUTF8='1',PYTHONUNBUFFERED='1',KOMA_DATA_DIR=str(plan['data']),
             KOMA_IMAGE_CACHE=str(plan['data']/'images'),KOMA_GALLERY_DB=str(plan['data']/'gallery.sqlite3'),
             KOMA_QUEUE_DB=str(plan['data']/'queue.sqlite3'),ARTIST_LIBRARY_DB=str(plan['data']/'artists.sqlite3'),
             KOMA_WORKFLOW_LIBRARY=str(plan['data']/'library.json'),KOMA_POWER_STATE_FILE=str(plan['data']/'power.json'),
             KOMA_BATCH_DIR=str(plan['data']/'batch'),KAGGLE_CONFIG_DIR=str(plan['data']/'credentials'))
    env['PATH']=str(plan['python'].parent)+os.pathsep+env.get('PATH','')
    config=plan['data']/'server.json'
    command=([str(plan['python']),str(ROOT/'scripts/run_server.py'),'--config',str(config)] if config.is_file() else
             [str(plan['python']),'-m','uvicorn','panel.panel:app','--host','127.0.0.1','--port',str(args.port)])
    if config.is_file():
        args.port=json.loads(config.read_text(encoding='utf-8'))['port']
    if not args.no_browser:
        def open_when_ready():
            import time
            url=f'http://127.0.0.1:{args.port}'
            for _ in range(60):
                try:
                    urllib.request.urlopen(url+'/healthz',timeout=1).close()
                    webbrowser.open(url)
                    return
                except OSError:
                    time.sleep(.5)
        threading.Thread(target=open_when_ready,daemon=True).start()
    print(f'Koma Studio: http://127.0.0.1:{args.port} (Ctrl+C to stop)')
    return subprocess.call(command,cwd=ROOT,env=env)


if __name__=='__main__':
    raise SystemExit(main())
