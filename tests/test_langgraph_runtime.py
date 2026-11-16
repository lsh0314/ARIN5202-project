"""Migration contracts: real graph scheduling, durable waits and failure boundaries."""
import json
import tempfile
import unittest
import zlib
from pathlib import Path
from random import Random
from unittest.mock import patch

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from multiagent.graph_runtime import _CheckpointSerializer
from multiagent.human import HumanStateError, canonical, digest
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from test_human import Artifact, DurableExecution
from test_orchestrator import ACCEPT, FINISH, ScriptedClient, negotiation


class GraphRuntimeTests(unittest.TestCase):
    def test_checkpoint_compression_is_lossless_and_reads_previous_serialization(self):
        serializer = _CheckpointSerializer()
        legacy = JsonPlusSerializer()
        state = {'source': 'print("complete source")\n' * 600,
                 'history': [{'output': 'complete tool output', 'evidence_id': 'tool-1'}]}
        compressed = serializer.dumps_typed(state)
        original = legacy.dumps_typed(state)
        self.assertLess(len(compressed[1]), len(original[1]) * 0.1)
        self.assertEqual(serializer.loads_typed(compressed), state)
        self.assertEqual(serializer.loads_typed(original), state)
        small = {'value': 1}
        self.assertEqual(serializer.dumps_typed(small), legacy.dumps_typed(small))
        noise = Random(7).randbytes(8192)
        self.assertEqual(serializer.dumps_typed(noise), legacy.dumps_typed(noise))
        with self.assertRaises(zlib.error):
            serializer.loads_typed(('zlib:msgpack', b'corrupt-checkpoint'))

    def test_compressed_native_checkpoint_restores_full_context_after_pause(self):
        content = 'complete fixture source\n' * 600
        _, _, row = self.pause([
            {'action': 'tool', 'operation': 'create', 'path': 'kept.txt', 'content': content},
            {'action': 'clarify', 'question': 'Continue the fixture?'}])
        with self.log._transaction() as connection:
            compressed_rows = connection.execute(
                "SELECT COUNT(*) FROM checkpoints WHERE type LIKE 'zlib:%'").fetchone()[0]
        self.assertGreater(compressed_rows, 0)

        def finish(context):
            self.assertEqual(context['history'][0]['action']['content'], content)
            self.assertEqual(context['human_answers'][-1]['answer'], 'Continue.')
            return FINISH

        resumed = self.runner([finish])
        self.assertEqual(resumed.resume(row['request_id'], 'answer', 'Continue.').status,
                         'succeeded')
        self.assertEqual(len(resumed.execution.calls), 1)

    def test_previous_uncompressed_native_wait_can_resume_with_new_serializer(self):
        content = 'original checkpoint source\n' * 600
        with patch('multiagent.graph_runtime._CheckpointSerializer',
                   return_value=JsonPlusSerializer()):
            _, _, row = self.pause([
                {'action': 'tool', 'operation': 'create', 'path': 'legacy.txt',
                 'content': content},
                {'action': 'clarify', 'question': 'Continue the original fixture?'}])
        with self.log._transaction() as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM checkpoints WHERE type LIKE 'zlib:%'").fetchone()[0], 0)

        def finish(context):
            self.assertEqual(context['history'][0]['action']['content'], content)
            return FINISH

        self.assertEqual(self.runner([finish]).resume(
            row['request_id'], 'answer', 'Continue.').status, 'succeeded')

    def test_corrupt_compressed_checkpoint_is_rejected_before_claim_or_execution(self):
        _, _, row = self.pause([
            {'action': 'tool', 'operation': 'create', 'path': 'kept.txt',
             'content': 'complete source\n' * 600},
            {'action': 'clarify', 'question': 'Continue the fixture?'}])
        config = json.loads(row['checkpoint'])['graph_config']['configurable']
        with self.log._transaction() as connection:
            connection.execute(
                'UPDATE checkpoints SET type=?, checkpoint=? '
                'WHERE thread_id=? AND checkpoint_id=?',
                ('zlib:msgpack', b'corrupt-checkpoint', config['thread_id'],
                 config['checkpoint_id']))
        resumed = self.runner([])
        with patch.object(DurableExecution, 'restore') as restore:
            with self.assertRaises(zlib.error):
                resumed.resume(row['request_id'], 'answer', 'Continue.')
            restore.assert_not_called()
        self.assertEqual(resumed.store.get(row['request_id'])['status'], 'waiting')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')
        self.artifact = Artifact()

    def runner(self, actions, human=True):
        cls = HumanOrchestrator if human else Orchestrator
        options = {'adapters': {'overwrite': self.artifact}} if human else {}
        return cls(ScriptedClient(actions), self.log, DurableExecution, **options)

    def pause(self, actions=None):
        runner = self.runner(negotiation() + [ACCEPT] + (actions or [
            {'action': 'clarify', 'question': '人数？'}]))
        result = runner.run('计算人数')
        self.assertEqual(result.status, 'waiting', result.results)
        request, = runner.store.pending()
        return runner, result, request

    def test_both_modes_use_real_graph_nodes_without_legacy_execution_loop(self):
        for human in (True, False):
            runner = self.runner([], human)
            with runner._graph() as graph:
                nodes = graph.get_graph().nodes
                for name in ('accept', 'choose', 'tool', 'delegate', 'finish', 'wait', 'human_response'):
                    self.assertIn(name, nodes)
            self.assertFalse(hasattr(runner, '_drive'))
            self.assertFalse(hasattr(runner, 'work'))

    def test_waiting_request_points_at_native_interrupt_checkpoint(self):
        runner, turn, row = self.pause()
        checkpoint = json.loads(row['checkpoint'])
        with runner._graph() as graph:
            saved = graph.get_state(checkpoint['graph_config'])
        self.assertEqual(saved.next, ('wait',))
        self.assertTrue(saved.tasks[0].interrupts)
        self.assertEqual(saved.config['configurable']['thread_id'], turn.task_id)
        self.assertEqual(saved.values['snapshot']['waiting']['request_id'], row['request_id'])

    def test_checkpoint_failure_before_wait_publication_leaves_no_waiting_request(self):
        original = SqliteSaver.put
        def broken(saver, config, checkpoint, *args, **kwargs):
            if checkpoint['channel_values'].get('snapshot', {}).get('waiting'):
                raise OSError('checkpoint disk full')
            return original(saver, config, checkpoint, *args, **kwargs)
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'clarify', 'question': '人数？'}])
        with patch.object(SqliteSaver, 'put', broken):
            result = runner.run('计算人数')
        self.assertEqual(result.status, 'failed', result.results)
        self.assertEqual(runner.store.pending(), [])
        self.assertTrue(runner.execution.closed)
        self.assertEqual(self.log.get(result.task_id).status, 'failed')

    def test_interrupt_record_failure_cannot_publish_unrecoverable_request(self):
        original = SqliteSaver.put_writes
        def broken(saver, config, writes, *args, **kwargs):
            if any(channel == '__interrupt__' for channel, value in writes):
                raise OSError('interrupt persistence failed')
            return original(saver, config, writes, *args, **kwargs)
        runner = self.runner(negotiation() + [ACCEPT, {'action': 'clarify', 'question': '人数？'}])
        with patch.object(SqliteSaver, 'put_writes', broken):
            result = runner.run('计算人数')
        self.assertEqual(result.status, 'failed', result.results)
        self.assertEqual(runner.store.pending(), [])
        self.assertTrue(runner.execution.closed)

    def test_ledger_publish_failure_cannot_authorize_orphan_checkpoint(self):
        runner = self.runner(negotiation() + [ACCEPT,
            {'action': 'critical', 'operation': 'overwrite', 'target': 'allowed.txt', 'content': 'new'}])
        with patch.object(runner.store, 'pause', side_effect=OSError('ledger unavailable')):
            result = runner.run('write with permission')
        self.assertEqual(result.status, 'failed', result.results)
        self.assertEqual(runner.store.pending(), [])
        self.assertTrue(runner.execution.closed)
        self.assertEqual(self.artifact.writes, 0)
        request = next(e['request_id'] for e in runner.events if e['kind'] == 'human_waiting')
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.artifact.writes, 0)

    def test_success_is_not_published_before_final_checkpoint(self):
        original = SqliteSaver.put
        def broken(saver, config, checkpoint, *args, **kwargs):
            if checkpoint['channel_values'].get('snapshot', {}).get('result'):
                raise OSError('final checkpoint failed')
            return original(saver, config, checkpoint, *args, **kwargs)
        runner = self.runner(negotiation() + [ACCEPT, FINISH])
        with patch.object(SqliteSaver, 'put', broken):
            result = runner.run('完成分析')
        self.assertEqual(result.status, 'failed', result.results)
        self.assertEqual(self.log.get(result.task_id).status, 'failed')
        self.assertTrue(runner.execution.closed)

    def test_resume_does_not_replay_model_tool_or_delegation_before_interrupt(self):
        tool = {'action': 'tool', 'operation': 'create', 'path': 'kept.txt', 'content': 'original'}
        first, turn, request = self.pause([tool,
            {'action': 'delegate', 'to': 'reviewer', 'goal': '检查原文'}, ACCEPT,
            {'action': 'clarify', 'question': '补充原文？'}])
        first_count = len(first.client.requests)
        resumed = self.runner([FINISH, FINISH])
        result = resumed.resume(request['request_id'], 'answer', '补充数据')
        self.assertEqual(result.status, 'succeeded', result.results)
        self.assertEqual(result.task_id, turn.task_id)
        self.assertEqual(len(first.client.requests), first_count)
        self.assertEqual(len(resumed.client.requests), 2)
        self.assertEqual(len(resumed.execution.calls), 1)
        self.assertEqual(sum(e['kind'] == 'delegated' for e in resumed.events), 1)
        self.assertEqual(sum(e['kind'] == 'tool' for e in resumed.events), 1)

    def test_checkpoint_payload_changes_fail_before_claim_and_execution(self):
        runner, _, request = self.pause()
        checkpoint = json.loads(request['checkpoint'])
        checkpoint['frames'][-1]['goal'] = 'changed goal'
        # Even rehashing the ledger cannot change the independently persisted graph.
        with self.log._transaction() as connection:
            connection.execute('UPDATE human_requests SET checkpoint=?, checkpoint_digest=? WHERE request_id=?',
                (canonical(checkpoint), digest(checkpoint), request['request_id']))
        with self.assertRaisesRegex(HumanStateError, 'Graph checkpoint changed'):
            self.runner([]).resume(request['request_id'], 'answer', 'data')
        self.assertEqual(runner.store.get(request['request_id'])['status'], 'waiting')

    def test_legacy_checkpoint_is_not_claimed_or_silently_migrated(self):
        runner, _, request = self.pause()
        checkpoint = json.loads(request['checkpoint'])
        del checkpoint['version']
        del checkpoint['graph_config']
        with self.log._transaction() as connection:
            connection.execute('UPDATE human_requests SET checkpoint=?, checkpoint_digest=? WHERE request_id=?',
                (canonical(checkpoint), digest(checkpoint), request['request_id']))
        with self.assertRaisesRegex(HumanStateError, 'original pre-LangGraph'):
            self.runner([]).resume(request['request_id'], 'answer', 'data')
        self.assertEqual(runner.store.get(request['request_id'])['status'], 'waiting')
        self.assertFalse(runner.execution.closed)

    def test_plain_rejection_and_human_clarification_have_distinct_semantics(self):
        for human, expected in ((False, 'failed'), (True, 'waiting')):
            runner = self.runner(negotiation() + [{'accept': False, 'reason': '缺少人数'}], human)
            before = len(runner.memory.retrieve('analyst', '计算人数'))
            result = runner.run('计算人数')
            self.assertEqual(result.status, expected)
            lessons = runner.memory.retrieve('analyst', '计算人数')
            self.assertEqual(len(lessons), before + (0 if human else 1))

    def test_graph_recursion_limit_does_not_replace_model_call_budget(self):
        actions = [{'action': 'tool', 'operation': 'update', 'path': 'data.txt', 'content': str(i)}
                   for i in range(28)]
        runner = self.runner(negotiation() + [ACCEPT] + actions + [FINISH])
        runner.max_steps = 34
        result = runner.run('许多连续编辑')
        self.assertEqual(result.status, 'succeeded', result.results)
        self.assertEqual(runner.steps, 34)
        self.assertEqual(len(runner.execution.calls), 28)

    def test_completed_request_cannot_replay_old_native_checkpoint(self):
        _, _, request = self.pause([{'action': 'critical', 'operation': 'overwrite',
                                    'target': 'allowed.txt', 'content': 'new'}])
        self.assertEqual(self.runner([FINISH]).resume(request['request_id'], 'approve').status, 'succeeded')
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request['request_id'], 'approve')
        self.assertEqual(self.artifact.writes, 1)


    def test_observed_duplicate_content_never_executes_in_either_mode(self):
        # Exact two HKGAI replies from failed restart root
        # 49cb1628-0018-42ff-a996-d4c252b6ad78; no normalization/drop of keys.
        from unittest.mock import Mock
        responses = ['{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n" ,"content_note":null,"content":null}', '{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n","content":null}']
        for human in (False, True):
            with self.subTest(human=human):
                client = Mock(spec=['complete'])
                client.complete.side_effect = [json.dumps(a) for a in negotiation() + [ACCEPT]] + responses
                runner = self.runner([], human)
                runner.client = client
                result = runner.run('读取本次人数并编写测试')
                self.assertEqual(result.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertTrue(runner.execution.closed)
                self.assertEqual(client.complete.call_count, 7)
                invalid = [e for e in runner.events if e['kind'] == 'invalid_response']
                self.assertEqual([e['error'] for e in invalid], ['Duplicate JSON field'] * 2)
                self.assertEqual(len(self.log.children(result.task_id)), 1)
                self.assertEqual(self.log.get(result.task_id).status, 'failed')


    def test_decision_remains_terminal_when_final_checkpoint_fails(self):
        from datetime import datetime, timedelta, timezone
        original = SqliteSaver.put
        def broken(saver, config, checkpoint, *args, **kwargs):
            terminal = checkpoint['channel_values'].get('snapshot', {}).get('result', {})
            if terminal.get('status') in ('rejected', 'timed_out'):
                raise OSError('terminal graph checkpoint unavailable')
            return original(saver, config, checkpoint, *args, **kwargs)
        for decision, expected in (('reject', 'rejected'), ('timeout', 'timed_out')):
            with self.subTest(decision=decision):
                self.log.clock = lambda: datetime.now(timezone.utc)
                _, paused, row = self.pause([{'action': 'critical', 'operation': 'overwrite',
                                             'target': 'allowed.txt', 'content': 'new'}])
                if decision == 'timeout':
                    self.log.clock = lambda: datetime.now(timezone.utc) + timedelta(seconds=301)
                runner = self.runner([])
                with patch.object(SqliteSaver, 'put', broken):
                    result = runner.resume(row['request_id'], decision)
                self.assertEqual(result.status, expected, result.results)
                self.assertEqual(self.log.get(paused.task_id).status, expected)
                self.assertEqual(runner.store.get(row['request_id'])['status'], expected)
                self.assertEqual(self.artifact.writes, 0)
                self.assertEqual(runner.store.pending(), [])
                self.assertIn('checkpoint', result.results[0].content)
                with self.assertRaises(HumanStateError):
                    self.runner([]).resume(row['request_id'], 'approve')


if __name__ == '__main__':
    unittest.main()
