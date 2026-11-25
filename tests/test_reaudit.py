"""Deterministic regressions for the phase-three re-audit races."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.__main__ import run_task
from multiagent.chat import Turn


class TraceRaceTests(unittest.TestCase):
    def test_waiting_cli_writer_finishes_last_without_losing_final_events(self):
        with tempfile.TemporaryDirectory(prefix='轨迹-') as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.db')
            log.start('root', None, 'orchestrator')
            log.finish('root', 'succeeded')
            waiting = [{'kind': 'started', 'role': 'analyst', 'task_id': 'root'},
                       {'kind': 'human_waiting', 'role': 'analyst', 'task_id': 'root'}]
            finished = waiting + [{'kind': 'human_response', 'role': 'analyst', 'task_id': 'root'},
                                  {'kind': 'finished', 'role': 'analyst', 'task_id': 'root'}]
            entered, release = threading.Event(), threading.Event()
            old = Orchestrator(None, log)
            old.events = waiting
            old.run = lambda goal: Turn('root', (), 'task', 'waiting', ())
            def delayed_save(path):
                entered.set()
                if not release.wait(10):
                    raise RuntimeError('Test writer timed out')
                Orchestrator.save_trace(old, path)
            old.save_trace = delayed_save
            new = Orchestrator(None, log)
            new.events = finished
            new.run = lambda goal: Turn('root', (), 'task', 'succeeded', ())
            exits = []
            with patch('multiagent.__main__.SQLiteRunLog', return_value=log), \
                 patch('multiagent.__main__.Orchestrator', side_effect=[old, new]):
                thread = threading.Thread(target=lambda: exits.append(run_task(None, 'start')))
                thread.start()
                try:
                    self.assertTrue(entered.wait(10))
                    self.assertEqual(run_task(None, 'resume'), 0)
                finally:
                    release.set()
                    thread.join(10)
                self.assertFalse(thread.is_alive())
            self.assertEqual(exits, [2])
            text = (log.path.parent / 'traces' / 'root.md').read_text(encoding='utf-8')
            self.assertIn('human_response', text)
            self.assertIn('finished', text)
            self.assertEqual(log.get('root').status, 'succeeded')


class WorkspaceBoundaryTests(unittest.TestCase):
    def test_docker_mount_failure_is_fatal_not_a_tool_result(self):
        import subprocess
        from multiagent.sandbox import ExecutionSession
        for code in (125, 126, 127):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                log = SQLiteRunLog(Path(directory) / 'runs.db')
                session = ExecutionSession(run_log=log)
                session.volumes = {role: session.prefix + '-' + role for role in session.roles}
                with patch.object(session, '_docker', side_effect=[
                    subprocess.CompletedProcess([], code, '', 'docker: missing mount identity'),
                    subprocess.CompletedProcess([], 0, '', '')]) as docker:
                    with self.assertRaisesRegex(RuntimeError, 'infrastructure'):
                        session.send('raise AssertionError("must not run")', 'analyst')
                self.assertEqual(docker.call_args_list[-1].args[0][:2], ['rm', '-f'])
                with log._transaction() as c:
                    self.assertEqual({r[0] for r in c.execute('SELECT status FROM task_runs')}, {'failed'})
