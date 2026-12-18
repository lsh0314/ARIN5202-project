import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from multiagent.chat import TaskResult, Turn
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog


class ScriptedClient:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.requests = []

    def complete(self, messages):
        self.requests.append(messages)
        action = next(self.actions)
        return json.dumps(action(json.loads(messages[1]['content'])) if callable(action) else action)


class FakeExecution:
    instances = []

    def __init__(self, run_log, root_task_id):
        self.log, self.root_task_id = run_log, root_task_id
        self.calls = []
        self.closed = False
        self.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def call_tool(self, role, operation, path, content):
        self.calls.append((role, operation, path, content))
        task = str(uuid4())
        self.log.start(task, self.root_task_id, role)
        self.log.finish(task, 'succeeded')
        result = TaskResult(task, self.root_task_id, role, (role,), 'task',
                            'succeeded', 'stdout: 45', stdout='45\n')
        return Turn(self.root_task_id, (role,), 'task', 'succeeded', (result,))


def negotiation(lead='analyst'):
    return [{'lead': lead, 'plan': '针对目标分工'}] * 2 + [{'lead': lead, 'reason': '符合能力'}] * 2


ACCEPT = {'accept': True, 'reason': '接单完成目标'}
FINISH = {'action': 'finish', 'text': '完成文本比较', 'evidence_ids': []}


class OrchestratorTests(unittest.TestCase):
    def test_default_roles_receive_english_prompts_throughout_a_task(self):
        client = ScriptedClient([{'lead': 'analyst', 'plan': 'Review the source.'}] * 2
                                + [{'lead': 'analyst', 'reason': 'Text analysis.'}] * 2
                                + [{'accept': True, 'reason': 'The text is available.'},
                                   {'action': 'finish', 'text': 'The door is open.', 'evidence_ids': []}])
        turn = Orchestrator(client, self.log, FakeExecution).run('Summarize: The door is open.')
        self.assertEqual(turn.status, 'succeeded')
        for request in client.requests:
            self.assertIn("match the language of the user's task", request[0]['content'])
            self.assertIn('Default to English', request[0]['content'])
            for message in request:
                self.assertNotRegex(message['content'], r'[\u3400-\u9fff]')
        self.assertNotRegex(turn.results[0].content, r'[\u3400-\u9fff]')

    def test_file_edits_preserve_empty_whitespace_and_boundary_content(self):
        for operation in ('create', 'update'):
            for content in ('', ' \n\t', 'x' * 24000):
                with self.subTest(operation=operation, length=len(content)):
                    action = dict(action='tool', operation=operation,
                                  path='data.txt', content=content)
                    turn, runner, _ = self.run_actions(
                        negotiation() + [ACCEPT, action, FINISH])
                    self.assertEqual(turn.status, 'succeeded')
                    self.assertEqual(FakeExecution.instances[-1].calls,
                                     [('analyst', operation, 'data.txt', content)])
                    self.assertTrue(any(event['kind'] == 'tool' for event in runner.events))


    def test_file_edits_reject_nontext_and_oversized_content_before_execution(self):
        for operation in ('create', 'update'):
            for content in (None, False, 0, [], {}, 'x' * 24001):
                with self.subTest(operation=operation, content_type=type(content).__name__):
                    action = dict(action='tool', operation=operation,
                                  path='data.txt', content=content)
                    turn, _, _ = self.run_actions(negotiation() + [ACCEPT, action, action, action])
                    self.assertEqual(turn.status, 'failed')
                    self.assertEqual(FakeExecution.instances[-1].calls, [])
                    self.assertEqual(self.log.get(turn.task_id).status, 'failed')


    def test_rejected_subtask_terminates_ancestors(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal='完整子任务'),
            {'accept': False, 'reason': '信息不足'}])
        self.assertEqual(turn.status, 'failed')
        parent, = self.log.children(turn.task_id)
        child, = self.log.children(parent.task_id)
        self.assertEqual((parent.status, child.status), ('failed', 'failed'))


    def test_ambiguous_or_nonstandard_json_is_corrected_before_action(self):
        responses = (
            '{"action":"finish","text":"first","text":"second","evidence_ids":[]}',
            '{"action":"finish","text":"ok","evidence_ids":[],"metadata":{"x":1,"x":2}}',
            '{"action":"finish","text":"ok","evidence_ids":[NaN]}',
            '{"action":"finish","text":"ok","evidence_ids":[Infinity]}',
            '{"action":"finish","text":"ok","evidence_ids":[-Infinity]}',
        )
        for raw in responses:
            with self.subTest(raw=raw):
                client = Mock(spec=['complete'])
                client.complete.side_effect = [raw, json.dumps(FINISH)]
                runner = Orchestrator(client, self.log, FakeExecution)
                action = runner.ask('analyst', 'fixture', 'Return an action', {})
                self.assertEqual(action, FINISH)
                self.assertEqual(client.complete.call_count, 2)
                self.assertEqual([e['kind'] for e in runner.events],
                                 ['invalid_response', 'model'])
                self.assertEqual(FakeExecution.instances, [])


    def test_repeated_duplicate_fields_fail_before_sandbox_initialization(self):
        client = Mock(spec=['complete'])
        client.complete.return_value = '{"lead":"reviewer","lead":"analyst","plan":"fixture"}'
        runner = Orchestrator(client, self.log, FakeExecution)
        turn = runner.run('目标')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(client.complete.call_count, 3)
        self.assertEqual(FakeExecution.instances, [])
        self.assertEqual(self.log.get(turn.task_id).status, 'failed')


    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = SQLiteRunLog(Path(temp.name) / 'runs.sqlite3')
        FakeExecution.instances = []

    def run_actions(self, actions, **kwargs):
        client = ScriptedClient(actions)
        runner = Orchestrator(client, self.log, FakeExecution, **kwargs)
        turn = runner.run('完整目标')
        return turn, runner, client

    def test_delegation_links_real_evidence_and_private_context(self):
        def child_finish(context):
            return dict(action='finish', text='合计45', evidence_ids=[context['history'][-1]['result_id']])
        def parent_finish(context):
            return dict(action='finish', text='摘要：合计45',
                        evidence_ids=list(context['history'][-1]['evidence']))
        actions = negotiation() + [ACCEPT,
            dict(action='tool', operation='create', path='private.txt', content='PRIVATE_ONLY'),
            dict(action='delegate', to='reviewer', goal='核对12+18+15'), ACCEPT,
            dict(action='tool', operation='run', path='calc.py', content=None),
            child_finish, parent_finish]
        turn, runner, client = self.run_actions(actions)
        self.assertEqual(turn.status, 'succeeded')
        self.assertIn('45', turn.results[0].content)
        child_request = json.loads(client.requests[7][1]['content'])
        self.assertNotIn('PRIVATE_ONLY', str(child_request))
        delivered, = [e for e in runner.events if e['kind'] == 'delivered']
        self.assertEqual(delivered['recipient'], 'analyst')
        self.assertEqual(len(delivered['evidence']), 1)
        child = self.log.get(delivered['task_id'])
        self.assertEqual(child.owner, 'reviewer')
        self.assertEqual(child.parent_task_id, turn.results[0].task_id)
        self.assertTrue(FakeExecution.instances[0].closed)

    def test_model_can_choose_reviewer_and_no_tools_for_text(self):
        turn, _, _ = self.run_actions(negotiation('reviewer') + [ACCEPT, FINISH])
        self.assertEqual(turn.results[0].role_id, 'reviewer')
        self.assertEqual(FakeExecution.instances[0].calls, [])

    def test_unknown_target_fails_without_execution(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='unknown', goal='test')])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances[0].calls, [])
        self.assertEqual(self.log.children(turn.task_id)[0].status, 'failed')

    def test_forged_evidence_rejected(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='finish', text='伪造完成', evidence_ids=['other-task-id'])])
        self.assertEqual(turn.status, 'failed')

    def test_step_limit_terminates_and_logs(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT], max_steps=5)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(self.log.get(turn.task_id).status, 'failed')
        self.assertTrue(FakeExecution.instances[0].closed)

    def test_disagreement_stops_before_sandbox(self):
        actions = negotiation()
        actions[-1] = {'lead': 'reviewer', 'reason': '不同意'}
        actions += [{'lead': 'analyst', 'plan': '最终提议'}, {'accept': False, 'reason': '仍不同意'}]
        turn, _, _ = self.run_actions(actions)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances, [])

    def test_disagreement_can_reach_explicit_agreement(self):
        actions = negotiation()
        actions[-1] = {'lead': 'reviewer', 'reason': '不同意'}
        actions += [{'lead': 'reviewer', 'plan': '协商后选择审阅员'}, ACCEPT, ACCEPT, FINISH]
        turn, runner, _ = self.run_actions(actions)
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(turn.results[0].role_id, 'reviewer')
        self.assertTrue(any(e['kind'] == 'agreement' for e in runner.events))

    def test_parent_can_fail_after_rejected_subtask(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal='完整子任务'),
            {'accept': False, 'reason': '信息不足'},
            dict(action='fail', reason='现有授权输入不足以修复委派')])
        self.assertEqual(turn.status, 'failed')
        parent, = self.log.children(turn.task_id)
        child, = self.log.children(parent.task_id)
        self.assertEqual((parent.status, child.status), ('failed', 'failed'))

    def test_delegation_cannot_cycle_back_to_ancestor(self):
        turn, _, client = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal='独立复核'), ACCEPT,
            dict(action='delegate', to='analyst', goal='回派')])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances[0].calls, [])
        self.assertEqual(json.loads(client.requests[-1][1]['content'])['delegation_targets'], [])

    def test_extra_identity_fields_rejected(self):
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='tool', role='reviewer', operation='read', path='x.txt', content=None)])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances[0].calls, [])

    def test_invalid_json_is_corrected_once_without_action(self):
        client = ScriptedClient(negotiation() + [ACCEPT, FINISH])
        original = client.complete
        calls = [0]
        def complete(messages):
            calls[0] += 1
            if calls[0] == 6:
                return 'I will execute something'
            return original(messages)
        client.complete = complete
        runner = Orchestrator(client, self.log, FakeExecution)
        turn = runner.run('目标')
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(runner.steps, 7)
        self.assertEqual(FakeExecution.instances[0].calls, [])
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'invalid_response']), 1)

    def test_repeated_invalid_json_fails_before_execution(self):
        class InvalidClient:
            def complete(self, messages):
                return 'invalid'
        runner = Orchestrator(InvalidClient(), self.log, FakeExecution)
        turn = runner.run('目标')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 3)
        self.assertEqual(FakeExecution.instances, [])

    def test_cleanup_failure_cannot_report_success(self):
        class FailingCleanup(FakeExecution):
            def __exit__(self, *args):
                super().__exit__(*args)
                raise RuntimeError('cleanup failed')
        runner = Orchestrator(ScriptedClient(negotiation() + [ACCEPT, FINISH]), self.log, FailingCleanup)
        turn = runner.run('目标')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(self.log.get(turn.task_id).status, 'failed')


if __name__ == '__main__':
    unittest.main()
