"""Public Hugging Face GGUF discovery for the Studio deployment wizard."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

import httpx

from model_cache import relative_model


_GIB = 1024**3
_HOSTS = ('huggingface.co', 'hf-mirror.com')
_NAME = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}')
_TEXT_TASKS = (None, '', 'text-generation', 'image-text-to-text', 'text2text-generation', 'any-to-any')
_ALIASES = {'通义千问': 'Qwen', '千问': 'Qwen', '深度求索': 'DeepSeek', '深度探索': 'DeepSeek',
            '羊驼': 'Llama', '智谱': 'GLM', '角色扮演': ' RP ', '无审查版': ' Uncensored ', '无审查': ' Uncensored '}
_AUXILIARY = re.compile(
    r'mmproj|projector|(?:^|[/_. -])(?:adapter|lora|draft|drafter|clip|vae|vocab|tokenizer|'
    r'vision.encoder|text.encoder|controlnet|unet|embedding|imatrix)(?:$|[/_. -])'
    r'|(?:^|[/_. -])mtp/|\d+-of-\d+\.gguf$|[-_.]part\d+\.gguf$', re.I)
_QUANT = re.compile(r'(?:^|[-. /_])((?:I?Q[1-8]|TQ[12])(?:_[A-Z0-9]+){0,3}|BF16|F16|F32)(?=[-. /]|$)', re.I)
_PREFERENCE = ('Q5_K_M', 'Q4_K_M', 'Q5_K_S', 'Q4_K_S', 'Q6_K', 'Q8_0', 'Q4_0', 'IQ4_XS')
_CATALOG = {}  # Cache only public, verified metadata. Node availability is recalculated on every call.


def _valid_repo(value):
    if not isinstance(value, str) or value.count('/') != 1 or '..' in value or '--' in value or value.endswith('.git'):
        return False
    return all(_NAME.fullmatch(part) and not part.endswith(('.', '-')) for part in value.split('/'))


def _repo(value):
    if not isinstance(value, str) or len(value) > 1024 or not value.strip().isprintable():
        raise ValueError('请输入有效的 Hugging Face 仓库名或链接')
    value = value.strip()
    if '://' in value:
        try:
            url = urlsplit(value)
        except ValueError:
            raise ValueError('无法识别模型链接') from None
        if url.scheme != 'https' or url.netloc.lower() not in (*_HOSTS, 'hf.co'):
            raise ValueError('仅支持 Hugging Face 和 HF-Mirror 的 HTTPS 模型链接')
        path = url.path.removeprefix('/').rstrip('/').split('/')
        if any(part in ('', '.', '..') for part in path) or (len(path) > 2 and path[2] not in ('tree', 'blob', 'resolve')):
            raise ValueError('请粘贴模型仓库首页链接')
        value = '/'.join(path[:2])
    if not _valid_repo(value):
        raise ValueError('请使用 作者名/模型名 或 Hugging Face 模型链接')
    return value


async def _query(path, params):
    """Trust the official fingerprint first, even when the node downloads via a mirror."""
    restricted = False
    async with httpx.AsyncClient(timeout=7, follow_redirects=False) as client:
        for host in _HOSTS:
            try:
                response = await client.get(f'https://{host}/api/models{path}', params=params)
                if response.status_code in (401, 404):
                    raise ValueError('找不到公开模型，请检查仓库名或选择无需授权的模型')
                if response.status_code == 403:
                    restricted = True
                    continue
                response.raise_for_status()
                try:
                    result = response.json()
                except ValueError:
                    continue
                if isinstance(result, dict if path else list):
                    return result
            except httpx.HTTPError:
                continue
    if restricted:
        raise ValueError('找不到公开模型，请检查仓库名或选择无需授权的模型')
    raise ValueError('暂时无法连接 Hugging Face 和镜像，请稍后重试')


def _public_text(model):
    return (isinstance(model, dict) and not model.get('private') and not model.get('gated')
            and not model.get('disabled') and model.get('pipeline_tag') in _TEXT_TASKS)


def _count(value):
    return value if type(value) is int and value > 0 else 0


async def search_models(q):
    if not isinstance(q, str) or not q.strip() or not q.strip().isprintable():
        raise ValueError('请输入模型名称或粘贴 Hugging Face 链接')
    q = q.strip()
    if '/' in q:
        return {'items': [{'repo': _repo(q), 'downloads': 0, 'likes': 0}], 'direct': True}
    if len(q) > 120 or not re.fullmatch(r'[\w .+\-]+', q):
        raise ValueError('请使用简短的模型名称搜索')
    for word, alias in _ALIASES.items():
        q = q.replace(word, alias)
    # e.g. 千问35ba3b → Qwen 35b a3b. Keep actual family versions such as Qwen3.5 intact.
    q = re.sub(r'(?i)(Qwen|Llama|DeepSeek|GLM)(?=\d+(?:\.\d+)?b)', r'\1 ', q)
    q = re.sub(r'(?i)(\d+b)(?=a\d+b)', r'\1 ', q)
    data = await _query('', {'search': ' '.join(q.split()), 'filter': 'gguf', 'sort': 'downloads',
                             'direction': -1, 'limit': 24})
    items = []
    for model in data:
        if not _public_text(model):
            continue
        repo = model.get('id') or model.get('modelId')
        if _valid_repo(repo):
            items.append({'repo': repo, 'downloads': _count(model.get('downloads')), 'likes': _count(model.get('likes'))})
        if len(items) == 12:
            break
    return {'items': items, 'direct': False}


def _weight(item):
    if not isinstance(item, dict) or not isinstance(item.get('lfs'), dict):
        return None
    try:
        name = relative_model(item.get('rfilename'))
    except ValueError:
        return None
    if (not name.lower().endswith('.gguf') or not name.isprintable() or any(c in name for c in '?#%')
            or _AUXILIARY.search(name)):
        return None
    lfs = item['lfs']
    sha = lfs.get('sha256')
    size = _count(lfs.get('size', item.get('size')))
    if not isinstance(sha, str) or not re.fullmatch('[a-fA-F0-9]{64}', sha) or not 0 < size <= 500 * _GIB:
        return None
    if 'size' in item and item['size'] != size:
        return None
    quant = _QUANT.search(name)
    return {'filename': name, 'size': size, 'sha256': sha.lower(), 'quant': quant[1].upper() if quant else 'GGUF'}


async def _metadata(repo):
    cached = _CATALOG.get(repo)
    if cached and time.monotonic() < cached[0]:
        return cached[1:]
    data = await _query('/' + repo, {'blobs': 'true'})
    if not _public_text(data):
        raise ValueError('请选择公开、无需授权且支持文本对话的模型')
    revision = data.get('sha')
    if (not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{40}', revision)
            or not isinstance(data.get('siblings'), list) or str(data.get('id', repo)).lower() != repo.lower()):
        raise ValueError('无法核对模型仓库版本，请稍后重试')
    files = [entry for item in data['siblings'] if (entry := _weight(item))]
    if not files:
        raise ValueError('找不到含大小和 SHA256 校验值的单文件 GGUF 主模型，请换一个仓库。暂不支持分片模型')
    if len(_CATALOG) >= 64:
        _CATALOG.pop(next(iter(_CATALOG)))
    _CATALOG[repo] = (time.monotonic() + 300, revision, files)
    return revision, files


async def model_options(repo, source, gpu_total_bytes=0, disk_free_bytes=0, cached_files=(),
                        min_free_bytes=5 * _GIB, cache_remaining_bytes=None):
    """Estimate full GPU fit, leaving 15% or 2 GiB for context and runtime, whichever is larger."""
    repo = _repo(repo)
    if source not in ('hf', 'hf-mirror'):
        raise ValueError('请选择 Hugging Face 或 HF-Mirror 下载源')
    revision, weights = await _metadata(repo)
    gpu, disk = _count(gpu_total_bytes), _count(disk_free_bytes)
    budget = gpu - max(2 * _GIB, gpu * 15 // 100)
    available = disk - _count(min_free_bytes)
    cache = {}
    for item in cached_files or ():
        if isinstance(item, dict):
            path = item.get('name', item.get('filename'))
            if isinstance(path, str):
                cache[path] = item
    files = []
    for weight in weights:
        name, size, sha = weight['filename'], weight['size'], weight['sha256']
        basename = name.split('/')[-1]
        cached = any(entry.get('bytes', entry.get('size')) == size and entry.get('sha256', sha) == sha
                     for path in (name, basename, f'gguf/{sha}/{basename}') if (entry := cache.get(path)))
        blocked = not cached and type(cache_remaining_bytes) is int and size > cache_remaining_bytes
        warnings = []
        if blocked:
            warnings.append('模型缓存额度不足，请调高缓存上限或选择较小版本')
        # Only the gateway knows how many bytes of a previous download it can resume.
        elif disk and not cached and size > available:
            warnings.append('磁盘余量不足以完整下载，若没有可续传的文件，请先释放空间')
        elif not disk and not cached:
            warnings.append('尚未获取磁盘余量')
        if not gpu:
            warnings.append('显存容量未知，请确认节点配置')
        elif size > budget:
            warnings.append('预计显存不足，建议选择较小版本')
        files.append({**weight, 'recommended': False, 'warning': '。'.join(warnings), 'blocked': blocked, 'cached': cached})

    def fits(item):
        return (not item['blocked'] and (not gpu or item['size'] <= budget)
                and (not disk or item['cached'] or item['size'] <= available))

    def rank(item):
        quant = item['quant']
        pref = _PREFERENCE.index(quant) if quant in _PREFERENCE else len(_PREFERENCE)
        if not gpu and quant == 'Q4_K_M':
            pref = -1
        return (not fits(item), item['blocked'], pref, '/' in item['filename'], item['size'])

    files.sort(key=rank)
    first = files[0]
    first['recommended'] = fits(first)
    return {'repo': repo, 'revision': revision, 'files': files, 'gpu_total_bytes': gpu, 'disk_free_bytes': disk,
            'source': source}
