"""One foreground command and one HTTP port for independent Kaggle/Colab panels."""
import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'server-data/server.json'
HOP_HEADERS = {b'connection', b'keep-alive', b'proxy-authenticate', b'proxy-authorization',
               b'te', b'trailer', b'transfer-encoding', b'upgrade'}


def load_config(path):
    try:
        config = json.loads(Path(path).read_text(encoding='utf-8'))
        if config['version'] != 1 or not config['enabled'] or set(config['enabled']) - {'kaggle', 'colab'}:
            raise ValueError()
        if not Path(config['root'], 'panel/panel.py').is_file():
            raise ValueError()
        if type(config['port']) is not int or not 1 <= config['port'] <= 65535:
            raise ValueError()
        for name in config['enabled']:
            values = {**config['shared'], **config['providers'][name]['env']}
            if any(not isinstance(v, str) or '\0' in v for v in values.values()):
                raise ValueError()
            if not all(values.get(k) for k in ('KOMA_PANEL_PASSWORD', 'KOMA_SECRET', 'KOMA_GATEWAY_KEY')):
                raise ValueError()
        return config
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError('服务器配置不完整；请先运行 python scripts/setup_server.py。') from None


def provider_environment(config, provider):
    # Do not inherit another provider's credentials, or proxy an inherited URL.
    env = {k: v for k, v in os.environ.items() if not k.startswith('KOMA_') and k not in {
        'ARTIST_LIBRARY_DB', 'GOOGLE_APPLICATION_CREDENTIALS', 'KAGGLE_CONFIG_DIR',
        'KAGGLE_USERNAME', 'KAGGLE_KEY', 'KAGGLE_API_TOKEN'}}
    env.update(config['shared'])
    env.update(config['providers'][provider]['env'])
    bindir = str(Path(config['python']).parent)
    env.update(PYTHONUTF8='1', PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8',
               PATH=bindir + os.pathsep + env.get('PATH', ''))
    return env


class Redactor:
    def __init__(self, config):
        self.secrets = set()
        names = re.compile(r'PASSWORD|SECRET|(?:API|GATEWAY)_KEY|TOKEN|TICKET')
        for provider in config['enabled']:
            env = provider_environment(config, provider)
            self.secrets.update(v for k, v in env.items() if names.search(k) and v)
            for name in ('GOOGLE_APPLICATION_CREDENTIALS', 'KOMA_COLAB_ACCESS_FILE'):
                self._file(env.get(name))
            self._file(str(Path(env['KAGGLE_CONFIG_DIR']) / 'kaggle.json'))

    def _file(self, path):
        if not path:
            return
        try:
            values = json.loads(Path(path).read_text(encoding='utf-8'))
            self.secrets.update(v for k, v in values.items() if k in {'key', 'password', 'api_key',
                                'session_secret', 'client_secret', 'refresh_token', 'access_token'}
                                and isinstance(v, str) and v)
        except (OSError, ValueError, AttributeError):
            pass

    def clean(self, text):
        for value in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(value, '<redacted>')
        return re.sub(r'(?i)(Bearer\s+)[^\s"\']+', r'\1<redacted>', text)


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Panels:
    def __init__(self, config):
        self.config, self.processes, self.ports = config, {}, {}
        self.redactor = Redactor(config)

    def spawn(self, provider, port):
        command = [self.config['python'], '-m', 'uvicorn', 'panel.panel:app', '--host', '127.0.0.1',
                   '--port', str(port), '--log-level', 'warning', '--no-access-log', '--no-proxy-headers']
        process = subprocess.Popen(command, cwd=self.config['root'], env=provider_environment(self.config, provider),
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.processes[provider] = process
        def logs():
            for line in iter(process.stdout.readline, b''):
                print('[' + provider + '] ' + self.redactor.clean(line.decode('utf-8', errors='replace').rstrip()), flush=True)
        threading.Thread(target=logs, daemon=True).start()
        return process

    async def monitor(self):
        while True:
            await asyncio.sleep(3)
            for provider in self.config['enabled']:
                if self.processes[provider].poll() is not None:
                    print('[' + provider + '] 控制台进程已退出，正在恢复原配置…', flush=True)
                    try:
                        self.spawn(provider, self.ports[provider])
                    except OSError:
                        print('[' + provider + '] 控制台暂无法重启，稍后重试。', flush=True)

    async def start(self):
        import httpx
        try:
            for provider in self.config['enabled']:
                port = free_port()
                while port in self.ports.values():
                    port = free_port()
                self.ports[provider] = port
                self.spawn(provider, port)
            async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
                for attempt in range(100):
                    if any(p.poll() is not None for p in self.processes.values()):
                        raise RuntimeError('控制台子进程启动失败；请检查虚拟环境与私有配置。')
                    states = await asyncio.gather(*(self._ready(client, p) for p in self.ports.values()))
                    if all(states):
                        return
                    await asyncio.sleep(.2)
                raise RuntimeError('控制台启动超时。')
        except BaseException:
            await self.stop()
            raise

    async def _ready(self, client, port):
        try:
            return (await client.get(f'http://127.0.0.1:{port}/healthz')).status_code == 200
        except Exception:
            return False

    async def stop(self):
        # Stop HTTP panels only. GPU release still requires an explicit power intent.
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        for process in self.processes.values():
            try:
                await asyncio.to_thread(process.wait, timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)


def create_app(config, panels=None):
    import httpx
    from fastapi import FastAPI, Request
    from starlette.responses import JSONResponse, RedirectResponse, StreamingResponse
    from starlette.background import BackgroundTask
    panels = panels or Panels(config)

    @asynccontextmanager
    async def lifespan(app):
        await panels.start()
        app.state.client = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(3700, connect=20),
                                           follow_redirects=False)
        monitor = asyncio.create_task(panels.monitor()) if hasattr(panels, 'monitor') else None
        try:
            yield
        finally:
            if monitor:
                monitor.cancel()
                with suppress(asyncio.CancelledError):
                    await monitor
            await app.state.client.aclose()
            await panels.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route('/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
    async def route(request: Request, path: str):
        if not path:
            return RedirectResponse('/koma/' if config['enabled'][0] == 'kaggle' else '/koma-colab/')
        first, separator, rest = path.partition('/')
        provider = {'koma': 'kaggle', 'koma-colab': 'colab'}.get(first)
        if not provider or provider not in config['enabled']:
            return JSONResponse({'error': '入口未启用'}, 404)
        if not separator:
            return RedirectResponse('/' + first + '/', 307)
        # Preserve the raw escaped path and query for workflow/file names.
        raw_path = request.scope.get('raw_path', request.url.path.encode('utf-8'))
        raw_path = raw_path[len(('/' + first).encode()):]
        target = httpx.URL(f'http://127.0.0.1:{panels.ports[provider]}').copy_with(
            raw_path=raw_path + (b'?' + request.scope['query_string'] if request.scope['query_string'] else b''))
        connection = request.headers.get('connection', '')
        drop = HOP_HEADERS | {x.strip().lower().encode() for x in connection.split(',')} | {
            b'host', b'x-forwarded-host', b'x-forwarded-proto', b'x-forwarded-for', b'forwarded'}
        headers = [(k, v) for k, v in request.headers.raw if k.lower() not in drop]
        # Original Host and Origin stay paired for the panels' same-origin checks.
        headers.append((b'host', request.headers.get('host', '').encode('latin-1')))
        async def body():
            async for block in request.stream():
                yield block
        try:
            upstream = await app.state.client.send(app.state.client.build_request(request.method, target,
                                                   headers=headers, content=body()), stream=True)
        except httpx.HTTPError:
            return JSONResponse({'error': '控制台暂不可达，请检查服务状态'}, 503)
        async def streamed():
            try:
                async for block in upstream.aiter_raw():
                    yield block
            finally:
                await upstream.aclose()
        response = StreamingResponse(streamed(), status_code=upstream.status_code,
                                     background=BackgroundTask(upstream.aclose))
        drop_response = HOP_HEADERS | {x.strip().lower().encode() for x in upstream.headers.get('connection', '').split(',')}
        response.raw_headers = [(k, v) for k, v in upstream.headers.raw if k.lower() not in drop_response]
        return response

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--in-venv', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        python = Path(config['python'])
        if not python.is_file():
            raise ValueError('缺少安装环境，请运行 python scripts/setup_server.py 安装依赖。')
        # A venv's python can symlink to the system binary. Python uses its
        # invocation path to locate pyvenv.cfg, so keep that link intact.
        if not args.in_venv and python.absolute() != Path(sys.executable).absolute():
            command = [str(python), str(Path(__file__).resolve()), '--config', str(args.config.resolve()), '--in-venv']
            if os.name != 'nt':
                os.execv(str(python), command)
            process = subprocess.Popen(command)
            try:
                return process.wait()
            except KeyboardInterrupt:
                try:
                    return process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    return process.wait()
        import uvicorn
        server_config = uvicorn.Config(create_app(config), host=config['host'], port=config['port'], access_log=False,
                                       log_level='warning', proxy_headers=False)
        # Bind before starting panel processes or their background managers.
        sock = server_config.bind_socket()
        try:
            uvicorn.Server(server_config).run(sockets=[sock])
        finally:
            sock.close()
        return 0
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else '服务器启动失败；请检查权限和运行环境。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
