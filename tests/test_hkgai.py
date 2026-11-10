import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from multiagent.hkgai import HKGAIClient, ModelError, NoRedirect, load_env


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'HKGAI_API_KEY': 'test-secret'}, clear=True)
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

    def test_timeout_is_bounded_configurable_and_does_not_retry(self):
        self.assertEqual(HKGAIClient().timeout, 45)
        os.environ['HKGAI_TIMEOUT_SECONDS'] = '120'
        client = HKGAIClient()
        with patch.object(client.opener, 'open', side_effect=TimeoutError) as call:
            with self.assertRaises(ModelError):
                client.complete([])
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.kwargs['timeout'], 120)
        for value in ('0', '-1', '301', 'nan', '1.5', 'wrong'):
            os.environ['HKGAI_TIMEOUT_SECONDS'] = value
            with self.subTest(value=value), self.assertRaises(ModelError):
                HKGAIClient()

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
