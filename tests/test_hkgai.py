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
        self.assertEqual(payload['stop'], ['<system>', '</system>', '<tool>', '</tool>'])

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
