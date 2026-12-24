from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
from workflow_support import safe_name, workflow_hash

if __package__:
    from .queue_store import QueueError, _validate_studio_fields
    from .studio import StudioError, _text, _validate_sha256_hex, validate_requirements
    from .workflow_library import LibraryError
else:
    from queue_store import QueueError, _validate_studio_fields
    from studio import StudioError, _text, _validate_sha256_hex, validate_requirements
    from workflow_library import LibraryError


API = 'https://civitai.com/api/v1'
FAVORITES = 'civitai-loras'
SORTS = ('Highest Rated', 'Most Downloaded', 'Most Liked', 'Newest')
DOWNLOAD_DOMAINS = ('civitai.com', 'r2.cloudflarestorage.com', 'redmallow.com')
MOSS_VARIANTS = {3412961: 'Base', 3429070: 'SFT', 3508328: 'Base', 3414043: 'Base', 3429014: 'SFT', 3414383: 'Base'}


def _positive_id(value):
    return type(value) is int and 0 < value < 2**53


def _identifier(value):
    if isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,15}', value):
        value = int(value)
    if not _positive_id(value):
        raise StudioError(400, 'Civitai ID 无效')
    return value


def _object(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _token(service):
    library = service.panel.WORKFLOW_LIBRARY
    with library.lock:
        return library._credentials().get('civitai', '')


@contextmanager
def _request(url, *, params=None, token=''):
    headers = {'User-Agent': 'Koma-Studio/1.0'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=8), follow_redirects=False) as client:
            with client.stream('GET', url, params=params, headers=headers) as response:
                if response.status_code in (401, 403):
                    raise StudioError(403, '请检查 Civitai 令牌和该版本的下载权限')
                if response.status_code == 404:
                    raise StudioError(404, 'Civitai 模型、版本或文件不存在')
                if response.status_code == 429:
                    raise StudioError(429, 'Civitai 请求过于频繁，请稍后重试')
                if response.is_error:
                    raise StudioError(502, 'Civitai 暂时无法处理请求')
                yield response
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        raise StudioError(502, '无法连接 Civitai，请稍后重试') from None


def _metadata(path, params=None):
    with _request(API + path, params=params) as response:
        if not response.is_success:
            raise StudioError(502, 'Civitai 元数据请求异常')
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 8 * 1024**2:
                raise StudioError(502, 'Civitai 元数据过大，请缩小搜索范围')
    try:
        data = json.loads(content)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise StudioError(502, 'Civitai 元数据格式无效')
    return data


def _https_host(url, *, download_redirect=False):
    if not isinstance(url, str) or len(url) > 8192 or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        return ''
    try:
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc != parts.hostname or parts.fragment:
            return ''
        # Official B2 redirects use one short-lived Authorization query signature.
        b2_signature = (download_redirect and parts.hostname == 'b2.civitai.com'
                        and parts.path.startswith('/file/') and parts.path.lower().endswith('.safetensors'))
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if b2_signature and key == 'Authorization' and re.fullmatch(r'[A-Za-z0-9._~-]{64,512}', value):
                b2_signature = False
                continue
            if re.fullmatch('token|key|api[_-]?key|authorization|access_token', key, re.I):
                return ''
        return parts.hostname
    except ValueError:
        pass
    return ''


def _preview(version):
    for image in _list(version.get('images')):
        if not isinstance(image, dict) or image.get('type') != 'image':
            continue
        if (type(image.get('nsfwLevel')) is not int or image['nsfwLevel'] not in (0, 1)
                or image.get('nsfw') not in (None, False, 'None')):
            continue
        url = image.get('url')
        if _https_host(url) == 'image.civitai.com':
            return url.split('?', 1)[0]
    return ''


def _published(version):
    if version.get('status') is not None:
        return version['status'] == 'Published'
    try:
        date = datetime.fromisoformat(str(version.get('publishedAt')).replace('Z', '+00:00'))
        return date.astimezone(timezone.utc) <= datetime.now(timezone.utc)
    except (ValueError, OverflowError):
        return False


def _safe_filename(value):
    if not isinstance(value, str) or len(value) > 260 or value != value.strip():
        return ''
    name = value.replace('\\', '/')
    if (not name.lower().endswith('.safetensors') or re.search(r'[:\x00-\x1f]', name)
            or any(not part or part.startswith('.') for part in name.split('/'))):
        return ''
    return name


def _file_info(entry):
    if not isinstance(entry, dict) or entry.get('type') != 'Model' or not _positive_id(entry.get('id')):
        return None
    filename = _safe_filename(entry.get('name'))
    digest = _object(entry.get('hashes')).get('SHA256')
    size = entry.get('sizeKB')
    if (not filename or _object(entry.get('metadata')).get('format') != 'SafeTensor'
            or not isinstance(digest, str) or not re.fullmatch('[a-fA-F0-9]{64}', digest)
            or type(size) not in (int, float) or not 1 <= size * 1024 <= 500 * 1024**3
            or entry.get('pickleScanResult') != 'Success' or entry.get('virusScanResult') != 'Success'):
        return None
    return {'fileId': entry['id'], 'name': filename, 'sha256': digest.lower(),
            'size': math.floor(size * 1024 + 0.5), 'primary': entry.get('primary') is True}


def _strings(values):
    return [value.strip()[:240] for value in _list(values)[:100] if isinstance(value, str) and value.strip()]


def _card(model, version):
    if (not isinstance(model, dict) or not isinstance(version, dict) or model.get('type') != 'LORA'
            or model.get('nsfw') is not False or version.get('nsfw') or not _published(version)
            or model.get('status') not in (None, 'Published') or not _positive_id(version.get('id'))
            or model.get('mode') in ('Archived', 'TakenDown') or model.get('availability') not in (None, 'Public')
            or version.get('availability') not in (None, 'Public') or version.get('usageControl') not in (None, 'Download')):
        return None
    model_id = model.get('id', version.get('modelId'))
    if not _positive_id(model_id) or version.get('modelId', model_id) != model_id:
        return None
    files = [file for entry in _list(version.get('files')) if (file := _file_info(entry))]
    if not files:
        return None
    downloads = _object(version.get('stats')).get('downloadCount', _object(model.get('stats')).get('downloadCount'))
    return {'modelId': model_id, 'versionId': version['id'],
            'name': str(model.get('name') or '')[:256], 'version': str(version.get('name') or '')[:256],
            'baseModel': str(version.get('baseModel') or '')[:128],
            'creator': str(_object(model.get('creator')).get('username') or '')[:128],
            'tags': _strings(model.get('tags')), 'trainedWords': _strings(version.get('trainedWords')),
            'preview': _preview(version), 'downloads': downloads if _positive_id(downloads) else 0, 'files': files}


def _version(version_id):
    version = _metadata(f'/model-versions/{version_id}')
    card = _card(version.get('model'), version)
    if not card or card['versionId'] != version_id:
        raise StudioError(409, '该版本未公开发布，或没有通过安全检查的 LoRA 文件')
    return card, version


def _search(query):
    if query.get('versionId'):
        card, _ = _version(_identifier(query['versionId']))
        if query.get('modelId') and card['modelId'] != _identifier(query['modelId']):
            raise StudioError(409, '版本不属于指定的 Civitai 模型')
        return {'items': [card], 'nextCursor': ''}
    params = {'types': 'LORA', 'nsfw': 'false', 'limit': 12}
    for key in ('query', 'baseModels', 'username', 'tag', 'cursor', 'sort'):
        if query.get(key):
            params[key] = _text(query[key], key, 1024 if key == 'cursor' else 200, False)
            if re.search(r'[\x00-\x1f]', params[key]):
                raise StudioError(400, 'Civitai 搜索参数无效')
    if params.get('sort') and params['sort'] not in SORTS:
        raise StudioError(400, '不支持的 Civitai 排序方式')
    requested = []
    if query.get('ids'):
        ids = query['ids'].split(',')
        if len(ids) > 12:
            raise StudioError(400, '一次最多查询 12 个模型')
        requested = [_identifier(ident) for ident in ids]
        params['ids'] = ','.join(map(str, requested))
    if query.get('modelId'):
        model_id = _identifier(query['modelId'])
        model = _metadata(f'/models/{model_id}')
        if model.get('id') != model_id:
            raise StudioError(502, 'Civitai 模型信息不匹配')
        page = {'items': [model]}
    else:
        page = _metadata('/models', params)
    if not isinstance(page.get('items'), list):
        raise StudioError(502, 'Civitai 模型列表无效')
    items = []
    for model in page['items']:
        if (not isinstance(model, dict) or not _positive_id(model.get('id'))
                or requested and model['id'] not in requested):
            continue
        for version in _list(model.get('modelVersions')):
            card = _card(model, version)
            if card and (not params.get('baseModels') or card['baseModel'] == params['baseModels']):
                items.append(card)
    cursor = _object(page.get('metadata')).get('nextCursor')
    return {'items': items, 'nextCursor': str(cursor)[:1024] if type(cursor) in (str, int) else ''}


def _favorite(service, version_id, body):
    if set(body) != {'saved'} or type(body['saved']) is not bool:
        raise StudioError(400, '收藏状态应为布尔值')
    if body['saved']:
        card, _ = _version(version_id)
        return {'item': service.store.put(FAVORITES, str(version_id), card)}
    with service.store.connect() as database:
        database.execute('DELETE FROM studio_records WHERE kind=? AND id=?', (FAVORITES, str(version_id)))
    return {'ok': True}


def _check_files(files):
    if not isinstance(files, list) or len(files) > 16:
        raise StudioError(400, '一次最多检查 16 个 LoRA 文件')
    result = []
    for file in files:
        if not isinstance(file, dict) or set(file) != {'filename', 'size', 'sha256'}:
            raise StudioError(400, 'LoRA 文件信息无效')
        filename = _safe_filename(file['filename'])
        size = file['size']
        digest = _validate_sha256_hex(file['sha256'], 'sha256')
        if not digest or not filename or type(size) is not int or not 1 <= size <= 500 * 1024**3:
            raise StudioError(400, 'LoRA 文件名、大小或 SHA256 无效')
        result.append({'filename': filename, 'size': size, 'sha256': digest})
    return result


def _target_node(service, value):
    node_id = _text(value, 'node_id', 100, False)
    if node_id != 'primary':
        node = service.store.get('nodes', node_id)
        if not node:
            raise StudioError(404, '计算节点不存在')
        if not node.get('enabled') or 'image' not in node.get('capabilities', []):
            raise StudioError(409, '节点已停用或不支持生图')
    return node_id


def _workflow_inputs(service, body):
    payload = {}
    overrides = body.get('workflow_values', {})
    if not isinstance(overrides, dict):
        raise StudioError(400, '工作流参数格式无效')
    if body.get('wf') not in (None, ''):
        name = _text(body['wf'], 'wf', 60, False)
        if safe_name(name) != body['wf']:
            raise StudioError(400, '工作流名称无效')
        workflow = service.panel.WORKFLOW_LIBRARY.export(name)
        form = service.store.get('workflow-form', name, {})
        saved = form.get('values', {})
        values = {**saved, **overrides}
        locked = {}
        for key in form.get('locked', []):
            ident, _, field = key.rpartition('.')
            original = workflow['workflow'].get(ident, {}).get('inputs', {}).get(field)
            if type(original) not in (str, int, float, bool):
                raise StudioError(409, '已锁定的工作流参数已变更，请重新保存')
            locked[key] = saved.get(key, original)
            if key in overrides and overrides[key] != locked[key]:
                raise StudioError(409, '该工作流参数已锁定，请先解锁并保存')
        if locked:
            workflow['locked_values'] = locked
        payload['workflow'] = workflow
        if values:
            payload['workflow_values'] = values
            _validate_studio_fields(payload)
    elif overrides:
        raise StudioError(400, '请指定已保存的工作流')
    return payload


def prepare_lora_snapshot(service, snapshot):
    context = snapshot['lora_context']
    if not isinstance(context, dict):
        raise StudioError(400, 'LoRA 核验信息格式无效')
    if '_locked_values' in snapshot or 'workflow_bundle' in snapshot:
        raise StudioError(400, '工作流内容和锁定参数由服务端冻结，请勿自行提交')
    route = validate_requirements(snapshot.get('route_requirements', {}))
    if not route.get('node_id') or route['mode'] != 'image' or route['needs_llm'] or route['needs_video']:
        raise StudioError(400, '使用已核验的 LoRA 时必须指定目标生图节点')
    node_id = _target_node(service, route['node_id'])
    inputs = _workflow_inputs(service, snapshot)
    bundle = inputs.get('workflow')
    if context.get('workflow_hash', '') != (workflow_hash(bundle) if bundle else ''):
        raise StudioError(409, 'LoRA 所用工作流已变更，请重新检查')
    if bundle and bundle.get('locked_values'):
        snapshot['_locked_values'] = bundle['locked_values']
    if inputs.get('workflow_values'):
        values = inputs['workflow_values']
        service.workflow_form(snapshot['wf'], {'values': values}, persist=False, target_node=node_id)
        snapshot['workflow_values'] = values


def _check(service, node_id, body, files):
    payload = {'files': _check_files(files), **_workflow_inputs(service, body)}
    if 'steps' in body:
        if type(body['steps']) is not int or not 1 <= body['steps'] <= 50:
            raise StudioError(400, '步数须为 1 到 50 的整数')
        payload['steps'] = body['steps']
    report = service.call('POST', '/loras/check', payload, node_id=node_id)
    if (report.get('ok') is not True or not isinstance(report.get('items'), list)
            or not isinstance(report.get('instance'), str) or not report['instance'].strip()
            or not isinstance(report.get('base_name'), str) or type(report.get('can_append')) is not bool
            or type(report.get('free_bytes')) is not int or not 0 <= report['free_bytes'] < 2**53
            or not isinstance(report.get('workflow_hash', ''), str)):
        raise StudioError(502, '无法核实节点的 LoRA 状态，请更新 GPU 网关')
    items = []
    for file in payload['files']:
        digest = file['sha256']
        entry = next((item for item in report['items'] if _object(item).get('sha256') == digest), {})
        name = _safe_filename(entry.get('lora_name'))
        if type(entry.get('available')) is not bool or entry['available'] and not name:
            raise StudioError(502, '节点文件核验结果无效')
        items.append({'sha256': digest, 'available': entry['available'], 'lora_name': name if entry['available'] else ''})
    return {'ok': True, 'instance': report['instance'], 'base_name': report['base_name'],
            'active_loras': [name for name in _list(report.get('active_loras')) if isinstance(name, str)],
            'can_append': report['can_append'], 'can_clip': report.get('can_clip') is True,
            'workflow_hash': report.get('workflow_hash', ''), 'reason': str(report.get('reason') or '')[:240],
            'workflow_ready': report.get('workflow_ready') is True,
            'workflow_reason': report['workflow_reason'][:240] if isinstance(report.get('workflow_reason'), str) else '',
            'free_bytes': report['free_bytes'], 'items': items}


def _download_url(url, version_id, token):
    if _https_host(url) not in ('civitai.com', 'www.civitai.com'):
        raise StudioError(409, 'Civitai 未提供可信的下载地址')
    if urlsplit(url).path != f'/api/download/models/{version_id}':
        raise StudioError(409, 'Civitai 下载地址与版本不匹配')
    with _request(url, token=token) as response:
        if response.status_code in (301, 302, 303, 307, 308):
            destination = response.headers.get('location', '')
            host = _https_host(destination, download_redirect=True)
            if (any(host == domain or host.endswith('.' + domain) for domain in DOWNLOAD_DOMAINS)
                    and not (token and (token in destination or token in unquote(destination)))):
                return destination
            raise StudioError(502, 'Civitai 下载重定向不受信任')
        content_type = response.headers.get('content-type', '').lower()
        if (not token and response.status_code in (200, 206)
                and not any(kind in content_type for kind in ('text/', 'json', 'xml'))):
            return url
    raise StudioError(409, 'Civitai 未提供可由节点直接下载的临时地址')


def _install(service, node_id, body):
    source = body.get('source', 'civitai')
    if source not in ('civitai', 'hf-mirror'):
        raise StudioError(400, '不支持的 LoRA 下载来源')
    version_id = _identifier(body.get('versionId'))
    file_id = _identifier(body.get('fileId'))
    digest = _validate_sha256_hex(body.get('sha256'), 'sha256')
    instance = _text(body.get('instance'), 'instance', 256, False)
    base = _text(body.get('base_name'), 'base_name', 512, False)
    if not digest:
        raise StudioError(400, '安装 LoRA 必须指定完整 SHA256')
    card, version = _version(version_id)
    selected = next((file for file in card['files'] if file['fileId'] == file_id and file['sha256'] == digest), None)
    if not selected:
        raise StudioError(409, '文件或 SHA256 已变更，请刷新后重试')
    filename = f'civ_{version_id}_{file_id}_{digest[:12]}.safetensors'
    report = _check(service, node_id, body, [{'filename': filename, 'size': selected['size'], 'sha256': digest}])
    if (report.get('instance') != instance or report.get('base_name') != base
            or 'workflow_hash' in body and body['workflow_hash'] != report.get('workflow_hash')):
        raise StudioError(409, '节点、底模或工作流已变化，请重新检查')
    if report.get('can_append') is not True:
        raise StudioError(409, '当前工作流不支持追加 LoRA')
    if not report['workflow_ready']:
        raise StudioError(409, report['workflow_reason'] or '工作流依赖尚未核实，请更新 GPU 网关')
    basename = base.replace('\\', '/').rsplit('/', 1)[-1].lower()
    if 'moss' in basename:
        if card['baseModel'].strip().lower() not in ('', 'other', 'moss image'):
            raise StudioError(409, '该版本的底模与当前 MOSS Image 不兼容')
        variant = 'SFT' if 'sft' in basename or 'pornmastermoss' in basename else 'Base' if 'base' in basename else ''
        expected = MOSS_VARIANTS.get(version_id)
        if not expected and card['baseModel'].lower() == 'moss image':
            matches = set(re.findall(r'(?:^|[^a-z0-9]|moss)(base|sft)(?=$|[^a-z0-9])', card['version'].lower()))
            if len(matches) == 1:
                expected = 'Base' if 'base' in matches else 'SFT'
        if variant and expected and expected != variant:
            raise StudioError(409, f'该版本不适用于当前 MOSS Image {variant} 底模')
    if report['items'][0]['available']:
        return {'lora_name': report['items'][0]['lora_name']}
    if report['free_bytes'] < selected['size']:
        raise StudioError(409, '节点可用磁盘空间不足')
    if source == 'hf-mirror':
        # Only public, scanned files with a pinned copy in the project archive.
        # The client supplies neither the remote location nor a mirror credential.
        try:
            archive = json.loads(Path(__file__).with_name('civitai_archive.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise StudioError(503, '未部署 LoRA 归档清单，请更新面板') from None
        mirror = _object(_object(archive).get(str(version_id)))
        if (not _safe_filename(mirror.get('path')) or any(mirror.get(key) != selected[key]
                                                        for key in ('fileId', 'size', 'sha256'))):
            raise StudioError(409, '该文件没有与官方摘要一致的公开归档')
        url = 'https://hf-mirror.com/mossloras/moss-image-lora-archive/resolve/main/' + mirror['path']
    else:
        entry = next(entry for entry in version['files'] if _file_info(entry) == selected)
        url = _download_url(entry.get('downloadUrl'), version_id, _token(service))
    download = service.call('POST', '/cache/download', {'source': 'url', 'url': url, 'target_dir': 'loras',
                            'filename': filename, 'sha256': digest}, node_id=node_id)
    task_id = _object(download.get('task')).get('id')
    if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', task_id):
        raise StudioError(502, '节点未返回有效的下载任务')
    return {'task': {'id': task_id, 'filename': filename}}


def dispatch_loras(service, method, parts, query, body):
    try:
        if method == 'GET' and parts == ['search']:
            return _search(query)
        if method == 'GET' and parts == ['library']:
            return {'items': service.store.listing(FAVORITES), 'configured': bool(_token(service))}
        if method == 'PUT' and len(parts) == 2 and parts[0] == 'library':
            return _favorite(service, _identifier(parts[1]), body)
        if method == 'POST' and parts in (['check'], ['install']):
            node_id = _target_node(service, body.get('node_id'))
            common = {'node_id', 'wf', 'workflow_values', 'steps'}
            if parts == ['check'] and not set(body) - common - {'files'}:
                return _check(service, node_id, body, body.get('files'))
            if parts == ['install'] and not set(body) - common - {'versionId', 'fileId', 'sha256', 'instance', 'base_name', 'workflow_hash', 'source'}:
                return _install(service, node_id, body)
            raise StudioError(400, 'LoRA 请求包含不支持的字段')
        raise StudioError(404, '没有这个 LoRA 操作')
    except (LibraryError, QueueError) as error:
        raise StudioError(error.status, str(error)) from None
