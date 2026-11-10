"""Small HKGAI HTTP adapter; no third-party SDK or alternate provider."""
import json
import os
import socket
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler


class ModelError(Exception):
    pass


def load_env(path=Path('.env')):
    """Read simple KEY=value entries, without shell expansion; environment wins."""
    if not path.is_file():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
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
        if parsed.scheme != 'https' or parsed.hostname != 'api1.hkgai.net' or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError('本阶段仅允许老师指定的 HTTPS 地址 api1.hkgai.net。')
        path = os.environ.get('HKGAI_CHAT_PATH', '/v1/chat/completions')
        if not path.startswith('/') or path.startswith('//') or '?' in path or '#' in path:
            raise ModelError('HKGAI_CHAT_PATH 必须是以 / 开头的接口路径。')
        self.url = base + path
        if not self.key:
            raise ModelError('缺少 HKGAI_API_KEY，请配置环境变量或本机 .env。')
        self.opener = build_opener(NoRedirect())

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
            # Do not print server bodies: they may echo credentials or input.
            raise ModelError('HKGAI HTTP %s；请核对接口、授权或服务状态。' % exc.code) from None
        except (URLError, TimeoutError, socket.timeout):
            raise ModelError('HKGAI 网络连接失败或超时；未自动重试。') from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelError('HKGAI 响应格式异常或回答为空。') from None
