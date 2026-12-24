#!/usr/bin/env python3
"""Quick, reproducible OpenAI-compatible LLM throughput and quality benchmark.

Examples::

    python scripts/benchmark_llm.py --work /path/to/koma-notebook-runtime
    KOMA_API_TOKEN=... python scripts/benchmark_llm.py --base-url https://host.example/v1
    python scripts/benchmark_llm.py --base-url http://127.0.0.1:8090/v1

The report includes llama.cpp server generation timing when available and a
separate end-to-end rate. Credentials and full endpoint URLs are never printed.
"""
from __future__ import annotations

import argparse
import ast
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

USER_AGENT = 'koma-llm-benchmark/1.0'
LOOPBACK = ('localhost', '127.0.0.1', '::1')


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _open(request, timeout):
    handlers = [_NoRedirect()]
    if urlsplit(request.full_url).hostname in LOOPBACK:
        handlers.append(ProxyHandler({}))
    return build_opener(*handlers).open(request, timeout=timeout)


def _validate_code(content: str) -> bool:
    """Only inspect syntax and structure. Never execute generated code."""
    text = content.strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.partition(chr(10))[2][:-3].strip()
    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return False
    functions = [node for node in module.body if isinstance(node, ast.FunctionDef)
                 and node.name == 'sum_odd_squares' and len(node.args.args) == 1]
    return (len(functions) == 1 and any(isinstance(node, ast.Return) for node in ast.walk(functions[0]))
            and sum(isinstance(node, ast.Assert) for node in ast.walk(module)) >= 3)


def _validate_structured(content: str) -> bool:
    try:
        result = json.loads(content.strip())
    except (ValueError, RecursionError):
        return False
    return (isinstance(result, dict) and result.get('answer') == 391
            and result.get('language') == 'zh'
            and result.get('checks') == [{'name': 'math', 'passed': True},
                                         {'name': 'format', 'passed': True}]
            and result.get('items') == list(range(10)))


CASES = (
    {
        'id': 'chinese',
        'prompt': ('请用简体中文写 8 条简短要点，介绍一个本地大语言模型适合做什么、'
                   '以及用户如何核验答案。每条一行，不要写前言。'),
        'validate': lambda content: len(re.findall(r'[\u3400-\u9fff]', content)) >= 35,
    },
    {
        'id': 'coding',
        'prompt': ('只输出 Python 代码。实现 sum_odd_squares(n)，返回 1 到 n（含 n）中所有奇数的平方和，'
                   '附带类型标注、简短 docstring 和三个 assert 测试。'),
        'validate': _validate_code,
    },
    {
        'id': 'structured',
        'prompt': ('只输出一个紧凑的 JSON 对象，不要 Markdown。answer 为 17×23 的整数结果，'
                   'language 为字符串 zh，checks 为数组 [{"name":"math","passed":true},'
                   '{"name":"format","passed":true}]，items 为从 0 到 9（含）的升序整数数组。'),
        'validate': _validate_structured,
    },
)


def _work_key(work: Path) -> str:
    try:
        access = json.loads((work.expanduser() / 'access.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        raise ValueError('工作目录中的 access.json 不可读或 JSON 格式无效') from None
    key = access.get('api_key') if isinstance(access, dict) else None
    if not isinstance(key, str) or len(key) < 16:
        raise ValueError('工作目录中的 access.json 没有有效密钥')
    return key


def _safe_base_url(value: str) -> str:
    """Validate an endpoint without ever echoing potentially sensitive URL text."""
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise ValueError('base URL 格式无效') from None
    if (not parsed.hostname or '@' in parsed.netloc or parsed.query or parsed.fragment
            or not (parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in LOOPBACK))):
        raise ValueError('公网须使用 HTTPS，地址中不能包含凭据或查询参数')
    path = parsed.path.rstrip('/')
    if not path.endswith('/v1'):
        path += '/v1'
    return urlunsplit((parsed.scheme, parsed.netloc, path, '', ''))


def _request_json(url: str, *, token: str | None, payload: dict[str, Any] | None,
                  timeout: float, max_response_bytes: int = 2 * 1024 * 1024) -> tuple[dict[str, Any], float]:
    headers = {'Accept': 'application/json', 'User-Agent': USER_AGENT}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    started = time.perf_counter()
    try:
        request = Request(url, data=data, headers=headers)
        with _open(request, timeout=timeout) as response:
            raw = response.read(max_response_bytes + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            raise RuntimeError('认证失败（HTTP 401/403），请检查访问权限') from None
        raise RuntimeError(f'服务请求失败（HTTP {exc.code}）') from None
    except (HTTPException, OSError, ValueError):
        raise RuntimeError('服务连接失败或请求超时') from None
    elapsed = time.perf_counter() - started
    if len(raw) > max_response_bytes:
        raise RuntimeError('服务响应超出安全大小限制')
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise RuntimeError('服务响应不是合法 JSON') from None
    if not isinstance(result, dict):
        raise RuntimeError('服务返回格式无效')
    return result, elapsed


def _model_name(base_url: str, token: str | None, model: str | None, timeout: float) -> str:
    if model:
        return model
    payload, _ = _request_json(base_url + '/models', token=token, payload=None, timeout=timeout)
    models = payload.get('data')
    if not isinstance(models, list) or not models:
        raise RuntimeError('服务未列出可用模型，请使用 --model 指定')
    for entry in models:
        name = entry.get('id') if isinstance(entry, dict) else None
        if isinstance(name, str) and name.strip() and name not in ('moss-image', 'moss-image-anime'):
            return name
    raise RuntimeError('服务未列出可用语言模型')


def _count(*values) -> int | None:
    return next((v for v in values if type(v) is int and 0 <= v < 2**63), None)


def _rate(value) -> float | None:
    return round(value, 3) if type(value) in (int, float) and 0 < value < math.inf else None


def _median(values: list[float | None]) -> float | None:
    usable = [value for value in values if value is not None]
    return round(statistics.median(usable), 3) if usable else None


def benchmark(*, base_url: str, token: str | None = None, model: str | None = None,
              repeats: int = 1, max_tokens: int = 256, timeout: float = 120,
              seed: int = 42) -> dict[str, Any]:
    """Benchmark three fixed prompts, returning only sanitized measurements."""
    if not 1 <= repeats <= 20 or not 16 <= max_tokens <= 4096 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('重复次数、生成长度或超时时间超出范围')
    api = _safe_base_url(base_url)
    if token and not (token.isascii() and token.isprintable() and token.strip() == token):
        raise ValueError('令牌格式无效')
    model_id = _model_name(api, token, model, timeout)
    if token and token in model_id:
        raise ValueError('模型 ID 含凭据')
    samples: list[dict[str, Any]] = []
    for case in CASES:
        for repeat in range(1, repeats + 1):
            payload = {
                'model': model_id,
                'messages': [{'role': 'user', 'content': case['prompt']}],
                'max_tokens': max_tokens,
                'temperature': 0,
                'seed': seed,
                'stream': False,
                'chat_template_kwargs': {'enable_thinking': False},
            }
            response, elapsed = _request_json(
                api + '/chat/completions', token=token, payload=payload, timeout=timeout,
            )
            try:
                choice = response['choices'][0]
                content = choice['message']['content']
            except (KeyError, IndexError, TypeError):
                raise RuntimeError(f'{case["id"]} 请求返回无效对话格式') from None
            if not isinstance(content, str):
                content = ''
            usage = response.get('usage') if isinstance(response.get('usage'), dict) else {}
            timings = response.get('timings') if isinstance(response.get('timings'), dict) else {}
            completion_tokens = _count(usage.get('completion_tokens'), timings.get('predicted_n'))
            endpoint_tps = (completion_tokens / elapsed
                            if completion_tokens is not None and elapsed > 0 else None)
            passed = bool(case['validate'](content))
            samples.append({
                'case': case['id'],
                'repeat': repeat,
                'quality_passed': passed,
                'elapsed_seconds': round(elapsed, 4),
                'completion_tokens': completion_tokens,
                'end_to_end_tokens_per_second': _rate(endpoint_tps),
                'engine_predicted_tokens_per_second': _rate(timings.get('predicted_per_second')),
                'prompt_tokens_per_second': _rate(timings.get('prompt_per_second')),
                'prompt_tokens': _count(usage.get('prompt_tokens')),
                'cached_tokens': _count(timings.get('cache_n')),
                'draft_n': _count(timings.get('draft_n')),
                'draft_n_accepted': _count(timings.get('draft_n_accepted')),
                'truncated': choice.get('finish_reason') == 'length',
            })
    summary: dict[str, Any] = {'cases': {}}
    for case in CASES:
        entries = [item for item in samples if item['case'] == case['id']]
        summary['cases'][case['id']] = {
            'quality_passed': sum(item['quality_passed'] for item in entries),
            'runs': len(entries),
            'median_end_to_end_tokens_per_second': _median(
                [item['end_to_end_tokens_per_second'] for item in entries]),
            'median_engine_predicted_tokens_per_second': _median(
                [item['engine_predicted_tokens_per_second'] for item in entries]),
        }
    return {
        'schema_version': 1,
        'benchmark': 'koma-llm-fixed-prompts',
        'model': model_id,
        'seed': seed,
        'max_tokens': max_tokens,
        'repeats': repeats,
        'quality_passed': all(item['quality_passed'] for item in samples),
        'samples': samples,
        'summary': summary,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='测量 OpenAI 兼容 LLM 的速度和基础输出质量')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--work', type=Path, help='从实例工作目录读取 access.json，访问本机 127.0.0.1:8000')
    target.add_argument('--base-url', help='网关或 llama-server 地址，可省略 /v1；令牌读取 KOMA_API_TOKEN')
    parser.add_argument('--model', help='不使用实例配置时可显式指定服务端模型 ID')
    parser.add_argument('--repeats', type=int, default=1, help='每类任务重复次数，默认 1')
    parser.add_argument('--max-tokens', type=int, default=256, help='每次请求的最大输出 token，默认 256')
    parser.add_argument('--timeout', type=float, default=120, help='每个请求超时秒数，默认 120')
    parser.add_argument('--seed', type=int, default=42, help='固定采样 seed，默认 42')
    parser.add_argument('--output', type=Path, help='同时将 JSON 报告写入指定文件')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.work:
            base_url, token = 'http://127.0.0.1:8000', _work_key(args.work)
        else:
            base_url = args.base_url
            token = os.environ.get('KOMA_API_TOKEN') or None
        result = benchmark(base_url=base_url, token=token, model=args.model, repeats=args.repeats,
                           max_tokens=args.max_tokens, timeout=args.timeout, seed=args.seed)
        serialized = json.dumps(result, ensure_ascii=True, indent=2) + chr(10)
        if args.output:
            args.output.expanduser().resolve().write_text(serialized, encoding='utf-8')
        print(serialized, end='')
        return 0 if result['quality_passed'] else 2
    except OSError:
        print('文件不可读写', file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as error:
        print(f'基准测试失败，{error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
