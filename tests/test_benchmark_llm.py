import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from unittest.mock import patch

import pytest

from scripts import benchmark_llm


TOKEN = 'sensitive-test-token-should-never-appear'


def _reply(prompt):
    if '简体中文' in prompt:
        content = '''1. 本地模型可以回答问题。
2. 可以协助写作。
3. 可以总结材料。
4. 可以翻译文本。
5. 可以生成代码。
6. 可以解释概念。
7. 可离线运行。
8. 请核验重要答案。'''
    elif 'Python 代码' in prompt:
        content = '''def sum_odd_squares(n: int) -> int:
    """Sum odd squares up to n."""
    return sum(x * x for x in range(1, n + 1, 2))
assert sum_odd_squares(1) == 1
assert sum_odd_squares(3) == 10
assert sum_odd_squares(5) == 35'''
    else:
        content = json.dumps({'answer': 391, 'language': 'zh',
                              'checks': [{'name': 'math', 'passed': True},
                                         {'name': 'format', 'passed': True}],
                              'items': list(range(10))})
    return content


def _fake_urlopen(calls):
    def open_(request, timeout):
        calls.append(request)
        if request.get_method() == 'GET':
            payload = {'data': [{'id': 'moss-image'}, {'id': 'moss-image-anime'}, {'id': 'qwen-local'}]}
        else:
            body = json.loads(request.data)
            content = _reply(body['messages'][0]['content'])
            payload = {
                'choices': [{'message': {'role': 'assistant', 'content': content}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 40, 'completion_tokens': 30},
                'timings': {'prompt_per_second': 42.0, 'predicted_per_second': 77.5, 'predicted_n': 30},
            }
        return io.BytesIO(json.dumps(payload).encode())
    return open_


def test_benchmark_records_quality_engine_and_end_to_end_rates():
    calls = []
    with (patch.object(benchmark_llm, '_open', _fake_urlopen(calls)),
          patch.object(benchmark_llm.time, 'perf_counter', side_effect=[0, 2, 2, 4, 4, 5, 5, 6])):
        result = benchmark_llm.benchmark(base_url='http://127.0.0.1:8090', token=TOKEN)

    assert result['model'] == 'qwen-local'
    assert result['quality_passed'] is True
    assert [item['case'] for item in result['samples']] == ['chinese', 'coding', 'structured']
    assert all(item['quality_passed'] for item in result['samples'])
    assert result['samples'][0]['end_to_end_tokens_per_second'] == 15
    assert result['samples'][0]['engine_predicted_tokens_per_second'] == 77.5
    assert result['summary']['cases']['structured']['median_engine_predicted_tokens_per_second'] == 77.5
    assert all(request.headers.get('Authorization') == 'Bearer ' + TOKEN for request in calls)
    assert all('/v1/' in request.full_url for request in calls)
    assert TOKEN not in json.dumps(result)


def test_work_binds_local_gateway_uses_live_model_and_emits_one_report(tmp_path, capsys):
    (tmp_path / 'access.json').write_text(json.dumps({'api_key': TOKEN}), encoding='utf-8')
    (tmp_path / 'llm-config.json').write_text(json.dumps({'model': 'model-a'}), encoding='utf-8')
    (tmp_path / 'llm-bootstrap.json').write_text(json.dumps({'gateway_url': 'https://remote.example'}), encoding='utf-8')
    (tmp_path / 'node.json').write_text(json.dumps({'url': 'https://remote.example'}), encoding='utf-8')
    calls = []
    output = tmp_path / 'report.json'
    with patch.object(benchmark_llm, '_open', _fake_urlopen(calls)):
        assert benchmark_llm.main(['--work', str(tmp_path), '--output', str(output)]) == 0
    assert all(r.full_url.startswith('http://127.0.0.1:8000/v1/') for r in calls)
    assert all(r.headers['Authorization'] == 'Bearer ' + TOKEN for r in calls)
    stdout = capsys.readouterr().out
    assert TOKEN not in stdout
    assert json.loads(stdout)['model'] == 'qwen-local'
    assert json.loads(stdout) == json.loads(output.read_text(encoding='utf-8'))


def test_base_url_rejects_credentials_without_echoing_them():
    with pytest.raises(ValueError) as error:
        benchmark_llm._safe_base_url('https://user:' + TOKEN + '@host.example/v1')
    assert TOKEN not in str(error.value)


def test_http_error_does_not_leak_url_or_secret():
    request = benchmark_llm.Request('https://host.example/v1/models')
    with patch.object(benchmark_llm, '_open', side_effect=HTTPError(request.full_url, 401, TOKEN, {}, None)):
        with pytest.raises(RuntimeError, match='认证失败') as error:
            benchmark_llm._request_json(request.full_url, token=TOKEN, payload=None, timeout=1)
    assert TOKEN not in str(error.value)


def test_invalid_structured_reply_fails_quality_check():
    assert not benchmark_llm._validate_structured('{"answer": 392}')


def test_rejects_out_of_range_benchmark_options():
    with pytest.raises(ValueError):
        benchmark_llm.benchmark(base_url='http://localhost:8090', model='x', repeats=0)


@pytest.mark.parametrize('url', ['http://remote.example', 'http://127.0.0.1.example',
                                 'https://remote.example/?key=private', 'file:///data'])
def test_rejects_nonlocal_http_and_query_strings(url):
    with pytest.raises(ValueError):
        benchmark_llm._safe_base_url(url)


def test_loopback_ignores_proxy_and_refuses_redirect(monkeypatch):
    seen = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get('Authorization')))
            self.send_response(302 if self.path == '/v1/models' else 200)
            self.send_header('Location', '/unexpected')
            self.end_headers()

    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:1')
    monkeypatch.setenv('no_proxy', '')
    with HTTPServer(('127.0.0.1', 0), Redirect) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            with pytest.raises(RuntimeError, match='302'):
                benchmark_llm.benchmark(base_url=f'http://127.0.0.1:{server.server_port}', token=TOKEN, timeout=2)
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert seen == [('/v1/models', 'Bearer ' + TOKEN)]


def test_partial_response_triggers_quality_exit_and_no_leak(monkeypatch, capsys):
    requests = []

    def partial(request, timeout):
        requests.append(request)
        response = {'choices': [{'message': {'content': TOKEN}, 'finish_reason': TOKEN}],
                    'timings': {'predicted_n': 11, 'prompt_n': TOKEN, 'draft_n': 6, 'draft_n_accepted': 3}}
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setenv('KOMA_API_TOKEN', TOKEN)
    monkeypatch.setattr(benchmark_llm, '_open', partial)
    assert benchmark_llm.main(['--base-url', 'https://remote.example/v1/', '--model', 'x', '--repeats', '2']) == 2
    assert len(requests) == 6
    for request in requests:
        assert request.headers['Authorization'] == 'Bearer ' + TOKEN
        assert request.full_url == 'https://remote.example/v1/chat/completions'
        body = json.loads(request.data)
        assert body['seed'] == 42 and body['temperature'] == 0
        assert body['chat_template_kwargs'] == {'enable_thinking': False}
    stdout = capsys.readouterr().out
    assert TOKEN not in stdout
    sample = json.loads(stdout)['samples'][0]
    assert not sample['quality_passed'] and sample['completion_tokens'] == 11
    assert sample['draft_n_accepted'] == 3 and sample['draft_n'] == 6
    assert sample['engine_predicted_tokens_per_second'] is None


def test_code_check_requires_syntax_and_assertions():
    valid = _reply('Python 代码')
    assert benchmark_llm._validate_code(valid)
    assert not benchmark_llm._validate_code(valid + ')')
    assert not benchmark_llm._validate_code(valid.partition('assert')[0])
