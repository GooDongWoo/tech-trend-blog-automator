import json
import pytest
from config import Settings


def config(**kwargs):
    return Settings(_env_file=None, GEMINI_API_KEY='secret-key', GEMINI_MODEL='primary',
                    LLM_FALLBACK_MODELS=['gemini:backup'], **kwargs)


class Failure(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__('secret-key private prompt')


def test_transient_retry_success_and_output_limit():
    from src.llm.client import ModelClient
    calls = []
    def transport(**request):
        calls.append(request)
        if len(calls) == 1:
            raise Failure(503)
        return 'answer'
    assert ModelClient(transport=transport, config=config(), sleep=lambda _: None).generate('draft', 'input', max_output_tokens=12) == 'answer'
    assert len(calls) == 2
    assert all(call['max_output_tokens'] == 12 for call in calls)


def test_nonretryable_error_does_not_iterate_fallbacks():
    from src.llm.client import ModelClient, ModelCallError
    calls = []
    def transport(**request):
        calls.append(request)
        raise Failure(404)
    with pytest.raises(ModelCallError):
        ModelClient(transport=transport, config=config()).generate('draft', 'input')
    assert len(calls) == 1


def test_deadline_and_redacted_capture(tmp_path):
    from src.llm.client import ModelClient, ModelCallError
    now = [0.0]
    calls = []
    def transport(**request):
        calls.append(request)
        now[0] += 2
        raise Failure(503)
    with pytest.raises(ModelCallError, match='deadline'):
        ModelClient(transport=transport, config=config(LLM_STAGE_TIMEOUT_SECONDS=2), clock=lambda: now[0]).generate('draft', 'private prompt', artifact_dir=tmp_path)
    assert len(calls) == 1
    assert calls[0]['timeout'] == 2
    capture = next(tmp_path.glob('*.json')).read_text()
    assert 'secret-key' not in capture and 'private prompt' not in capture
    assert json.loads(capture)['status'] == 'deadline_exhausted'


def test_positive_limits():
    from src.llm.client import ModelClient
    with pytest.raises(ValueError):
        config(LLM_MAX_ATTEMPTS=0)
    with pytest.raises(ValueError):
        ModelClient(transport=lambda **_: 'text', config=config()).generate('draft', 'input', max_output_tokens=0)


def test_gemini_httpx_timeout_is_retryable():
    import httpx
    from src.llm.client import ModelClient
    calls = []
    def transport(**request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout('secret-key')
        return 'answer'
    assert ModelClient(transport=transport, config=config(), sleep=lambda _: None).generate('draft', 'input') == 'answer'


def test_attempt_budget_and_remaining_timeout():
    from src.llm.client import ModelClient, ModelCallError
    now, calls = [0.0], []
    def transport(**request):
        calls.append(request)
        now[0] += 1
        raise Failure(429)
    def sleep(seconds):
        now[0] += seconds
    with pytest.raises(ModelCallError, match='attempts_exhausted'):
        ModelClient(transport=transport, config=config(LLM_MAX_ATTEMPTS=2, LLM_STAGE_TIMEOUT_SECONDS=5),
                    clock=lambda: now[0], sleep=sleep).generate('draft', 'input')
    assert [call['timeout'] for call in calls] == [5, 3]
    assert [call['model'] for call in calls] == ['primary', 'backup']


@pytest.mark.parametrize('provider', ['gemini', 'openai'])
def test_sdk_limits_without_network(monkeypatch, provider):
    from types import SimpleNamespace
    from src.llm.client import ModelClient
    captured = {}
    def generate(**request):
        captured['request'] = request
        return SimpleNamespace(text='answer', choices=[SimpleNamespace(message=SimpleNamespace(content='answer'))])
    class Client:
        def __init__(self, **kwargs):
            captured['client'] = kwargs
            self.models = SimpleNamespace(generate_content=generate)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=generate))
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    if provider == 'gemini':
        from google import genai
        monkeypatch.setattr(genai, 'Client', Client)
        cfg = config()
    else:
        import openai
        monkeypatch.setattr(openai, 'OpenAI', Client)
        cfg = Settings(_env_file=None, GEMINI_API_KEY='', OPENAI_API_KEY='secret-key')
    assert ModelClient(config=cfg).generate('draft', 'input', max_output_tokens=17) == 'answer'
    if provider == 'gemini':
        assert captured['client']['http_options'].retry_options.attempts == 1
        assert 0 < captured['client']['http_options'].timeout <= 30000
        assert captured['request']['config'].max_output_tokens == 17
    else:
        assert captured['client']['max_retries'] == 0
        assert 0 < captured['client']['timeout'] <= 30
        assert captured['request']['max_completion_tokens'] == 17

@pytest.mark.parametrize('provider', ['gemini', 'openai'])
def test_sdk_usage_and_measured_elapsed_are_captured(monkeypatch, tmp_path, provider):
    from types import SimpleNamespace
    from src.llm.client import ModelClient
    now = [0.0]
    def generate(**request):
        now[0] += 1.25
        return SimpleNamespace(text='answer', choices=[SimpleNamespace(message=SimpleNamespace(content='answer'))],
            usage_metadata=SimpleNamespace(prompt_token_count=9, candidates_token_count=4, total_token_count=13),
            usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4, total_tokens=13))
    class Client:
        def __init__(self, **kwargs):
            self.models = SimpleNamespace(generate_content=generate)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=generate))
        def __enter__(self): return self
        def __exit__(self, *args): pass
    if provider == 'gemini':
        from google import genai
        monkeypatch.setattr(genai, 'Client', Client)
        cfg = config()
    else:
        import openai
        monkeypatch.setattr(openai, 'OpenAI', Client)
        cfg = Settings(_env_file=None, GEMINI_API_KEY='', OPENAI_API_KEY='secret')
    assert ModelClient(config=cfg, clock=lambda: now[0]).generate('draft', 'private', artifact_dir=tmp_path) == 'answer'
    record = json.loads(next(tmp_path.glob('*.json')).read_text())
    assert record['elapsed_seconds'] == 1.25
    assert record['attempts'][0]['usage'] == {'input_tokens': 9, 'output_tokens': 4, 'total_tokens': 13}


def test_text_transport_usage_is_unknown(tmp_path):
    from src.llm.client import ModelClient
    ModelClient(transport=lambda **_: 'answer', config=config()).generate('draft', 'private', artifact_dir=tmp_path)
    record = json.loads(next(tmp_path.glob('*.json')).read_text())
    assert record['attempts'][0]['usage'] is None
    assert record['elapsed_seconds'] >= 0


def test_llm_provider_defaults_and_agy_settings(monkeypatch):
    for name in ('LLM_PROVIDER', 'AGY_CLI_PATH', 'AGY_MODEL'):
        monkeypatch.delenv(name, raising=False)
    cfg = Settings(_env_file=None)
    assert cfg.llm_provider == 'auto'
    assert cfg.agy_cli_path == ''
    assert cfg.agy_model == 'gemini-4-neon-medium'

    agy_cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH='C:/Users/dongwoo/.gemini/bin/agy.exe',
        AGY_MODEL='gemini-4-neon-high',
    )
    assert agy_cfg.llm_provider == 'agy'
    assert agy_cfg.agy_cli_path == 'C:/Users/dongwoo/.gemini/bin/agy.exe'
    assert agy_cfg.agy_model == 'gemini-4-neon-high'


def test_invalid_llm_provider_rejected():
    with pytest.raises(ValueError):
        Settings(_env_file=None, LLM_PROVIDER='unknown')


def test_agy_provider_runs_stream_json_in_isolated_cwd_and_captures_usage(monkeypatch, tmp_path):
    from pathlib import Path
    import subprocess
    from types import SimpleNamespace
    from src.llm import client as llm_client

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    recorded = {}

    def fake_run(cmd, **kwargs):
        recorded['cmd'] = cmd
        recorded['input'] = kwargs['input']
        recorded['cwd'] = kwargs['cwd']
        recorded['timeout'] = kwargs['timeout']
        assert kwargs['cwd'] != str(tmp_path)
        assert list(Path(kwargs['cwd']).iterdir()) == []
        stdout = "\n".join([
            json.dumps({"event": "init", "conversation_id": "conv-1"}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-1",
                    "status": "SUCCESS",
                    "response": "draft answer\n",
                    "duration_seconds": 3.5,
                    "num_turns": 1,
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 45,
                        "thinking_tokens": 20,
                        "total_tokens": 165,
                    },
                },
            }),
        ])
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="warning: harmless")

    monkeypatch.setattr(subprocess, 'run', fake_run)
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(fake_cli),
        AGY_MODEL='gemini-4-neon-medium',
        LLM_REQUEST_TIMEOUT_SECONDS=120,
        LLM_STAGE_TIMEOUT_SECONDS=180,
    )
    now = [0.0]
    def clock():
        now[0] += 0.5
        return now[0]

    result = llm_client.ModelClient(config=cfg, clock=clock).generate(
        'draft', 'private long prompt', artifact_dir=tmp_path
    )
    assert result == 'draft answer\n'
    assert recorded['cmd'][0] == str(fake_cli)
    assert '--model' in recorded['cmd'] and 'gemini-4-neon-medium' in recorded['cmd']
    assert '--disable-slash-commands' in recorded['cmd']
    assert '--input-format' in recorded['cmd'] and '--output-format' in recorded['cmd']
    assert json.loads(recorded['input'].strip()) == {
        "event": "user",
        "message": {"content": "private long prompt"},
    }
    capture_text = next(tmp_path.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'private long prompt' not in capture_text
    assert 'harmless' not in capture_text
    capture = json.loads(capture_text)
    assert capture['status'] == 'success'
    assert capture['attempts'][0]['provider'] == 'agy'
    assert capture['attempts'][0]['model'] == 'gemini-4-neon-medium'
    assert capture['attempts'][0]['usage'] == {
        'input_tokens': 120,
        'output_tokens': 45,
        'total_tokens': 165,
    }


def test_agy_provider_retries_on_timeout_then_succeeds(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from src.llm import client as llm_client

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "event": "result",
                "result": {"status": "SUCCESS", "response": "recovered", "usage": None},
            }),
            stderr="",
        )

    monkeypatch.setattr(subprocess, 'run', fake_run)
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(fake_cli),
        AGY_MODEL='gemini-4-neon-medium',
        LLM_FALLBACK_MODELS=['agy:gemini-helium-medium'],
        LLM_MAX_ATTEMPTS=2,
        LLM_REQUEST_TIMEOUT_SECONDS=60,
        LLM_STAGE_TIMEOUT_SECONDS=120,
    )
    output = llm_client.ModelClient(config=cfg, sleep=lambda _: None).generate('draft', 'input')
    assert output == 'recovered'
    assert len(calls) == 2
    assert 'gemini-4-neon-medium' in calls[0]
    assert 'gemini-helium-medium' in calls[1]


def test_agy_provider_missing_binary_raises_unavailable(tmp_path):
    from src.llm.client import ModelClient, ModelCallError

    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(tmp_path / 'missing-agy.exe'),
    )
    with pytest.raises(ModelCallError, match='llm_unavailable'):
        ModelClient(config=cfg).generate('draft', 'input')


def test_agy_provider_nonretryable_auth_error_stops_immediately(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from src.llm.client import ModelClient, ModelCallError

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(
            returncode=1,
            stdout=json.dumps({
                "event": "result",
                "result": {"status": "ERROR", "error": "authentication required: secret-token"},
            }),
            stderr="secret-token",
        )

    monkeypatch.setattr(subprocess, 'run', fake_run)
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(fake_cli),
        LLM_FALLBACK_MODELS=['agy:gemini-helium-medium'],
        LLM_MAX_ATTEMPTS=2,
    )
    with pytest.raises(ModelCallError, match='llm_nonretryable_error'):
        ModelClient(config=cfg).generate('draft', 'private', artifact_dir=tmp_path)
    assert len(calls) == 1
    capture_text = next(tmp_path.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'secret-token' not in capture_text and 'private' not in capture_text


def test_auto_provider_uses_available_agy_fallback_and_fails_when_none_available(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from src.llm.client import ModelClient, ModelCallError

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "event": "result",
                "result": {"status": "SUCCESS", "response": "from agy fallback", "usage": None},
            }),
            stderr="",
        )

    monkeypatch.setattr(subprocess, 'run', fake_run)
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='auto',
        GEMINI_API_KEY='',
        OPENAI_API_KEY='',
        AGY_CLI_PATH=str(fake_cli),
        LLM_FALLBACK_MODELS=['agy:gemini-4-neon-medium'],
    )
    assert ModelClient(config=cfg).generate('draft', 'input') == 'from agy fallback'
    assert len(calls) == 1
    assert 'gemini-4-neon-medium' in calls[0]

    no_provider_cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='auto',
        GEMINI_API_KEY='',
        OPENAI_API_KEY='',
        LLM_FALLBACK_MODELS=[],
    )
    with pytest.raises(ModelCallError, match='llm_unavailable'):
        ModelClient(config=no_provider_cfg).generate('draft', 'input')

    explicit_missing_cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='openai',
        GEMINI_API_KEY='',
        OPENAI_API_KEY='',
        AGY_CLI_PATH=str(fake_cli),
        LLM_FALLBACK_MODELS=['agy:gemini-4-neon-medium'],
    )
    with pytest.raises(ModelCallError, match='llm_unavailable'):
        ModelClient(config=explicit_missing_cfg).generate('draft', 'input')
    assert len(calls) == 1


def test_agy_capture_records_redacted_error_code_and_exit_code(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from src.llm import client as llm_client

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(fake_cli),
        LLM_MAX_ATTEMPTS=1,
    )

    # Nonzero exit with secret stderr -> agy_nonzero_exit + exit_code
    nonzero_dir = tmp_path / 'nonzero'
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda *a, **k: SimpleNamespace(returncode=2, stdout='', stderr='unknown flag: --secret-flag'),
    )
    with pytest.raises(llm_client.ModelCallError, match='llm_nonretryable_error'):
        llm_client.ModelClient(config=cfg).generate('draft', 'private-prompt', artifact_dir=nonzero_dir)
    nonzero_text = next(nonzero_dir.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'secret-flag' not in nonzero_text and 'private-prompt' not in nonzero_text
    nonzero_attempt = json.loads(nonzero_text)['attempts'][0]
    assert nonzero_attempt['error_code'] == 'agy_nonzero_exit'
    assert nonzero_attempt['exit_code'] == 2

    # TimeoutExpired -> timeout_expired (no exit_code, no raw output)
    timeout_dir = tmp_path / 'timeout'
    def raise_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5, output='raw-out-secret', stderr='raw-err-secret')
    monkeypatch.setattr(subprocess, 'run', raise_timeout)
    with pytest.raises(llm_client.ModelCallError, match='llm_attempts_exhausted'):
        llm_client.ModelClient(config=cfg, sleep=lambda _: None).generate('draft', 'private-prompt', artifact_dir=timeout_dir)
    timeout_text = next(timeout_dir.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'raw-out-secret' not in timeout_text and 'raw-err-secret' not in timeout_text and 'private-prompt' not in timeout_text
    timeout_attempt = json.loads(timeout_text)['attempts'][0]
    assert timeout_attempt['error_code'] == 'timeout_expired'
    assert 'exit_code' not in timeout_attempt

    # Nonzero exit with result error event -> agy_result_error + exit_code
    result_err_dir = tmp_path / 'result_err'
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda *a, **k: SimpleNamespace(
            returncode=7,
            stdout=json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'error': 'invalid model: secret-m'}}),
            stderr='stderr-secret',
        ),
    )
    with pytest.raises(llm_client.ModelCallError, match='llm_nonretryable_error'):
        llm_client.ModelClient(config=cfg).generate('draft', 'private-prompt', artifact_dir=result_err_dir)
    result_err_text = next(result_err_dir.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'secret-m' not in result_err_text and 'stderr-secret' not in result_err_text
    result_err_attempt = json.loads(result_err_text)['attempts'][0]
    assert result_err_attempt['error_code'] == 'agy_result_error'
    assert result_err_attempt['exit_code'] == 7

    # OSError -> os_error (non-retryable, no message leakage)
    os_err_dir = tmp_path / 'os_err'
    def raise_os_error(*args, **kwargs):
        raise OSError('secret-os-detail')
    monkeypatch.setattr(subprocess, 'run', raise_os_error)
    with pytest.raises(llm_client.ModelCallError, match='llm_nonretryable_error'):
        llm_client.ModelClient(config=cfg).generate('draft', 'private-prompt', artifact_dir=os_err_dir)
    os_err_text = next(os_err_dir.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'secret-os-detail' not in os_err_text
    assert json.loads(os_err_text)['attempts'][0]['error_code'] == 'os_error'

    # Network timeout -> safe category error_code (no message leakage)
    import httpx
    net_dir = tmp_path / 'net_timeout'
    def raise_net_timeout(**kwargs):
        raise httpx.ReadTimeout('secret-url-token')
    with pytest.raises(llm_client.ModelCallError, match='llm_attempts_exhausted'):
        llm_client.ModelClient(transport=raise_net_timeout, config=config(LLM_MAX_ATTEMPTS=1)).generate(
            'draft', 'private-prompt', artifact_dir=net_dir
        )
    net_text = next(net_dir.glob('model-call-*.json')).read_text(encoding='utf-8')
    assert 'secret-url-token' not in net_text
    assert json.loads(net_text)['attempts'][0]['error_code'] == 'timeout'


def test_agy_temp_directory_uses_ignore_cleanup_errors(monkeypatch, tmp_path):
    import subprocess
    import tempfile
    from types import SimpleNamespace
    from src.llm import client as llm_client

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    seen_kwargs = {}
    real_tempdir = tempfile.TemporaryDirectory

    def spy_tempdir(*args, **kwargs):
        seen_kwargs.update(kwargs)
        return real_tempdir(*args, **kwargs)

    monkeypatch.setattr(tempfile, 'TemporaryDirectory', spy_tempdir)
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda *a, **k: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'ok'}}),
            stderr='',
        ),
    )
    cfg = Settings(_env_file=None, LLM_PROVIDER='agy', AGY_CLI_PATH=str(fake_cli))
    assert llm_client.ModelClient(config=cfg).generate('draft', 'input') == 'ok'
    assert seen_kwargs.get('prefix') == 'agy-llm-'
    assert seen_kwargs.get('ignore_cleanup_errors') is True


@pytest.mark.parametrize(
    ('message', 'expected_retryable', 'expected_status'),
    [
        ('request_id=15032 failed', False, None),
        ('port 14290 closed', False, None),
        ('authentication required', False, None),
        ('invalid model: gemini-nope', False, None),
        ('unknown flag: --bogus', False, None),
        ('HTTP 500 Internal error', True, 500),
        ('HTTP 408 Request Timeout', True, 408),
        ('HTTP 429', True, 429),
        ('HTTP 502', True, 502),
        ('HTTP 503', True, 503),
        ('HTTP 504', True, 504),
        ('operation timed out', True, None),
        ('RESOURCE_EXHAUSTED', True, None),
        ('temporarily unavailable', True, None),
        ('deadline exceeded', True, None),
        ('connection reset by peer', True, None),
        ('unexpected EOF', True, None),
    ],
)
def test_agy_retry_classification_word_boundaries_and_terms(message, expected_retryable, expected_status):
    from src.llm import client as llm_client

    assert llm_client._is_retryable_agy_error(message) is expected_retryable
    assert llm_client._extract_http_status(message) == expected_status


def test_agy_missing_result_and_nonzero_exit_retry_driven_by_classification(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace
    from src.llm import client as llm_client

    fake_cli = tmp_path / 'agy.exe'
    fake_cli.write_text('', encoding='utf-8')
    cfg = Settings(
        _env_file=None,
        LLM_PROVIDER='agy',
        AGY_CLI_PATH=str(fake_cli),
        LLM_MAX_ATTEMPTS=2,
    )

    # request_id=15032 on nonzero exit must NOT be retried
    calls = []
    def fake_nonretry(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout='', stderr='request_id=15032 failed')
    monkeypatch.setattr(subprocess, 'run', fake_nonretry)
    with pytest.raises(llm_client.ModelCallError, match='llm_nonretryable_error'):
        llm_client.ModelClient(config=cfg, sleep=lambda _: None).generate('draft', 'input')
    assert len(calls) == 1

    # Exit 0 with no result event -> agy_missing_result, NOT retried
    calls.clear()
    def fake_missing(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=json.dumps({'event': 'init'}), stderr='')
    monkeypatch.setattr(subprocess, 'run', fake_missing)
    missing_dir = tmp_path / 'missing_result'
    with pytest.raises(llm_client.ModelCallError, match='llm_nonretryable_error'):
        llm_client.ModelClient(config=cfg, sleep=lambda _: None).generate('draft', 'input', artifact_dir=missing_dir)
    assert len(calls) == 1
    assert json.loads(next(missing_dir.glob('model-call-*.json')).read_text(encoding='utf-8'))['attempts'][0]['error_code'] == 'agy_missing_result'

    # HTTP 500 on nonzero exit IS retried then succeeds
    calls.clear()
    def fake_retry_500(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            return SimpleNamespace(returncode=1, stdout='', stderr='HTTP 500 backend error')
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'ok'}}),
            stderr='',
        )
    monkeypatch.setattr(subprocess, 'run', fake_retry_500)
    assert llm_client.ModelClient(config=cfg, sleep=lambda _: None).generate('draft', 'input') == 'ok'
    assert len(calls) == 2


def test_usage_from_mapping_and_parse_agy_stream_edge_cases():
    from src.llm import client as llm_client

    # _usage_from_mapping rejects bool, negative, and partial dicts
    assert llm_client._usage_from_mapping({'input_tokens': True, 'output_tokens': 1, 'total_tokens': 2}) is None
    assert llm_client._usage_from_mapping({'input_tokens': -1, 'output_tokens': 1, 'total_tokens': 0}) is None
    assert llm_client._usage_from_mapping({'input_tokens': 10, 'output_tokens': 5}) is None
    assert llm_client._usage_from_mapping({'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15}) == {
        'input_tokens': 10,
        'output_tokens': 5,
        'total_tokens': 15,
    }

    # Non-result events carrying status must be ignored
    stream = '\n'.join([
        json.dumps({'event': 'tool_call', 'status': 'ERROR', 'error': 'HTTP 500 ignore me'}),
        json.dumps({'event': 'step', 'status': 'SUCCESS', 'response': 'wrong event'}),
        json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'real answer'}}),
    ])
    assert llm_client._parse_agy_stream(stream) == ('real answer', None)

    # Single-line non-result event carrying status must raise agy_missing_result
    with pytest.raises(llm_client._AgyTransportError) as missing_exc:
        llm_client._parse_agy_stream(json.dumps({'event': 'progress', 'status': 'SUCCESS', 'response': 'nope'}))
    assert missing_exc.value.code == 'agy_missing_result'

    # Single-object fallback without 'event' still works
    assert llm_client._parse_agy_stream(json.dumps({'status': 'SUCCESS', 'response': 'fallback ok'})) == ('fallback ok', None)

    # Missing, empty, or None status on result event fails closed
    for bad_result in (
        {'response': 'should fail'},
        {'status': '', 'response': 'should fail'},
        {'status': None, 'response': 'should fail'},
    ):
        with pytest.raises(llm_client._AgyTransportError) as status_exc:
            llm_client._parse_agy_stream(json.dumps({'event': 'result', 'result': bad_result}))
        assert status_exc.value.code == 'agy_result_error'
        assert status_exc.value.retryable is False


