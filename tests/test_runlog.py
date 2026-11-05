import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from unittest.mock import patch

from multiagent.runlog import SQLiteRunLog, main as runlog_main
from multiagent.sandbox import ExecutionSession


class SteppingClock:
    def __init__(self):
        self.value = datetime(2026, 11, 5, tzinfo=timezone.utc)

    def __call__(self):
        value = self.value
        self.value += timedelta(seconds=1)
        return value


class RunLogTests(unittest.TestCase):
    def test_sandbox_entry_records_success_and_execution_failure_by_id(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            session = ExecutionSession(run_log=log)
            session.volumes = {role: 'test-' + role for role in session.roles}
            success = subprocess.CompletedProcess([], 0, 'ok', '')
            failure = subprocess.CompletedProcess([], 2, '', 'script failed')
            results = [success, success, success, success, failure, success, success, success]
            with patch.object(session, '_docker', side_effect=results):
                succeeded = session.send('print("ok")')
                failed = session.send('raise SystemExit(2)')

            self.assertEqual((succeeded.status, failed.status), ('succeeded', 'failed'))
            self.assertNotEqual(succeeded.task_id, failed.task_id)
            succeeded_record = log.get(succeeded.task_id)
            failed_record = log.get(failed.task_id)
            self.assertEqual(succeeded_record.status, 'succeeded')
            self.assertEqual(failed_record.status, 'failed')
            for turn, root_record in ((succeeded, succeeded_record), (failed, failed_record)):
                children = log.children(turn.task_id)
                self.assertEqual(len(children), 2)
                self.assertEqual({child.task_id for child in children},
                                 {result.task_id for result in turn.results})
                self.assertTrue(all(child.parent_task_id == turn.task_id for child in children))
                self.assertTrue(all(child.owner in ('analyst', 'reviewer') for child in children))
                self.assertEqual(root_record.owner, 'orchestrator')
                output = io.StringIO()
                with patch('multiagent.runlog.SQLiteRunLog', return_value=log):
                    with redirect_stdout(output):
                        self.assertEqual(runlog_main([turn.task_id]), 0)
                self.assertIn(turn.task_id, output.getvalue())
                for child in children:
                    self.assertIn(child.task_id, output.getvalue())
            self.assertEqual([child.status for child in log.children(failed.task_id)],
                             ['failed', 'succeeded'])

    def test_execution_exception_is_recorded_before_it_is_raised(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            session = ExecutionSession(run_log=log)
            session.volumes = {role: 'test-' + role for role in session.roles}
            cleanup = subprocess.CompletedProcess([], 0, '', '')
            with patch('multiagent.sandbox.uuid4',
                       side_effect=[UUID(int=1), UUID(int=2)]):
                with patch.object(session, '_docker',
                                  side_effect=[OSError('docker unavailable'), cleanup]):
                    with self.assertRaisesRegex(OSError, 'docker unavailable'):
                        session.send('print("unreachable")', 'analyst')

            root_id = str(UUID(int=1))
            self.assertEqual(log.get(root_id).status, 'failed')
            child = log.children(root_id)[0]
            self.assertEqual(child.status, 'failed')
            self.assertIn('OSError: docker unavailable', child.error)

    def test_elapsed_seconds_reports_exact_five_second_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            started_at = datetime(2026, 11, 5, tzinfo=timezone.utc)
            timestamps = iter([started_at, started_at + timedelta(seconds=5)])
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3',
                               clock=lambda: next(timestamps))
            log.start('five-seconds', None, 'analyst')
            log.finish('five-seconds', 'succeeded')

            reopened_log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            record = reopened_log.get('five-seconds')
            self.assertEqual(record.duration_seconds, 5.0)
            output = io.StringIO()
            with patch('multiagent.runlog.SQLiteRunLog', return_value=reopened_log):
                with redirect_stdout(output):
                    self.assertEqual(runlog_main(['five-seconds']), 0)
            self.assertIn('耗时: 5.000 秒', output.getvalue())


if __name__ == '__main__':
    unittest.main()
