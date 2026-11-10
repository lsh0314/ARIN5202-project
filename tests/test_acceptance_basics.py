import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from multiagent.chat import ChatSession, TaskResult, Turn
from scripts import verify_live, verify_sandbox


class AcceptanceChecks(unittest.TestCase):
    def test_live_acceptance_detects_private_history_leak(self):
        class LeakySession(ChatSession):
            def send(self, text, target=None):
                if target is None:
                    self._history['group'] = self._history['private:analyst']
                return super().send(text, target)

        with patch.object(verify_live, 'load_env'), \
                patch.object(verify_live, 'HKGAIClient') as provider, \
                patch.object(verify_live, 'ChatSession', LeakySession), \
                redirect_stdout(io.StringIO()) as output:
            provider.return_value.complete.return_value = 'fixture reply'
            with self.assertRaisesRegex(AssertionError, 'Private input leaked'):
                verify_live.main()
        self.assertNotIn('PASS:', output.getvalue())

    def test_live_acceptance_accepts_correct_routing(self):
        with patch.object(verify_live, 'load_env'), \
                patch.object(verify_live, 'HKGAIClient') as provider, \
                redirect_stdout(io.StringIO()) as output:
            provider.return_value.complete.return_value = 'fixture reply'
            self.assertEqual(verify_live.main(), 0)
        self.assertIn('PASS:', output.getvalue())

    def test_sandbox_acceptance_rejects_failed_or_incomplete_results(self):
        result = TaskResult('child', 'root', 'analyst', ('analyst',),
                            'private:analyst', 'succeeded', 'fixture')
        cases = (
            Turn('root', ('analyst',), 'private:analyst', 'failed', (result,)),
            Turn('wrong-parent', ('analyst',), 'private:analyst', 'succeeded', (result,)),
            Turn('root', ('analyst',), 'private:analyst', 'succeeded', ()),
            Turn('root', ('analyst',), 'private:analyst', 'succeeded',
                 (replace(result, status='failed'),)),
            Turn('root', ('analyst',), 'private:analyst', 'succeeded',
                 (replace(result, role_id='reviewer'),)),
            Turn('root', ('analyst',), 'private:analyst', 'succeeded',
                 (replace(result, task_id='root'),)),
            Turn('root', ('analyst',), 'private:analyst', 'succeeded',
                 (replace(result, recipients=('reviewer',)),)),
        )
        for turn in cases:
            with self.subTest(turn=turn), redirect_stdout(io.StringIO()):
                with self.assertRaises(AssertionError):
                    verify_sandbox.check(turn)

    def test_sandbox_acceptance_accepts_matching_success(self):
        result = TaskResult('child', 'root', 'analyst', ('analyst',),
                            'private:analyst', 'succeeded', 'fixture')
        turn = Turn('root', ('analyst',), 'private:analyst', 'succeeded', (result,))
        with redirect_stdout(io.StringIO()):
            verify_sandbox.check(turn)


class OptimizedAcceptanceTests(unittest.TestCase):
    def test_acceptance_checks_cannot_be_disabled_by_optimized_python(self):
        root = Path(__file__).resolve().parents[1]
        code = (
            'import sys, unittest\n'
            'sys.path.insert(0, "tests")\n'
            'from test_acceptance_basics import AcceptanceChecks\n'
            'suite = unittest.defaultTestLoader.loadTestsFromTestCase(AcceptanceChecks)\n'
            'result = unittest.TextTestRunner().run(suite)\n'
            'sys.exit(not result.wasSuccessful())\n'
        )
        result = subprocess.run([sys.executable, '-O', '-B', '-c', code],
                                cwd=root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
