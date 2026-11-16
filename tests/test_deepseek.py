import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from multiagent.deepseek import DeepSeekClient
from multiagent.hkgai import HKGAIClient, ModelError, RetryableModelError
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ACCEPT, FINISH, FakeExecution, negotiation


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith(('DEEPSEEK_', 'HKGAI_'))}
        environment.update(DEEPSEEK_API_KEY='deepseek-test-key',
                           HKGAI_API_KEY='course-test-key')
        self.environment = patch.dict(os.environ, environment, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_json_mode_sends_schema_without_changing_caller_messages(self):
        client = DeepSeekClient()
        messages = [{'role': 'user', 'content': 'Do the task.'}]
        schema = {'type': 'object', 'properties': {'accept': {'type': 'boolean'}},
                  'required': ['accept'], 'additionalProperties': False}
        reply = io.BytesIO(b'{"choices":[{"message":{"content":"{\\"accept\\":true}"}}]}')
        with patch.object(client.opener, 'open', return_value=reply) as call:
            self.assertEqual(client.complete_structured(messages, schema),
                             '{"accept":true}')
        request = call.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://api.deepseek.com/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer deepseek-test-key')
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertIn(json.dumps(schema), payload['messages'][0]['content'])
        self.assertEqual(payload['messages'][1:], messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(payload['model'], 'deepseek-chat')
        self.assertEqual(payload['max_tokens'], 8192)
        self.assertIn('</\uff5c\uff5cDSML\uff5c\uff5c', payload['stop'])
        self.assertIn('</\uff5cDSML\uff5c', payload['stop'])
        self.assertFalse(payload['stream'])

    def test_output_length_failure_rejects_even_complete_looking_json_without_retry(self):
        client = DeepSeekClient()
        for content in ('{"action":"tool","operation":"create","path":"app.py","content":"pass"}',
                        '{"action":"tool","operation":"create","path":"app.py","lines":["def unfinished'):
            with self.subTest(content=content):
                reply = io.BytesIO(json.dumps({'choices': [{
                    'finish_reason': 'length', 'message': {'content': content}
                }]}).encode())
                with patch.object(client.opener, 'open', return_value=reply) as call:
                    with self.assertRaisesRegex(ModelError, 'finish_reason=length') as caught:
                        client.complete_structured([])
                self.assertIn('DeepSeek', str(caught.exception))
                self.assertNotIn(content, str(caught.exception))
                self.assertEqual(call.call_count, 1)

    def test_server_stop_preserves_complete_source_and_still_requires_strict_local_validation(self):
        suffix = '</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n</\uff5c\uff5cDSML\uff5c\uff5c calls>'
        cases = [
            ('print("stop-aware source")\n' * 450, suffix, 'succeeded'),
            ('print("literal </\uff5c\uff5cDSML\uff5c\uff5c tag")', suffix, 'failed'),
            ('print(1)', '{"pretend":"tool result"}' + suffix, 'failed'),
        ]
        for source, trailing, expected in cases:
            with self.subTest(expected=expected, trailing=trailing), tempfile.TemporaryDirectory() as folder:
                action = dict(action='tool', operation='create', path='app.py', content=source)
                raw = json.dumps(action, ensure_ascii=False) + trailing
                replies = iter([
                    {'delegation_quote': None, 'required_text': [], 'numeric_presentation': None},
                    *negotiation(), ACCEPT, raw,
                    FINISH if expected == 'succeeded' else raw,
                ])
                client = DeepSeekClient()

                def stopped_response(request, timeout):
                    payload = json.loads(request.data)
                    self.assertIn('</\uff5c\uff5cDSML\uff5c\uff5c', payload['stop'])
                    value = next(replies)
                    text = value if isinstance(value, str) else json.dumps(value)
                    boundaries = [text.index(stop) for stop in payload['stop'] if stop in text]
                    if boundaries:
                        text = text[:min(boundaries)]
                    return io.BytesIO(json.dumps({'choices': [{
                        'finish_reason': 'stop', 'message': {'content': text}
                    }]}).encode())

                runner = Orchestrator(client, SQLiteRunLog(Path(folder) / 'runs.sqlite3'), FakeExecution)
                with patch.object(client.opener, 'open', side_effect=stopped_response) as call:
                    turn = runner.run('Build one complete source file.')
                self.assertEqual(turn.status, expected, turn.results)
                self.assertEqual(runner.execution.calls,
                                 [('analyst', 'create', 'app.py', source)]
                                 if expected == 'succeeded' else [])
                self.assertEqual(call.call_count, 8)

    def test_credentials_model_and_timeout_are_independent(self):
        os.environ.update(HKGAI_TIMEOUT_SECONDS='77', HKGAI_MODEL='course-model',
                          DEEPSEEK_TIMEOUT_SECONDS='90', DEEPSEEK_MODEL='chosen-model')
        self.assertEqual((DeepSeekClient().model, DeepSeekClient().timeout),
                         ('chosen-model', 90))
        self.assertEqual((HKGAIClient().model, HKGAIClient().timeout), ('course-model', 77))
        del os.environ['DEEPSEEK_API_KEY']
        with self.assertRaisesRegex(ModelError, 'DEEPSEEK_API_KEY'):
            DeepSeekClient()

    def test_invalid_configuration_is_rejected(self):
        for value in ('0', '301', 'bad', '1.5'):
            with self.subTest(timeout=value), patch.dict(
                    os.environ, {'DEEPSEEK_TIMEOUT_SECONDS': value}):
                with self.assertRaisesRegex(ModelError, 'DEEPSEEK_TIMEOUT_SECONDS'):
                    DeepSeekClient()
        with patch.dict(os.environ, {'DEEPSEEK_MODEL': ' '}):
            with self.assertRaisesRegex(ModelError, 'DEEPSEEK_MODEL'):
                DeepSeekClient()

    def test_errors_are_labeled_sanitized_and_not_retried(self):
        client = DeepSeekClient()
        errors = [
            (TimeoutError('private-detail'), ModelError, 'DEEPSEEK_TIMEOUT_SECONDS'),
            (HTTPError(client.url, 504, 'private-detail', {},
                       io.BytesIO(b'{"error":{"message":"private-detail"}}')),
             RetryableModelError, 'DeepSeek HTTP 504'),
        ]
        for error, kind, expected in errors:
            with self.subTest(error=type(error).__name__), \
                    patch.object(client.opener, 'open', side_effect=error) as call:
                with self.assertRaises(kind) as caught:
                    client.complete([])
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('private-detail', str(caught.exception))
                self.assertNotIn('deepseek-test-key', str(caught.exception))
                self.assertEqual(call.call_count, 1)
        for content in ('', '   '):
            reply = io.BytesIO(json.dumps(
                {'choices': [{'message': {'content': content}}]}).encode())
            with patch.object(client.opener, 'open', return_value=reply):
                with self.assertRaisesRegex(ModelError, 'DeepSeek'):
                    client.complete_structured([])

    def test_requirement_extraction_still_uses_local_strict_validation(self):
        client = DeepSeekClient()
        for response in ('{"unexpected": true}',
                         '{"delegation_quote": "invented quote", "required_text": [],'
                         '"numeric_presentation": null}'):
            with self.subTest(response=response), \
                    patch.object(client, '_complete', return_value=response):
                with self.assertRaises(ValueError):
                    client.extract_task_requirements('Actual user goal.')


if __name__ == '__main__':
    unittest.main()
