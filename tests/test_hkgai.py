import io
import json
import os
import tempfile
import unittest
from http.client import BadStatusLine, IncompleteRead, RemoteDisconnected
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from multiagent.hkgai import HKGAIClient, ModelError, NoRedirect, load_env
from multiagent.chat import ChatSession


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'HKGAI_API_KEY': 'test-secret'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_transport_failures_do_not_abort_the_other_group_recipient(self):
        errors = (ConnectionResetError('test-secret'),
                  RemoteDisconnected('test-secret'),
                  BadStatusLine('test-secret'),
                  IncompleteRead(b'test-secret', 100))
        for error in errors:
            for during_read in (False, True):
                with self.subTest(error=type(error).__name__, during_read=during_read):
                    client = HKGAIClient()
                    reply = io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
                    if during_read:
                        broken = io.BytesIO()
                        patch_read = patch.object(broken, 'read', side_effect=error)
                        patch_read.start()
                        self.addCleanup(patch_read.stop)
                        first = broken
                    else:
                        first = error
                    with patch.object(client.opener, 'open',
                                      side_effect=[first, reply]) as call:
                        turn = ChatSession(client).send('hello')
                    self.assertEqual(call.call_count, 2)
                    self.assertEqual(turn.status, 'failed')
                    self.assertEqual([r.status for r in turn.results],
                                     ['failed', 'succeeded'])
                    self.assertNotIn('test-secret', turn.results[0].content)
                    self.assertEqual(turn.results[1].content, 'ok')

    def test_truncated_error_body_preserves_http_status_without_leaking_bytes(self):
        client = HKGAIClient()
        error = HTTPError(client.url, 401, 'test-secret', {}, io.BytesIO())
        with patch.object(error, 'read', side_effect=IncompleteRead(b'test-secret', 100)), \
                patch.object(client.opener, 'open', side_effect=error):
            with self.assertRaises(ModelError) as caught:
                client.complete([])
        self.assertIn('HTTP 401', str(caught.exception))
        self.assertNotIn('test-secret', str(caught.exception))

    def test_request_contract(self):
        client = HKGAIClient()
        reply = io.BytesIO(json.dumps({'choices': [{'message': {'content': '你好'}}]}).encode())
        with patch.object(client.opener, 'open', return_value=reply) as call:
            self.assertEqual(client.complete([{'role': 'user', 'content': '你好'}]), '你好')
        request = call.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api1.hkgai.net/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-secret')
        self.assertEqual(json.loads(request.data)['model'], 't2_hkgai-v3_fp8_1m_e7')
        self.assertFalse(json.loads(request.data)['stream'])

    def test_errors_never_expose_response_body_or_key(self):
        client = HKGAIClient()
        error = HTTPError(client.url, 401, 'test-secret', {},
                          io.BytesIO(b'{"error":{"code":"invalid_api_key","message":"test-secret"}}'))
        with patch.object(client.opener, 'open', side_effect=error):
            with self.assertRaises(ModelError) as caught:
                client.complete([])
        self.assertIn('invalid_api_key', str(caught.exception))
        self.assertNotIn('test-secret', str(caught.exception))
        with patch.object(client.opener, 'open', side_effect=URLError('test-secret')):
            with self.assertRaises(ModelError) as caught:
                client.complete([])
        self.assertNotIn('test-secret', str(caught.exception))

    def test_sanitized_gateway_codes_distinguish_auth_model_and_outage(self):
        client = HKGAIClient()
        cases = (
            (401, 'invalid_api_key', '凭据被拒'),
            (404, 'model_not_found', '模型 ID 不在'),
            (500, 'do_request_failed', '暂时不可用'),
        )
        for status, code, advice in cases:
            error = HTTPError(client.url, status, 'failed', {},
                              io.BytesIO(json.dumps({
                                  'error': {'code': code, 'message': 'sensitive body'}
                              }).encode()))
            with self.subTest(status=status), patch.object(client.opener, 'open', side_effect=error):
                with self.assertRaises(ModelError) as caught:
                    client.complete([])
            self.assertIn(code, str(caught.exception))
            self.assertIn(advice, str(caught.exception))
            self.assertNotIn('sensitive body', str(caught.exception))
            self.assertNotIn('test-secret', str(caught.exception))

    def test_unknown_error_code_and_response_body_are_not_exposed(self):
        client = HKGAIClient()
        error = HTTPError(client.url, 404, 'failed', {},
                          io.BytesIO(b'{"error":{"code":"account-secret","message":"raw-secret"}}'))
        with patch.object(client.opener, 'open', side_effect=error):
            with self.assertRaises(ModelError) as caught:
                client.complete([])
        self.assertIn('HTTP 404', str(caught.exception))
        self.assertNotIn('account-secret', str(caught.exception))
        self.assertNotIn('raw-secret', str(caught.exception))


    def test_malformed_response(self):
        client = HKGAIClient()
        for payload in (b'{}', b'not json', b'{"choices": []}'):
            with patch.object(client.opener, 'open', return_value=io.BytesIO(payload)):
                with self.assertRaises(ModelError):
                    client.complete([])

    def test_structured_calls_stop_before_simulated_tool_turns(self):
        client = HKGAIClient()
        reply = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
        with patch.object(client.opener, 'open', return_value=reply) as call:
            self.assertEqual(client.complete_structured([]), '{}')
        payload = json.loads(call.call_args.args[0].data)
        self.assertEqual(payload['stop'], ['<system>', '</system>', '<tool>', '</tool>'])

    def test_allow_only_documented_hkgai_https_hosts_and_reject_redirect(self):
        for base_url in ('https://example.com', 'https://api1.hkgai.net:8443',
                         'https://api1.hkgai.net:invalid'):
            os.environ['HKGAI_BASE_URL'] = base_url
            with self.subTest(base_url=base_url), self.assertRaises(ModelError):
                HKGAIClient()
        os.environ['HKGAI_BASE_URL'] = 'https://api1.hkgai.net:443'
        self.assertEqual(HKGAIClient().url, 'https://api1.hkgai.net:443/v1/chat/completions')
        os.environ['HKGAI_BASE_URL'] = 'https://studio-api.hkchat.app/models'
        os.environ['HKGAI_CHAT_PATH'] = '/v1/chat/completions'
        client = HKGAIClient()
        self.assertEqual(client.url,
                         'https://studio-api.hkchat.app/models/v1/chat/completions')
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.com'))

    def test_environment_overrides_file_without_shell_expansion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('HKGAI_API_KEY=file-key\nHKGAI_MODEL="demo"\nLITERAL=$(echo hi)\n')
            load_env(path)
        self.assertEqual(os.environ['HKGAI_API_KEY'], 'test-secret')
        self.assertEqual(os.environ['HKGAI_MODEL'], 'demo')
        self.assertEqual(os.environ['LITERAL'], '$(echo hi)')

    def test_utf8_bom_configuration_loads_first_key_and_environment_still_wins(self):
        for configured in (False, True):
            with self.subTest(environment_key=configured), \
                    patch.dict(os.environ, {}, clear=True), \
                    tempfile.TemporaryDirectory() as directory:
                if configured:
                    os.environ['HKGAI_API_KEY'] = 'environment-key'
                path = Path(directory) / '.env'
                path.write_text('HKGAI_API_KEY=file-key\nHKGAI_MODEL=demo\n',
                                encoding='utf-8-sig')
                load_env(path)
                self.assertEqual(HKGAIClient().key,
                                 'environment-key' if configured else 'file-key')
                self.assertNotIn('\ufeffHKGAI_API_KEY', os.environ)

    def test_configuration_read_errors_are_reported_without_raw_details(self):
        errors = (PermissionError('sensitive-path-or-value'),
                  UnicodeDecodeError('utf-8', b'sensitive-value\xff', 15, 16,
                                     'invalid byte'))
        for error in errors:
            with self.subTest(error=type(error).__name__), \
                    patch.object(Path, 'is_file', return_value=True), \
                    patch.object(Path, 'read_text', side_effect=error):
                with self.assertRaises(ModelError) as caught:
                    load_env()
                self.assertIn('配置', str(caught.exception))
                self.assertNotIn('sensitive', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
