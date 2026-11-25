import io
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from unittest.mock import patch

from multiagent.__main__ import main as chat_main
from multiagent.runlog import SQLiteRunLog, main as runlog_main
from multiagent.sandbox import ExecutionSession, main as sandbox_main


class SteppingClock:
    def __init__(self):
        self.value = datetime(2026, 11, 5, tzinfo=timezone.utc)

    def __call__(self):
        value = self.value
        self.value += timedelta(seconds=1)
        return value


class RunLogTests(unittest.TestCase):
    def test_script_entries_report_storage_initialization_failure_before_execution(self):
        for group in (False, True):
            for stage, error in (
                    ('initialize', PermissionError('database directory is not writable')),
                    ('initialize', sqlite3.OperationalError('unable to open database file')),
                    ('start', sqlite3.OperationalError('database is locked'))):
                with self.subTest(group=group, stage=stage, error=type(error).__name__):
                    module = 'multiagent.__main__' if group else 'multiagent.sandbox'
                    with patch(module + '.SQLiteRunLog') as storage, \
                            patch(module + '.ExecutionSession') as execution, \
                            patch('multiagent.__main__.load_env'), \
                            patch('multiagent.__main__.HKGAIClient') as provider, \
                            redirect_stdout(io.StringIO()), \
                            redirect_stderr(io.StringIO()) as err:
                        if stage == 'initialize':
                            storage.side_effect = error
                        else:
                            storage.return_value.start.side_effect = error
                        if group:
                            code = chat_main(['--message', 'hello', '--script', 'fixture.py'])
                        else:
                            code = sandbox_main(['--script', 'fixture.py'])
                    self.assertEqual(code, 1)
                    self.assertIn('Task storage initialization failed', err.getvalue())
                    self.assertIn('Task did not start', err.getvalue())
                    execution.assert_not_called()
                    storage.return_value.finish.assert_not_called()
                    storage.return_value.get.assert_not_called()
                    provider.return_value.complete.assert_not_called()


    def test_runlog_cli_reports_cyclic_records_instead_of_looping(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            log.start('self-parent', 'self-parent', 'analyst')
            with patch('multiagent.runlog.SQLiteRunLog', return_value=log), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as caught:
                    runlog_main(['self-parent'])
            self.assertEqual(caught.exception.code, 1)
            self.assertIn('self-parent', err.getvalue())


    def test_runlog_cli_shows_nested_delegations_and_tools_without_other_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            tasks = (
                ('root', None, 'orchestrator'),
                ('lead', 'root', 'analyst'),
                ('delegate', 'lead', 'reviewer'),
                ('tool', 'delegate', 'reviewer'),
                ('lead-tool', 'lead', 'analyst'),
                ('unrelated', None, 'orchestrator'),
            )
            for task, parent, owner in tasks:
                log.start(task, parent, owner)
                log.finish(task, 'succeeded')
            for selected, expected in (
                    ('root', ('root', 'lead', 'delegate', 'tool', 'lead-tool')),
                    ('delegate', ('delegate', 'tool'))):
                with self.subTest(selected=selected), \
                        patch('multiagent.runlog.SQLiteRunLog', return_value=log), \
                        redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(runlog_main([selected]), 0)
                ids = [line.split(': ', 1)[1] for line in output.getvalue().splitlines()
                       if line.startswith('Task ID: ')]
                self.assertEqual(ids, list(expected))
                self.assertNotIn('unrelated', output.getvalue())
                if selected == 'root':
                    self.assertIn('depth 3', output.getvalue())


    def test_sandbox_cli_interrupt_marks_tasks_failed_and_cleans_resources(self):
        for stage in ('initialization', 'execution'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
                script = Path(directory) / 'script.py'
                script.write_text('pass\n', encoding='utf-8')
                calls = []
                interrupted = False

                def docker(args, **kwargs):
                    nonlocal interrupted
                    calls.append(args)
                    if (not interrupted and args[0] == 'run' and
                            (stage == 'initialization' or 'input' in kwargs)):
                        interrupted = True
                        raise KeyboardInterrupt
                    return subprocess.CompletedProcess(args, 0, '', '')

                out, err = io.StringIO(), io.StringIO()
                with patch('multiagent.sandbox.SQLiteRunLog', return_value=log), \
                        patch('multiagent.sandbox.uuid4',
                              side_effect=[UUID(int=7), UUID(int=8), UUID(int=9)]), \
                        patch.object(ExecutionSession, '_docker', side_effect=docker), \
                        redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(sandbox_main(['--script', str(script),
                                                   '--to', 'analyst']), 130)
                root = log.get(str(UUID(int=7)))
                self.assertEqual(root.status, 'failed')
                self.assertIsNotNone(root.ended_at)
                self.assertIn('KeyboardInterrupt', root.error)
                self.assertIn('failed', out.getvalue())
                self.assertTrue(err.getvalue().strip())
                self.assertTrue(any(args[:2] == ['volume', 'rm'] for args in calls))
                if stage == 'execution':
                    child, = log.children(root.task_id)
                    self.assertEqual(child.status, 'failed')
                    self.assertTrue(any(args[:2] == ['rm', '-f'] for args in calls))


    def test_sandbox_cli_interrupt_during_script_read_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            with patch('multiagent.sandbox.SQLiteRunLog', return_value=log), \
                    patch('multiagent.sandbox.uuid4', return_value=UUID(int=7)), \
                    patch.object(Path, 'read_text', side_effect=KeyboardInterrupt), \
                    patch('multiagent.sandbox.ExecutionSession') as execution, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(sandbox_main(['--script', 'fixture.py']), 130)
            self.assertEqual(log.get(str(UUID(int=7))).status, 'failed')
            execution.assert_not_called()


    def test_group_script_shares_chat_task_id_and_runs_only_supplied_source(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            script = Path(directory) / 'script.py'
            source = 'print("user-selected script")\n'
            script.write_text(source, encoding='utf-8')
            stdout = io.StringIO()
            inputs = []

            def docker(args, **kwargs):
                if 'input' in kwargs:
                    inputs.append(kwargs['input'])
                return subprocess.CompletedProcess(args, 0, '', '')

            with patch('multiagent.__main__.load_env'), \
                 patch('multiagent.__main__.HKGAIClient') as provider, \
                 patch('multiagent.__main__.SQLiteRunLog', return_value=log), \
                 patch.object(ExecutionSession, '_docker', side_effect=docker), \
                 redirect_stdout(stdout):
                provider.return_value.complete.return_value = 'raise SystemExit(99)'
                result = chat_main(['--message', '群聊验收', '--script', str(script)])

            self.assertEqual(result, 0)
            self.assertEqual(inputs, [source, source])
            output = stdout.getvalue()
            task_id = output.split('Task ', 1)[1].split(' |', 1)[0]
            self.assertEqual(output.count('Task %s | group | succeeded' % task_id), 2)
            self.assertEqual(log.get(task_id).status, 'succeeded')
            children = log.children(task_id)
            self.assertEqual({child.owner for child in children}, {'analyst', 'reviewer'})
            self.assertTrue(all(child.status == 'succeeded' and child.task_id in output
                                for child in children))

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

    def test_timeout_is_recorded_as_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            session = ExecutionSession(run_log=log)
            session.volumes = {role: 'test-' + role for role in session.roles}
            cleanup = subprocess.CompletedProcess([], 0, '', '')
            with patch.object(session, '_docker',
                              side_effect=[subprocess.TimeoutExpired('docker', 1), cleanup]):
                turn = session.send('while True: pass', 'analyst')

            self.assertEqual(turn.status, 'failed')
            self.assertEqual(log.get(turn.task_id).status, 'failed')
            child = log.children(turn.task_id)[0]
            self.assertEqual(child.status, 'failed')
            self.assertIn('timed out', child.error)

    def test_container_cleanup_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            session = ExecutionSession(run_log=log)
            session.volumes = {role: 'test-' + role for role in session.roles}
            executed = subprocess.CompletedProcess([], 0, '', '')
            cleanup_failed = subprocess.CompletedProcess([], 1, '', 'cannot remove container')
            with patch.object(session, '_docker', side_effect=[executed, cleanup_failed]):
                with self.assertRaisesRegex(RuntimeError, 'Container cleanup failed'):
                    session.send('pass', 'analyst')

            connection = sqlite3.connect(str(log.path))
            try:
                root_id = connection.execute(
                    'SELECT task_id FROM task_runs WHERE parent_task_id IS NULL').fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(log.get(root_id).status, 'failed')
            child = log.children(root_id)[0]
            self.assertEqual(child.status, 'failed')
            self.assertIn('cannot remove container', child.error)

    def test_volume_cleanup_failure_marks_completed_root_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            session = ExecutionSession(run_log=log)
            session.volumes = {role: 'test-' + role for role in session.roles}
            ok = subprocess.CompletedProcess([], 0, '', '')
            with patch.object(session, '_docker',
                              side_effect=[ok, ok, OSError('cannot remove volume'), ok]) as docker:
                turn = session.send('pass', 'analyst')
                with self.assertRaisesRegex(RuntimeError, 'Sandbox cleanup failed'):
                    session.close()

            self.assertEqual(log.get(turn.task_id).status, 'failed')
            self.assertIn('cannot remove volume', log.get(turn.task_id).error)
            self.assertEqual(log.children(turn.task_id)[0].status, 'succeeded')
            self.assertEqual(docker.call_count, 4)

    def test_cli_reports_failed_when_session_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            script = Path(directory) / 'script.py'
            script.write_text('pass\n', encoding='utf-8')
            ok = subprocess.CompletedProcess([], 0, '', '')
            failed_cleanup = subprocess.CompletedProcess([], 1, '', 'cannot remove volume')
            docker_results = [ok, ok, ok, ok, ok, ok, failed_cleanup, ok]
            stdout = io.StringIO()
            stderr = io.StringIO()
            with patch('multiagent.sandbox.SQLiteRunLog', return_value=log):
                with patch.object(ExecutionSession, '_docker', side_effect=docker_results):
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        result = sandbox_main(['--script', str(script), '--to', 'analyst'])

            self.assertEqual(result, 1)
            self.assertIn('failed', stdout.getvalue())
            self.assertIn('Sandbox cleanup failed', stderr.getvalue())
            connection = sqlite3.connect(str(log.path))
            try:
                root_id = connection.execute(
                    'SELECT task_id FROM task_runs WHERE parent_task_id IS NULL').fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(log.get(root_id).status, 'failed')

    def test_missing_script_path_is_persisted_before_cli_returns(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            output = io.StringIO()
            status_output = io.StringIO()
            with patch('multiagent.sandbox.SQLiteRunLog', return_value=log):
                with patch('multiagent.sandbox.uuid4', return_value=UUID(int=7)):
                    with patch('multiagent.sandbox.ExecutionSession') as execution_session:
                        with redirect_stderr(output), redirect_stdout(status_output):
                            result = sandbox_main(['--script', str(Path(directory) / 'missing.py')])

            self.assertEqual(result, 1)
            execution_session.assert_not_called()
            record = log.get(str(UUID(int=7)))
            self.assertEqual(record.status, 'failed')
            self.assertIn('FileNotFoundError', record.error)
            self.assertIn(record.task_id, output.getvalue() + status_output.getvalue())

    def test_initialization_exception_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            script = Path(directory) / 'script.py'
            script.write_text('pass\n', encoding='utf-8')
            stderr = io.StringIO()
            stdout = io.StringIO()
            with patch('multiagent.sandbox.SQLiteRunLog', return_value=log):
                with patch('multiagent.sandbox.uuid4',
                           side_effect=[UUID(int=7), UUID(int=8)]):
                    with patch.object(ExecutionSession, '_docker',
                                      side_effect=FileNotFoundError('Docker daemon unavailable')):
                        with redirect_stderr(stderr):
                            with redirect_stdout(stdout):
                                result = sandbox_main(['--script', str(script)])

            self.assertEqual(result, 1)
            self.assertIn('Docker daemon unavailable', stderr.getvalue())
            self.assertIn(str(UUID(int=7)), stdout.getvalue())
            record = log.get(str(UUID(int=7)))
            self.assertEqual(record.status, 'failed')
            self.assertIn('FileNotFoundError', record.error)

    def test_cli_root_duration_includes_session_initialization_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3', clock=SteppingClock())
            script = Path(directory) / 'script.py'
            script.write_text('pass\n', encoding='utf-8')
            ok = subprocess.CompletedProcess([], 0, '', '')
            docker_calls = []

            def docker(args, **kwargs):
                docker_calls.append(args)
                root_record = log.get(str(UUID(int=7)))
                self.assertEqual(root_record.status, 'running')
                return ok

            with patch('multiagent.sandbox.SQLiteRunLog', return_value=log):
                with patch('multiagent.sandbox.uuid4',
                           side_effect=[UUID(int=7), UUID(int=8), UUID(int=9)]):
                    with patch.object(ExecutionSession, '_docker', side_effect=docker):
                        with redirect_stdout(io.StringIO()):
                            result = sandbox_main(['--script', str(script), '--to', 'analyst'])

            self.assertEqual(result, 0)
            self.assertEqual(docker_calls[0][0:2], ['volume', 'create'])
            self.assertEqual(docker_calls[-1][0:2], ['volume', 'rm'])
            record = log.get(str(UUID(int=7)))
            self.assertEqual(record.status, 'succeeded')
            self.assertEqual(record.duration_seconds, 3.0)
            child = log.children(record.task_id)[0]
            self.assertEqual(child.parent_task_id, record.task_id)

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
            self.assertIn('Duration: 5.000 seconds', output.getvalue())


if __name__ == '__main__':
    unittest.main()
