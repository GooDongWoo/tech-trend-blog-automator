"""Bounded provider calls; diagnostics contain metadata, never request content."""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
import httpx

from config import settings

_RETRYABLE_AGY_TERMS = (
    'timeout',
    'timed out',
    'deadline',
    'rate limit',
    'quota',
    'unavailable',
    'temporarily',
    'overloaded',
    'internal',
    'resource_exhausted',
    'connection',
    'reset',
    'eof',
)
_HTTP_STATUS_RE = re.compile(r'\b(408|429|500|502|503|504)\b')
_ALLOWED_AGY_ERROR_CODES = frozenset({
    'agy_missing_result',
    'agy_result_error',
    'agy_invalid_response',
    'agy_nonzero_exit',
})


class ModelCallError(RuntimeError):
    """Safe machine-readable provider failure, without provider response text."""


class _AgyTransportError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        status_code: int | None = None,
        exit_code: int | None = None,
    ):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.exit_code = exit_code


def _is_retryable_agy_error(message: str) -> bool:
    if _HTTP_STATUS_RE.search(message):
        return True
    lowered = message.lower()
    return any(term in lowered for term in _RETRYABLE_AGY_TERMS)


def _extract_http_status(message: str) -> int | None:
    match = _HTTP_STATUS_RE.search(message)
    return int(match.group(1)) if match else None


def _resolve_agy_cli(config) -> str | None:
    configured = (getattr(config, 'agy_cli_path', '') or '').strip()
    if configured:
        path = Path(configured).expanduser()
        if path.is_file():
            return str(path)
        return shutil.which(configured)
    found = shutil.which('agy')
    if found:
        return found
    for name in ('agy.exe', 'agy'):
        candidate = Path.home() / '.gemini' / 'bin' / name
        if candidate.is_file():
            return str(candidate)
    return None


def _usage_from_mapping(record) -> dict[str, int] | None:
    if not isinstance(record, dict):
        return None
    keys = ('input_tokens', 'output_tokens', 'total_tokens')
    values = {key: record.get(key) for key in keys}
    if all(type(value) is int and value >= 0 for value in values.values()):
        return values
    return None


def _extract_result_payload(event) -> dict | None:
    if not isinstance(event, dict):
        return None
    if event.get('event') == 'result' and isinstance(event.get('result'), dict):
        return event['result']
    if 'event' not in event and 'status' in event and ('response' in event or 'error' in event):
        return event
    return None


def _parse_agy_stream(stdout: str) -> tuple[str, dict[str, int] | None]:
    result_payload = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        extracted = _extract_result_payload(event)
        if extracted is not None:
            result_payload = extracted
    if result_payload is None:
        text = stdout.strip()
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            result_payload = _extract_result_payload(parsed)
    if result_payload is None:
        raise _AgyTransportError('agy_missing_result', retryable=False)
    raw_status = result_payload.get('status')
    status = raw_status.strip().upper() if isinstance(raw_status, str) else ''
    if status != 'SUCCESS' or result_payload.get('error'):
        error_text = str(result_payload.get('error') or result_payload.get('message') or status or 'missing_status')
        raise _AgyTransportError(
            'agy_result_error',
            retryable=_is_retryable_agy_error(error_text),
            status_code=_extract_http_status(error_text),
        )
    response = result_payload.get('response')
    if not isinstance(response, str):
        raise _AgyTransportError('agy_invalid_response', retryable=False)
    return response, _usage_from_mapping(result_payload.get('usage'))


def _agy_transport(*, model: str, prompt: str, timeout: float, config) -> tuple[str, dict[str, int] | None]:
    cli = _resolve_agy_cli(config)
    if cli is None:
        raise ModelCallError('llm_unavailable')
    cmd = [
        cli,
        '--model', model,
        '--disable-slash-commands',
        '--print-timeout', f'{max(1, int(timeout))}s',
        '--input-format', 'stream-json',
        '--output-format', 'stream-json',
        '--print', '',
    ]
    payload = json.dumps({'event': 'user', 'message': {'content': prompt}}, ensure_ascii=False) + '\n'
    with tempfile.TemporaryDirectory(prefix='agy-llm-', ignore_cleanup_errors=True) as cwd:
        completed = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=cwd,
            timeout=timeout + 15,
            check=False,
        )
    stdout = completed.stdout or ''
    stderr = completed.stderr or ''
    if completed.returncode != 0:
        try:
            _parse_agy_stream(stdout)
        except _AgyTransportError as error:
            if error.code == 'agy_result_error':
                error.exit_code = completed.returncode
                raise
            error_text = stderr if stderr.strip() else stdout
        else:
            error_text = stderr
        raise _AgyTransportError(
            'agy_nonzero_exit',
            retryable=_is_retryable_agy_error(error_text),
            status_code=_extract_http_status(error_text),
            exit_code=completed.returncode,
        )
    return _parse_agy_stream(stdout)


def _sdk_transport(*, provider, model, prompt, timeout, max_output_tokens, config):
    if provider == 'agy':
        return _agy_transport(model=model, prompt=prompt, timeout=timeout, config=config)
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        with genai.Client(api_key=config.gemini_api_key,
                         http_options=types.HttpOptions(timeout=max(1, int(timeout * 1000)),
                             retry_options=types.HttpRetryOptions(attempts=1))) as client:
            response = client.models.generate_content(model=model, contents=prompt,
                config=types.GenerateContentConfig(max_output_tokens=max_output_tokens))
            return response.text or '', _usage(getattr(response, 'usage_metadata', None), 'prompt_token_count', 'candidates_token_count', 'total_token_count')
    from openai import OpenAI
    with OpenAI(api_key=config.openai_api_key, timeout=timeout, max_retries=0) as client:
        response = client.chat.completions.create(model=model,
            messages=[{'role': 'user', 'content': prompt}], max_completion_tokens=max_output_tokens)
        return response.choices[0].message.content or '', _usage(getattr(response, 'usage', None), 'prompt_tokens', 'completion_tokens', 'total_tokens')


def _usage(record, *names):
    if record is None:
        return None
    values = [getattr(record, name, None) for name in names]
    return dict(zip(('input_tokens', 'output_tokens', 'total_tokens'),
                    [v if isinstance(v, int) and v >= 0 else None for v in values]))


class ModelClient:
    def __init__(self, *, transport=None, clock=time.monotonic, sleep=time.sleep, config=None):
        self.config = config or settings
        self.transport = transport
        self.clock = clock
        self.sleep = sleep

    def generate(self, stage: str, prompt: str, *, max_output_tokens: int = 4096,
                 artifact_dir: Path | None = None) -> str:
        if max_output_tokens <= 0:
            raise ValueError('max_output_tokens must be positive')
        cfg = self.config
        provider_mode = getattr(cfg, 'llm_provider', 'auto')
        if provider_mode == 'agy':
            primary = ('agy', cfg.agy_model)
        elif provider_mode == 'gemini':
            primary = ('gemini', cfg.gemini_model)
        elif provider_mode == 'openai':
            primary = ('openai', cfg.openai_model)
        else:
            primary = ('gemini', cfg.gemini_model) if cfg.gemini_api_key else ('openai', cfg.openai_model)
        models = [primary]
        for value in cfg.llm_fallback_models:
            provider, separator, model = value.partition(':')
            if not separator or provider not in {'agy', 'gemini', 'openai'} or not model:
                raise ValueError('fallback models require agy:model, gemini:model, or openai:model')
            if (provider, model) not in models:
                models.append((provider, model))
        def _provider_available(provider_name: str) -> bool:
            if provider_name == 'agy':
                return _resolve_agy_cli(cfg) is not None
            return bool(getattr(cfg, f'{provider_name}_api_key'))
        started = self.clock()
        deadline = started + cfg.llm_stage_timeout_seconds
        record = {'stage': stage, 'prompt_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
                  'max_output_tokens': max_output_tokens, 'attempts': [], 'status': 'unavailable'}
        try:
            if self.transport is None:
                if provider_mode == 'auto':
                    models = [entry for entry in models if _provider_available(entry[0])]
                    if not models:
                        raise ModelCallError('llm_unavailable')
                elif not _provider_available(primary[0]):
                    raise ModelCallError('llm_unavailable')
            for attempt in range(cfg.llm_max_attempts):
                remaining = deadline - self.clock()
                if remaining <= 0:
                    record['status'] = 'deadline_exhausted'
                    raise ModelCallError('llm_deadline_exhausted')
                provider, model = models[min(attempt, len(models) - 1)]
                if self.transport is None and not _provider_available(provider):
                    record['status'] = 'unavailable'
                    raise ModelCallError('llm_unavailable')
                timeout = min(cfg.llm_request_timeout_seconds, remaining)
                entry = {'provider': provider, 'model': model, 'timeout_seconds': timeout, 'usage': None}
                record['attempts'].append(entry)
                attempt_started = self.clock()
                try:
                    request = dict(provider=provider, model=model, prompt=prompt,
                                   timeout=timeout, max_output_tokens=max_output_tokens)
                    if self.transport:
                        output = self.transport(**request)
                    else:
                        output, entry['usage'] = _sdk_transport(**request, config=cfg)
                except ModelCallError as error:
                    entry['elapsed_seconds'] = self.clock() - attempt_started
                    if str(error) == 'llm_unavailable':
                        record['status'] = 'unavailable'
                    raise
                except Exception as error:
                    entry['elapsed_seconds'] = self.clock() - attempt_started
                    if isinstance(error, _AgyTransportError):
                        entry['http_status'] = error.status_code
                        entry['error_code'] = error.code if error.code in _ALLOWED_AGY_ERROR_CODES else 'agy_error'
                        if type(error.exit_code) is int:
                            entry['exit_code'] = error.exit_code
                        retryable = error.retryable
                    elif isinstance(error, subprocess.TimeoutExpired):
                        entry['http_status'] = None
                        entry['error_code'] = 'timeout_expired'
                        retryable = True
                    elif isinstance(error, (TimeoutError, httpx.TimeoutException)) or type(error).__name__ == 'APITimeoutError':
                        entry['http_status'] = None
                        entry['error_code'] = 'timeout'
                        retryable = True
                    elif isinstance(error, (ConnectionError, httpx.NetworkError)) or type(error).__name__ == 'APIConnectionError':
                        entry['http_status'] = None
                        entry['error_code'] = 'connection_error'
                        retryable = True
                    elif isinstance(error, OSError):
                        entry['http_status'] = None
                        entry['error_code'] = 'os_error'
                        retryable = False
                    else:
                        code = getattr(error, 'status_code', None) or getattr(error, 'code', None)
                        entry['http_status'] = code if type(code) is int else None
                        entry['error_code'] = 'http_error' if entry['http_status'] is not None else 'provider_error'
                        retryable = code in (408, 429) or type(code) is int and 500 <= code < 600
                    record['status'] = 'provider_error'
                    if not retryable:
                        raise ModelCallError('llm_nonretryable_error') from None
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        record['status'] = 'deadline_exhausted'
                        raise ModelCallError('llm_deadline_exhausted') from None
                    if attempt + 1 < cfg.llm_max_attempts:
                        self.sleep(min(2 ** attempt, remaining))
                    continue
                entry['elapsed_seconds'] = self.clock() - attempt_started
                if self.clock() >= deadline:
                    record['status'] = 'deadline_exhausted'
                    raise ModelCallError('llm_deadline_exhausted')
                if not isinstance(output, str) or not output.strip():
                    record['status'] = 'empty_output'
                    raise ModelCallError('llm_empty_output')
                record['status'] = 'success'
                record['output_sha256'] = hashlib.sha256(output.encode()).hexdigest()
                return output
            raise ModelCallError('llm_attempts_exhausted')
        finally:
            record['elapsed_seconds'] = self.clock() - started
            if artifact_dir is not None:
                try:
                    Path(artifact_dir).mkdir(parents=True, exist_ok=True)
                    (Path(artifact_dir) / f'model-call-{uuid.uuid4().hex}.json').write_text(
                        json.dumps(record, indent=2), encoding='utf-8')
                except OSError:
                    raise ModelCallError('llm_capture_write_failed') from None
