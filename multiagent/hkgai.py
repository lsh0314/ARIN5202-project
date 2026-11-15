"""Small HKGAI HTTP adapter; no third-party SDK or alternate provider."""
import json
import os
import ssl
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler


class ModelError(Exception):
    pass


class TransientModelError(ModelError):
    """Sanitized retryable transport failure; the orchestrator owns retry budgets."""


def load_env(path=Path('.env')):
    """Read simple KEY=value entries, without shell expansion; environment wins."""
    try:
        if not path.is_file():
            return
        text = path.read_text(encoding='utf-8-sig')
    except UnicodeError:
        raise ModelError('本机配置文件编码无效，请保存为 UTF-8 后重试。') from None
    except OSError:
        raise ModelError('本机配置文件读取失败，请检查文件路径及读取权限。') from None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        os.environ.setdefault(key.strip(), value.strip().strip('\"\''))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HKGAIClient:
    def __init__(self):
        self.key = os.environ.get('HKGAI_API_KEY', '').strip()
        try:
            self.timeout = int(os.environ.get('HKGAI_TIMEOUT_SECONDS', '45'))
        except ValueError:
            raise ModelError('HKGAI_TIMEOUT_SECONDS 必须是 1 到 300 的整数秒。') from None
        if not 1 <= self.timeout <= 300:
            raise ModelError('HKGAI_TIMEOUT_SECONDS 必须是 1 到 300 的整数秒。')
        self.model = os.environ.get('HKGAI_MODEL', 't2_hkgai-v3_fp8_1m_e7')
        base = os.environ.get('HKGAI_BASE_URL', 'https://api1.hkgai.net').rstrip('/')
        parsed = urlparse(base)
        try:
            port = parsed.port
        except ValueError:
            raise ModelError('课程 API 地址的端口无效。') from None
        if (parsed.scheme != 'https' or parsed.hostname != 'api1.hkgai.net'
                or port not in (None, 443) or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise ModelError('本阶段仅允许老师指定的 HTTPS 地址 api1.hkgai.net。')
        path = os.environ.get('HKGAI_CHAT_PATH', '/v1/chat/completions')
        if not path.startswith('/') or path.startswith('//') or '?' in path or '#' in path:
            raise ModelError('HKGAI_CHAT_PATH 必须是以 / 开头的接口路径。')
        self.url = base + path
        if not self.key:
            raise ModelError('缺少 HKGAI_API_KEY，请配置环境变量或本机 .env。')
        self.opener = build_opener(NoRedirect())

    def extract_task_requirements(self, goal):
        from .task_requirements import PROMPT, TaskRequirements, parse_response
        raw = self.complete_structured([
            {'role': 'system', 'content': PROMPT},
            {'role': 'user', 'content': goal},
        ], schema=TaskRequirements.model_json_schema())
        return parse_response(raw, goal)

    def complete(self, messages):
        return self._complete(messages)

    def complete_structured(self, messages, schema=None):
        # Stop before simulated tool/system turns; actual results only come from our runner.
        response_format = ({'type': 'json_schema', 'json_schema': {
            'name': 'phase_response', 'strict': True, 'schema': schema}}
            if schema is not None else {'type': 'json_object'})
        return self._complete(messages, response_format=response_format,
                              stop=['<system>', '</system>', '<｜DSML｜', '</｜DSML｜'])

    def _complete(self, messages, **options):
        body = json.dumps(dict(model=self.model, messages=messages, stream=False, **options)).encode('utf-8')
        request = Request(self.url, data=body, headers={
            'Authorization': 'Bearer ' + self.key,
            'Content-Type': 'application/json',
        }, method='POST')
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                data = json.load(response)
            content = data['choices'][0]['message']['content']
            if not isinstance(content, str) or not content.strip():
                raise ValueError('empty response')
            return content
        except HTTPError as exc:
            code = self._safe_error_code(exc)
            detail = ' (%s)' % code if code else ''
            if exc.code in (401, 403):
                advice = '凭据被拒；核对密钥是否有效，以及地址和密钥是否配套。'
            elif code == 'model_not_found':
                advice = '此模型 ID 不在当前网关可用目录中。'
            elif code == 'do_request_failed':
                advice = '模型服务暂时不可用；稍后重试或联系服务方。'
            elif exc.code == 404:
                advice = '接口或模型未找到；核对请求路径及当前可用模型 ID。'
            elif exc.code == 429:
                advice = '请求受限或额度不足；检查服务方限流信息。'
            else:
                advice = '请核对接口、授权或服务状态。'
            error_type = TransientModelError if exc.code in (502, 503, 504) else ModelError
            raise error_type('HKGAI HTTP %s%s；%s' % (exc.code, detail, advice)) from None
        except (OSError, HTTPException) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            error_type = (ModelError if isinstance(reason, ssl.SSLError)
                          else TransientModelError)
            raise error_type('HKGAI 网络连接失败、超时或响应传输中断。') from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelError('HKGAI 响应格式异常或回答为空。') from None

    @staticmethod
    def _safe_error_code(error):
        allowed_codes = {
            'model_not_found', 'do_request_failed', 'invalid_api_key',
            'authentication_error', 'permission_denied', 'invalid_request_error',
        }
        try:
            payload = json.loads(error.read(4096))
            code = payload.get('error', {}).get('code')
        except (AttributeError, OSError, HTTPException, ValueError, TypeError):
            return None
        if isinstance(code, str) and code in allowed_codes:
            return code
        return None
