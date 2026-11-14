"""Negative controls for B acceptance: fail closed on wrong evidence."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multiagent.chat import TaskResult, Turn
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
from scripts.verify_phase4_b import validate_turn, no_resources, run


class Phase4BTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = SQLiteRunLog(Path(self.temp.name) / 'runs.sqlite3')
        self.log.start('root', None, 'orchestrator', kind='root')
        self.log.start('child', 'root', 'analyst', kind='tool')
        self.log.finish('child', 'failed', 'Execution exited with code 1')
        self.log.finish('root', 'failed', 'expected')
        result = TaskResult('child', 'root', 'analyst', ('analyst',), 'private:analyst',
                            'failed', 'Symlink paths are forbidden', '')
        self.turn = Turn('root', ('analyst',), 'private:analyst', 'failed', (result,))

    def validate(self, turn):
        return validate_turn(turn, self.log, 'analyst', 'failed',
                             error='Symlink paths are forbidden', kind='tool')

    def test_expected_rejection(self):
        self.validate(self.turn)

    def test_unrelated_failure_cannot_pass(self):
        for content in ('FileNotFoundError', 'Docker unavailable', 'exit_code=0'):
            with self.subTest(content=content), self.assertRaises(AssertionError):
                self.validate(replace(self.turn, results=(replace(self.turn.results[0], content=content),)))

    def test_wrong_identity_or_success_cannot_pass(self):
        for changes in ({'role_id': 'reviewer'}, {'parent_task_id': 'wrong'}, {'status': 'succeeded'},
                        {'recipients': ('reviewer',)}, {'channel': 'group'}):
            with self.subTest(changes=changes), self.assertRaises(AssertionError):
                self.validate(replace(self.turn, results=(replace(self.turn.results[0], **changes),)))

    def test_wrong_persisted_status_cannot_pass(self):
        original = self.log.get
        with patch.object(self.log, 'get', side_effect=lambda key: replace(original(key), status='succeeded') if key == 'child' else original(key)):
            with self.assertRaises(AssertionError):
                self.validate(self.turn)

    def test_missing_or_wrong_stdout_cannot_pass(self):
        with self.assertRaises(AssertionError):
            validate_turn(self.turn, self.log, 'analyst', 'failed', stdout='EXPECTED', kind='tool')

    def test_traversal_never_starts_docker(self):
        session = ExecutionSession()
        with patch.object(session, '_docker') as mocked:
            for path in ('../x', 'a/../../x', '/etc/hostname', './x', 'a//x'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    session.call_tool('analyst', 'read', path)
            mocked.assert_not_called()

    def test_remaining_containers_and_volumes_fail(self):
        for outputs in (['arin-test-child\n'], ['', 'arin-test-analyst\n']):
            with patch('scripts.verify_phase4_b.docker', side_effect=outputs), self.assertRaises(AssertionError):
                no_resources('arin-test', volumes=True)

    def test_other_sessions_are_not_cleanup_targets(self):
        with patch('scripts.verify_phase4_b.docker', side_effect=['other-container\n', 'other-volume\n']):
            no_resources('arin-test', volumes=True)

    def test_existing_evidence_is_not_overwritten(self):
        with self.assertRaises(FileExistsError):
            run(Path(self.temp.name))

    def test_failure_report_is_preserved(self):
        output = Path(self.temp.name) / 'failed'
        with patch.object(ExecutionSession, '__enter__', side_effect=RuntimeError('fixture failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                run(output)
        import json
        report = json.loads((output / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'failed')
        self.assertIn('fixture failure', report['error'])
