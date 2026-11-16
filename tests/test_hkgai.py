import io
import json
import os
import ssl
import tempfile
import unittest
from http.client import BadStatusLine, IncompleteRead, RemoteDisconnected
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from multiagent.chat import ChatSession
from multiagent.hkgai import (
    HKGAIClient, ModelError, NoRedirect, RetryableModelError, load_env,
)


def isolated_environment(**values):
    # Isolate application configuration, not OS variables required by Windows TLS.
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith('HKGAI_')}
    environment.update(values)
    return patch.dict(os.environ, environment, clear=True)


class AdapterTests(unittest.TestCase):
    def test_integration_keeps_course_host_and_standard_https_port_only(self):
        for base in ('https://studio-api.hkchat.app/models', 'https://api1.hkgai.net:8443',
                     'https://api1.hkgai.net:invalid'):
            with self.subTest(base=base), patch.dict(os.environ, {'HKGAI_BASE_URL': base}):
                with self.assertRaises(ModelError):
                    HKGAIClient()
        with patch.dict(os.environ, {'HKGAI_BASE_URL': 'https://api1.hkgai.net:443'}):
            self.assertEqual(HKGAIClient().url, 'https://api1.hkgai.net:443/v1/chat/completions')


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
            if status not in (502, 503, 504):
                self.assertIs(type(caught.exception), ModelError)


    def test_gateway_timeouts_are_marked_for_opt_in_retry(self):
        client = HKGAIClient()
        for status in (502, 503, 504):
            error = HTTPError(client.url, status, 'failed', {}, io.BytesIO(b'{}'))
            with self.subTest(status=status), \
                    patch.object(client.opener, 'open', side_effect=error):
                with self.assertRaises(RetryableModelError) as caught:
                    client.complete([])
            self.assertEqual(caught.exception.status_code, status)
            self.assertIn('HKGAI HTTP %s' % status, str(caught.exception))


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


    def test_utf8_bom_configuration_loads_first_key_and_environment_still_wins(self):
        for configured in (False, True):
            with self.subTest(environment_key=configured), \
                    isolated_environment(), \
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


    def setUp(self):
        self.env = isolated_environment(HKGAI_API_KEY='test-secret')
        self.env.start()
        self.addCleanup(self.env.stop)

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
        self.assertNotIn('response_format', json.loads(request.data))

    def test_truncated_generation_is_not_reported_as_a_complete_answer(self):
        client = HKGAIClient()
        reply = io.BytesIO(json.dumps({'choices': [{
            'finish_reason': 'length', 'message': {'content': 'partial private answer'}
        }]}).encode())
        with patch.object(client.opener, 'open', return_value=reply) as call:
            with self.assertRaisesRegex(ModelError, 'finish_reason=length') as caught:
                client.complete([])
        self.assertIn('HKGAI', str(caught.exception))
        self.assertNotIn('partial private answer', str(caught.exception))
        self.assertEqual(call.call_count, 1)

    def test_timeout_is_bounded_configurable_and_does_not_retry(self):
        self.assertEqual(HKGAIClient().timeout, 45)
        os.environ['HKGAI_TIMEOUT_SECONDS'] = '120'
        client = HKGAIClient()
        with patch.object(client.opener, 'open', side_effect=TimeoutError) as call:
            with self.assertRaises(ModelError) as caught:
                client.complete([])
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.kwargs['timeout'], 120)
            self.assertIn('120 秒超时', str(caught.exception))
            self.assertIn('HKGAI_TIMEOUT_SECONDS', str(caught.exception))
        for value in ('0', '-1', '301', 'nan', '1.5', 'wrong'):
            os.environ['HKGAI_TIMEOUT_SECONDS'] = value
            with self.subTest(value=value), self.assertRaises(ModelError):
                HKGAIClient()

    def test_tls_eof_is_reported_without_details_or_retry(self):
        client = HKGAIClient()
        errors = (ssl.SSLEOFError('test-secret'), URLError(ssl.SSLEOFError('test-secret')))
        for error in errors:
            with self.subTest(error=type(error).__name__), \
                    patch.object(client.opener, 'open', side_effect=error) as call:
                with self.assertRaises(ModelError) as caught:
                    client.complete([])
                self.assertIn('TLS', str(caught.exception))
                self.assertIn('未自动重试', str(caught.exception))
                self.assertNotIn('test-secret', str(caught.exception))
                self.assertEqual(call.call_count, 1)
        with io.BytesIO() as response, \
                patch.object(response, 'read', side_effect=ssl.SSLEOFError('test-secret')), \
                patch.object(client.opener, 'open', return_value=response) as call:
            with self.assertRaises(ModelError) as caught:
                client.complete([])
            self.assertIn('TLS', str(caught.exception))
            self.assertNotIn('test-secret', str(caught.exception))
            self.assertEqual(call.call_count, 1)

    def test_connection_reset_is_reported_without_sensitive_details_or_retry(self):
        client = HKGAIClient()
        errors = (ConnectionResetError('test-secret'),
              URLError(ConnectionResetError('test-secret')))
        for error in errors:
            with self.subTest(error=type(error).__name__), \
                    patch.object(client.opener, 'open', side_effect=error) as call:
                with self.assertRaises(ModelError) as caught:
                    client.complete([])
                self.assertIn('响应完成前中断', str(caught.exception))
                self.assertIn('未自动重试', str(caught.exception))
                self.assertNotIn('test-secret', str(caught.exception))
                self.assertEqual(call.call_count, 1)

    def test_errors_never_expose_response_body_or_key(self):
        client = HKGAIClient()
        errors = [HTTPError(client.url, 401, 'test-secret', {}, None), URLError('test-secret')]
        for error in errors:
            with patch.object(client.opener, 'open', side_effect=error):
                with self.assertRaises(ModelError) as caught:
                    client.complete([])
                self.assertNotIn('test-secret', str(caught.exception))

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
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertEqual(payload['stop'], ['<system>', '</system>', '<｜DSML｜', '</｜DSML｜'])

    def test_structured_schema_is_sent_without_silent_downgrade(self):
        client = HKGAIClient()
        schema = {'type': 'object', 'properties': {'accept': {'type': 'boolean'}},
                  'required': ['accept'], 'additionalProperties': False}
        reply = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
        with patch.object(client.opener, 'open', return_value=reply) as call:
            client.complete_structured([], schema=schema)
        payload = json.loads(call.call_args.args[0].data)
        self.assertEqual(payload['response_format'], {'type': 'json_schema', 'json_schema': {
            'name': 'phase_response', 'strict': True, 'schema': schema}})
        with patch.object(client.opener, 'open', side_effect=HTTPError(client.url, 400, 'bad schema', {}, None)) as call:
            with self.assertRaises(ModelError):
                client.complete_structured([], schema=schema)
            self.assertEqual(call.call_count, 1)

    def test_reject_other_provider_and_redirect(self):
        os.environ['HKGAI_BASE_URL'] = 'https://example.com'
        with self.assertRaises(ModelError):
            HKGAIClient()
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.com'))

    def test_environment_overrides_file_without_shell_expansion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('HKGAI_API_KEY=file-key\nHKGAI_MODEL="demo"\nLITERAL=$(echo hi)\n')
            load_env(path)
        self.assertEqual(os.environ['HKGAI_API_KEY'], 'test-secret')
        self.assertEqual(os.environ['HKGAI_MODEL'], 'demo')
        self.assertEqual(os.environ['LITERAL'], '$(echo hi)')


if __name__ == '__main__':
    unittest.main()
