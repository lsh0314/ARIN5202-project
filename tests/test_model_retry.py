"""Transport retries spend the existing request budget without replaying tools."""
import io
import tempfile
import ssl
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from multiagent.hkgai import HKGAIClient, ModelError, TransientModelError
from multiagent.orchestrator import Orchestrator, ProtocolError
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ScriptedClient, FakeExecution, negotiation, ACCEPT, FINISH
from test_hkgai import isolated_environment


class RetryTests(unittest.TestCase):
    def runner(self, client=None, **kwargs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Orchestrator(client, SQLiteRunLog(Path(directory.name) / 'runs.db'),
                            execution_factory=FakeExecution, **kwargs)

    @patch('time.sleep')
    def test_retries_same_request_after_tool_without_replaying_tool(self, sleep):
        client = ScriptedClient(negotiation() + [ACCEPT,
            dict(action='tool', operation='create', path='x.txt', content='hello'), FINISH])
        original = client.complete
        requests = []
        def complete(messages):
            requests.append(messages)
            if len(requests) in (7, 8):
                raise TransientModelError('reset')
            return original(messages)
        client.complete = complete
        runner = self.runner(client)
        turn = runner.run('Write a text file')
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(runner.steps, 9)
        self.assertEqual(requests[6:], [requests[6]] * 3)
        self.assertEqual(len(FakeExecution.instances[-1].calls), 1)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    @patch('time.sleep')
    def test_exhaustion_and_budget_count_every_attempt(self, sleep):
        for budget, expected in ((1, 1), (2, 2), (10, 3)):
            runner = self.runner(max_steps=budget)
            call = Mock(side_effect=TransientModelError('reset'))
            with self.assertRaises(TransientModelError):
                runner._model_call(call, 'root', 'analyst')
            self.assertEqual(call.call_count, expected)
            self.assertEqual(runner.steps, expected)

    @patch('time.sleep')
    def test_deadline_checked_before_retry(self, sleep):
        runner = self.runner()
        runner._check_time_budget = Mock(side_effect=[None, None, ProtocolError('deadline')])
        call = Mock(side_effect=TransientModelError('reset'))
        with self.assertRaises(ProtocolError):
            runner._model_call(call, 'root', 'analyst')
        self.assertEqual(call.call_count, 1)

    @patch('time.sleep')
    def test_requirement_extraction_uses_same_budget(self, sleep):
        client = Mock()
        client.extract_task_requirements.side_effect = TransientModelError('reset')
        runner = self.runner(client, max_steps=2)
        self.assertEqual(runner.run('goal').status, 'failed')
        self.assertEqual(client.extract_task_requirements.call_count, 2)
        self.assertEqual(runner.state['steps'], 2)

    def test_permanent_error_never_retried(self):
        call = Mock(side_effect=ModelError('HTTP 401'))
        with self.assertRaises(ModelError):
            self.runner()._model_call(call, 'root', 'analyst')
        self.assertEqual(call.call_count, 1)

    def test_transport_classification_and_no_secret_leak(self):
        with isolated_environment(HKGAI_API_KEY='secret'):
            client = HKGAIClient()
        for status in (400, 401, 403, 429, 502, 503, 504):
            error = HTTPError(client.url, status, 'secret', {}, io.BytesIO())
            with patch.object(client.opener, 'open', side_effect=error):
                with self.assertRaises(ModelError) as caught:
                    client.complete([])
            self.assertEqual(isinstance(caught.exception, TransientModelError), status in (502, 503, 504))
            self.assertNotIn('secret', str(caught.exception))
            error.close()

    def test_certificate_failure_is_permanent(self):
        with isolated_environment(HKGAI_API_KEY='secret'):
            client = HKGAIClient()
        with patch.object(client.opener, 'open', side_effect=URLError(ssl.SSLCertVerificationError('secret'))):
            with self.assertRaises(ModelError) as caught:
                client.complete([])
        self.assertNotIsInstance(caught.exception, TransientModelError)
