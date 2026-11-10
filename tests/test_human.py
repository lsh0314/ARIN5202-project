from contextlib import closing
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from multiagent.human import HumanStateError
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ScriptedClient, FakeExecution, negotiation, ACCEPT, FINISH


class DurableExecution(FakeExecution):
    def checkpoint(self):
        return {'calls': self.calls}

    @classmethod
    def restore(cls, snapshot, run_log, root_task_id):
        obj = cls(run_log, root_task_id)
        obj.calls = snapshot['calls']
        return obj

    @classmethod
    def discard(cls, snapshot, run_log, root_task_id):
        cls.restore(snapshot, run_log, root_task_id).close()

    def close(self):
        self.closed = True


class Artifact:
    def __init__(self):
        self.value = 'original'
        self.writes = 0

    def prepare(self, role, target, content, execution):
        if target != 'allowed.txt':
            raise ValueError('Unknown target')
        return {'previous': self.value}

    def execute(self, role, target, content, prepared, execution):
        if prepared != self.prepare(role, target, content, execution):
            raise ValueError('Concurrent change')
        self.value = content
        self.writes += 1
        return {'written': content}


class HumanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'runs.db'
        self.now = datetime.now(timezone.utc)
        self.log = SQLiteRunLog(self.path, clock=lambda: self.now)
        self.artifact = Artifact()

    def runner(self, actions):
        return HumanOrchestrator(ScriptedClient(actions), self.log, DurableExecution,
                                 adapters={'overwrite': self.artifact})

    def pause(self, action=None):
        runner = self.runner(negotiation() + [ACCEPT, action or {'action': 'clarify', 'question': '人数？'}])
        turn = runner.run('计算人数')
        self.assertEqual(turn.status, 'waiting', turn.results)
        return runner, turn, runner.store.pending()[0]['request_id']

    def test_restart_clarification_same_root_and_budget(self):
        runner, turn, request = self.pause()
        before = runner.steps
        new = self.runner([FINISH])
        result = new.resume(request, 'answer', '12、18、15')
        self.assertEqual(result.task_id, turn.task_id)
        self.assertEqual(result.status, 'succeeded', result.results)
        self.assertEqual(new.steps, before + 1)
        self.assertIn('12、18、15', new.client.requests[0][1]['content'])
        self.assertEqual(self.log.get(turn.task_id).status, 'succeeded')
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'answer', 'again')

    def test_approval_executes_once_only_after_restart(self):
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        self.assertEqual(self.artifact.writes, 0)
        result = self.runner([FINISH]).resume(request, 'approve')
        self.assertEqual(result.status, 'succeeded', result.results)
        self.assertEqual(self.artifact.writes, 1)
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 1)

    def test_changed_precondition_requires_new_approval(self):
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        self.artifact.value = 'teammate update'
        resumed = self.runner([])
        self.assertEqual(resumed.resume(request, 'approve').status, 'waiting')
        self.assertEqual(self.artifact.writes, 0)
        fresh = resumed.store.pending()[0]['request_id']
        self.assertNotEqual(fresh, request)
        self.assertEqual(self.runner([FINISH]).resume(fresh, 'approve').status, 'succeeded')
        self.assertEqual(self.artifact.writes, 1)

    def test_rejection_and_expiry_never_execute(self):
        for expire in (False, True):
            with self.subTest(expire=expire):
                _, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                              'target': 'allowed.txt', 'content': 'new'})
                if expire:
                    self.now += timedelta(seconds=301)
                result = self.runner([]).resume(request, 'approve' if expire else 'reject')
                self.assertEqual(result.status, 'timed_out' if expire else 'rejected')
                self.assertEqual(self.artifact.writes, 0)
                self.assertEqual(self.log.get(turn.task_id).status, result.status)

    def test_tampered_approval_rejected(self):
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        with self.log._transaction() as c:
            row = c.execute('SELECT payload FROM human_requests WHERE request_id=?', (request,)).fetchone()
            payload = json.loads(row[0])
            payload['action']['content'] = 'tampered'
            c.execute('UPDATE human_requests SET payload=? WHERE request_id=?', (json.dumps(payload), request))
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 0)

    def test_child_wait_restores_parent_without_redelegation(self):
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'delegate', 'to': 'reviewer', 'goal': '核对输入'},
                                                {'accept': False, 'reason': '请提供原文'}])
        turn = runner.run('文本比较')
        self.assertEqual(turn.status, 'waiting')
        request = runner.store.pending()[0]['request_id']
        result = self.runner([ACCEPT, FINISH, FINISH]).resume(request, 'answer', '给审阅员的原文')
        self.assertEqual(result.status, 'succeeded', result.results)
        parent, = self.log.children(turn.task_id)
        child, = self.log.children(parent.task_id)
        self.assertEqual((parent.status, child.status), ('succeeded', 'succeeded'))


    def test_legacy_migration_preserves_tree_and_foreign_keys(self):
        import sqlite3
        legacy = self.path.parent / 'legacy.db'
        with closing(sqlite3.connect(legacy)) as c, c:
            c.executescript("""CREATE TABLE task_runs (
                task_id TEXT PRIMARY KEY, parent_task_id TEXT REFERENCES task_runs(task_id),
                owner TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
                status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed')), error TEXT);
                INSERT INTO task_runs VALUES ('root',NULL,'orchestrator','2026-11-10T00:00:00+00:00',NULL,'running',NULL);
                INSERT INTO task_runs VALUES ('child','root','analyst','2026-11-10T00:00:00+00:00',NULL,'running',NULL);
                CREATE TABLE old_memory (source TEXT REFERENCES task_runs(task_id));
                INSERT INTO old_memory VALUES ('child');""")
        upgraded = SQLiteRunLog(legacy)
        upgraded.set_waiting(['root', 'child'])
        self.assertEqual(upgraded.children('root')[0].status, 'waiting')
        with upgraded._transaction() as c:
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(c.execute('SELECT source FROM old_memory').fetchone()[0], 'child')

    def test_concurrent_claim_only_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        runner, _, request = self.pause()
        def claim(_):
            try:
                runner.store.claim(request, 'answer', 'data')
                return True
            except HumanStateError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(claim, range(2))), [False, True])

    def test_consumed_approval_not_retried_after_interruption(self):
        runner, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                           'target': 'allowed.txt', 'content': 'new'})
        row, state, _ = runner.store.claim(request, 'approve')
        frame = state['frames'][-1]
        payload = json.loads(row['payload'])
        runner.store.consume(request, turn.task_id, frame['task_id'], frame['role'], payload)
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        with self.assertRaises(HumanStateError):
            runner.gateway.execute(request, turn.task_id, frame['task_id'], frame['role'], payload, None)
        self.assertEqual(self.artifact.writes, 0)

    def test_answer_does_not_grant_approval(self):
        runner, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                        'target': 'allowed.txt', 'content': 'new'})
        with self.assertRaises(HumanStateError):
            runner.store.claim(request, 'answer', 'approved')
        self.assertEqual(runner.store.get(request)['status'], 'waiting')
        self.assertEqual(self.artifact.writes, 0)

    def test_saved_step_budget_cannot_reset_on_restart(self):
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'clarify', 'question': '数据？'}])
        runner.max_steps = 6
        turn = runner.run('目标')
        self.assertEqual(turn.status, 'waiting')
        request = runner.store.pending()[0]['request_id']
        fresh = self.runner([FINISH])
        self.assertEqual(fresh.resume(request, 'answer', 'data').status, 'failed')
        self.assertEqual(fresh.client.requests, [])

    def test_wrong_role_cannot_consume_bound_approval(self):
        runner, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                           'target': 'allowed.txt', 'content': 'new'})
        row, state, _ = runner.store.claim(request, 'approve')
        with self.assertRaises(HumanStateError):
            runner.store.consume(request, turn.task_id, state['frames'][-1]['task_id'],
                                 'reviewer', json.loads(row['payload']))
        self.assertEqual(self.artifact.writes, 0)

    def test_child_human_answer_not_exposed_in_parent_context(self):
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'delegate', 'to': 'reviewer', 'goal': '核对'},
                                                {'accept': False, 'reason': '输入？'}])
        runner.run('比较')
        request = runner.store.pending()[0]['request_id']
        fresh = self.runner([ACCEPT, FINISH, FINISH])
        self.assertEqual(fresh.resume(request, 'answer', 'child-private-token').status, 'succeeded')
        self.assertIn('child-private-token', fresh.client.requests[0][1]['content'])
        self.assertNotIn('child-private-token', fresh.client.requests[-1][1]['content'])


    def test_cli_pending_hides_checkpoint_and_private_context(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from multiagent.__main__ import show_pending
        runner, _, request = self.pause()
        out = io.StringIO()
        with patch('multiagent.__main__.SQLiteRunLog', return_value=self.log), redirect_stdout(out):
            self.assertEqual(show_pending(), 0)
        self.assertIn(request, out.getvalue())
        self.assertNotIn('checkpoint', out.getvalue())
        self.assertNotIn('private_experiences', out.getvalue())

    def test_missing_saved_volume_refuses_silent_recreation(self):
        from unittest.mock import patch, Mock
        from multiagent.sandbox import ExecutionSession
        prefix = 'arin-b-' + 'a' * 32
        snapshot = dict(prefix=prefix, volumes={r: prefix + '-' + r for r in ('analyst', 'reviewer')},
                        image='python:3.12-slim', timeout=15)
        with patch.object(ExecutionSession, '_docker', return_value=Mock(returncode=1)) as docker:
            with self.assertRaises(RuntimeError):
                ExecutionSession.restore(snapshot, self.log, 'root')
        self.assertEqual(docker.call_args.args[0][:2], ['volume', 'inspect'])
        self.assertEqual(docker.call_count, 1)

    def test_wait_time_is_part_of_total_duration(self):
        _, turn, request = self.pause()
        self.now += timedelta(seconds=60)
        self.runner([FINISH]).resume(request, 'answer', 'data')
        self.assertEqual(self.log.get(turn.task_id).duration_seconds, 60)


    def test_boolean_to_number_requires_fresh_approval(self):
        self.artifact.value = False
        _, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                      'target': 'allowed.txt', 'content': 'new'})
        self.artifact.value = 0
        fresh = self.runner([FINISH])
        result = fresh.resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 0)
        self.assertEqual(result.status, 'waiting')
        self.assertEqual(result.task_id, turn.task_id)
        pending, = fresh.store.pending()
        self.assertNotEqual(pending['request_id'], request)
        self.assertIs(type(json.loads(pending['payload'])['prepared']['previous']), int)
        self.assertEqual(self.runner([FINISH]).resume(pending['request_id'], 'approve').status, 'succeeded')
        self.assertEqual(self.artifact.writes, 1)

    def test_gateway_alone_rejects_boolean_to_number(self):
        self.artifact.value = False
        runner, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                          'target': 'allowed.txt', 'content': 'new'})
        row, state, _ = runner.store.claim(request, 'approve')
        self.artifact.value = 0
        with self.assertRaises(HumanStateError):
            runner.gateway.execute(request, turn.task_id, state['frames'][-1]['task_id'],
                                   'analyst', json.loads(row['payload']), runner.execution)
        self.assertEqual(self.artifact.writes, 0)
        self.assertEqual(runner.store.get(request)['status'], 'claimed')

    def test_tuple_preview_roundtrip_does_not_require_new_approval(self):
        from unittest.mock import Mock
        self.artifact.prepare = Mock(return_value={'values': (1, False, 'v')})
        self.artifact.execute = Mock(return_value={'written': 'new'})
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        fresh = self.runner([FINISH])
        result = fresh.resume(request, 'approve')
        self.assertEqual(result.status, 'succeeded', result.results)
        self.artifact.execute.assert_called_once()
        self.assertEqual(fresh.store.pending(), [])

    def test_gateway_second_preview_change_repauses_same_task(self):
        from unittest.mock import Mock
        self.artifact.prepare = Mock(side_effect=[{'v': 1}, {'v': 1}, {'v': 2}])
        self.artifact.execute = Mock(return_value={'written': 'new'})
        runner, turn, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                          'target': 'allowed.txt', 'content': 'new'})
        fresh = self.runner([])
        result = fresh.resume(request, 'approve')
        self.assertEqual(result.status, 'waiting', result.results)
        self.assertEqual(result.task_id, turn.task_id)
        self.assertEqual(fresh.steps, runner.steps)
        self.artifact.execute.assert_not_called()
        pending, = fresh.store.pending()
        self.assertEqual(json.loads(pending['payload'])['prepared'], {'v': 2})
        self.assertEqual(fresh.store.get(request)['status'], 'superseded')
        self.artifact.prepare.side_effect = None
        self.artifact.prepare.return_value = {'v': 2}
        self.assertEqual(self.runner([FINISH]).resume(pending['request_id'], 'approve').status, 'succeeded')
        self.artifact.execute.assert_called_once()

    def test_unknown_execution_outcome_is_not_reapproved(self):
        from unittest.mock import Mock
        def uncertain(*args):
            self.artifact.writes += 1
            raise RuntimeError('connection lost after write')
        self.artifact.execute = Mock(side_effect=uncertain)
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        fresh = self.runner([])
        self.assertEqual(fresh.resume(request, 'approve').status, 'failed')
        self.assertEqual(fresh.store.pending(), [])
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 1)

    def test_pause_commit_does_not_depend_on_get(self):
        from unittest.mock import patch
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'clarify', 'question': '人数？'}])
        with patch.object(runner.store, 'get', side_effect=OSError('post-commit read failure')):
            turn = runner.run('计算人数')
        pending, = runner.store.pending()
        self.assertEqual(turn.status, 'waiting', turn.results)
        self.assertEqual(self.log.get(turn.task_id).status, 'waiting')
        self.assertFalse(runner.execution.closed)
        self.assertEqual(self.runner([FINISH]).resume(pending['request_id'], 'answer', '12 18 15').status, 'succeeded')

    def test_partial_volume_loss_reject_timeout_and_approve(self):
        from unittest.mock import patch
        from subprocess import CompletedProcess
        from multiagent.sandbox import ExecutionSession
        for decision, expected in [('reject', 'rejected'), ('timeout', 'timed_out'), ('approve', 'failed')]:
            with self.subTest(decision=decision):
                volumes = set()
                def docker(session, args, **kwargs):
                    if args[:2] == ['volume', 'create']:
                        volumes.add(args[-1])
                    elif args[:2] == ['volume', 'inspect']:
                        return CompletedProcess(args, 0 if args[-1] in volumes else 1, '', 'missing')
                    elif args[:2] == ['volume', 'rm']:
                        if args[-1] not in volumes and '--force' not in args and '-f' not in args:
                            return CompletedProcess(args, 1, '', 'missing')
                        volumes.discard(args[-1])
                    return CompletedProcess(args, 0, '', '')
                with patch.object(ExecutionSession, '_docker', docker):
                    runner = self.runner(negotiation() + [ACCEPT, {'action': 'critical', 'operation': 'overwrite',
                                                                  'target': 'allowed.txt', 'content': 'new'}])
                    runner.execution_factory = ExecutionSession
                    turn = runner.run('计算人数')
                    self.assertEqual(turn.status, 'waiting')
                    request = runner.store.pending()[0]['request_id']
                    volumes.remove(next(iter(volumes)))
                    if decision == 'timeout':
                        self.now += timedelta(seconds=301)
                    fresh = self.runner([])
                    fresh.execution_factory = ExecutionSession
                    result = fresh.resume(request, decision)
                    self.assertEqual(result.status, expected, result.results)
                    self.assertEqual(self.log.get(turn.task_id).status, expected)
                    self.assertEqual(self.artifact.writes, 0)
                    self.assertEqual(volumes, set())

    def test_explicit_failure_saved_only_for_originating_role(self):
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'fail', 'reason': '缺少输入人数'}])
        turn = runner.run('计算人数')
        self.assertEqual(turn.status, 'failed')
        role_task, = self.log.children(turn.task_id)
        memories = runner.memory.retrieve('analyst', '计算人数')
        self.assertEqual(len(memories), 1)
        self.assertEqual(memories[0].source_task_id, role_task.task_id)
        self.assertEqual(memories[0].kind, 'failure')
        self.assertEqual(runner.memory.retrieve('reviewer', '计算人数'), ())
        fresh = self.runner(negotiation() + [ACCEPT, FINISH])
        self.assertEqual(fresh.run('计算人数').status, 'succeeded')
        self.assertIn('缺少输入人数', fresh.client.requests[4][1]['content'])

    def test_clarification_wait_does_not_save_failure(self):
        runner, _, _ = self.pause()
        self.assertEqual(runner.memory.retrieve('analyst', '计算人数'), ())


    def test_consumed_preview_error_does_not_create_fresh_approval(self):
        from unittest.mock import Mock
        from multiagent.human import ApprovalPreviewChanged
        def uncertain(*args):
            self.artifact.writes += 1
            raise ApprovalPreviewChanged({'prepared': {'v': 'unknown'}})
        self.artifact.execute = Mock(side_effect=uncertain)
        _, _, request = self.pause({'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'})
        fresh = self.runner([])
        self.assertEqual(fresh.resume(request, 'approve').status, 'failed')
        self.assertEqual(fresh.store.pending(), [])
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 1)


if __name__ == '__main__':
    unittest.main()
