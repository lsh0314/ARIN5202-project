import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from multiagent.chat import TaskResult, Turn
from multiagent.orchestrator import ACTION_PROTOCOL, Orchestrator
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
    def test_frontend_source_tools_preserve_text_but_cannot_run_javascript_or_html(self):
        for path, text in (('web/index.html', '<html>\n<body>Original</body>\n</html>\n'),
                           ('web/site.css', 'body { color: #123; }\n'),
                           ('web/site.js', 'document.body.dataset.ready = "true";\n')):
            with self.subTest(path=path):
                actions = [dict(action='tool', operation=operation, path=path,
                                content=text if operation in ('create', 'update') else None)
                           for operation in ('create', 'read', 'update', 'delete')]
                turn, runner, _ = self.run_actions(negotiation() + [ACCEPT, *actions, FINISH])
                self.assertEqual(turn.status, 'succeeded', turn.results)
                self.assertEqual(runner.execution.calls,
                                 [('analyst', a['operation'], path, a['content']) for a in actions])
            for operation in ('run', 'test'):
                with self.subTest(path=path, operation=operation):
                    bad = dict(action='tool', operation=operation, path=path, content=None)
                    turn, runner, _ = self.run_actions(negotiation() + [ACCEPT, bad, bad])
                    self.assertEqual(turn.status, 'failed')
                    self.assertEqual(runner.execution.calls, [])

    def test_repeated_tool_text_is_losslessly_referenced_without_changing_current_evidence(self):
        source = 'print("keep the exact source")\n' * 500

        class SourceReadExecution(FakeExecution):
            def call_tool(self, role, operation, path, content):
                turn = super().call_tool(role, operation, path, content)
                previous = turn.results[0]
                output = source if operation == 'read' else 'executed\n'
                return Turn(turn.task_id, turn.recipients, turn.channel, turn.status, (
                    TaskResult(previous.task_id, previous.parent_task_id, role, (role,),
                               'task', 'succeeded', output, stdout=output),))

        def finish(context):
            original = runner.state['frames'][-1]['context']
            self.assertEqual(original['history'][0]['action']['content'], source)
            self.assertEqual(original['history'][1]['output'], source)
            self.assertEqual(original['history'][3]['output'], source)
            self.assertEqual(context['history'][3]['output'], source)
            self.assertEqual(context['latest_tool_result']['history_index'], 3)
            for index, field in ((0, 'action.content'), (1, 'output')):
                item = context['history'][index]
                value = item['action']['content'] if field == 'action.content' else item[field]
                reference = value['history_text_reference']
                target = context['history'][reference['history_index']]
                resolved = (target['action']['content'] if reference['field'] == 'action.content'
                            else target[reference['field']])
                self.assertEqual(resolved, source)
                self.assertEqual(reference['result_id'], target['result_id'])
                for key in ('owner', 'task_id', 'result_id', 'status', 'source'):
                    self.assertEqual(item[key], original['history'][index][key])
            baseline = runner._request_context(original)
            baseline['history'] = original['history']
            baseline.pop('history_text_reference_format', None)
            self.assertLess(len(json.dumps(context)), len(json.dumps(baseline)) * 0.45)
            return dict(action='finish', text='Verified the current source.',
                        evidence_ids=[context['history'][3]['result_id']])

        client = ScriptedClient(negotiation() + [ACCEPT,
            dict(action='tool', operation='create', path='app.py', content=source),
            dict(action='tool', operation='read', path='app.py', content=None),
            dict(action='tool', operation='run', path='app.py', content=None),
            dict(action='tool', operation='read', path='app.py', content=None), finish])
        runner = Orchestrator(client, self.log, SourceReadExecution)
        self.assertEqual(runner.run('Read and recheck the actual source.').status, 'succeeded')
        self.assertEqual(len(runner.execution.calls), 4)

    def test_text_references_do_not_merge_other_tasks_roles_small_text_or_changed_versions(self):
        text = ' \n\t' + 'exact text\n' * 80
        history = []
        for index, (owner, task, output) in enumerate([
                ('analyst', 'task', text), ('reviewer', 'task', text),
                ('analyst', 'old-task', text), ('analyst', 'task', text + ' '),
                ('analyst', 'task', 'x' * 511), ('analyst', 'task', 'x' * 511),
                ('analyst', 'task', text)]):
            history.append(dict(owner=owner, task_id=task, result_id=str(index),
                                source='current_task_tool', status='succeeded', output=output))
        context = dict(task_id='task', workspace_scope={'owner': 'analyst'},
                       history=history, private_experiences=[{'lesson': text}])
        saved = json.dumps(context)
        runner = Orchestrator(Mock(spec=[]), self.log, FakeExecution)
        projected = runner._request_context(context)
        self.assertEqual(json.dumps(context), saved)
        self.assertEqual(projected['history'][0]['output']['history_text_reference']['history_index'], 6)
        self.assertEqual(projected['history'][1:], history[1:])
        self.assertEqual(projected['private_experiences'], context['private_experiences'])
        for changed in (dict(context, task_id='unrelated'), dict(context, workspace_scope={})):
            untouched = runner._request_context(changed)
            self.assertEqual(untouched['history'], history)
            self.assertNotIn('history_text_reference_format', untouched)

    def test_source_revision_spans_restore_every_character_without_changing_evidence(self):
        block_a = ''.join('line_%s = "\u4fdd\u7559 exact indentation and source text"\r\n' % i for i in range(70))
        block_b = ''.join('other_%s = "keep every byte in this version"\n' % i for i in range(70))
        old = '# original header\n' + block_a + 'changed = "old"\n' + block_b + '# original tail\n'
        latest = '# new header\n' + block_a + 'changed = "new"\n' + block_b + '# new tail\n'
        read_output = 'exit_code=0\nstdout:\n' + old + '\nstderr:\n'
        history = [
            dict(source='current_task_tool', owner='analyst', task_id='task', result_id='old-write',
                 status='succeeded', action=dict(operation='create', path='app.py', content=old),
                 output='', file_effect='created'),
            dict(source='current_task_tool', owner='analyst', task_id='task', result_id='old-read',
                 status='succeeded', action=dict(operation='read', path='app.py', content=None),
                 output=read_output),
            dict(source='current_task_tool', owner='analyst', task_id='task', result_id='new-write',
                 status='succeeded', action=dict(operation='update', path='app.py', content=latest),
                 output='', file_effect='updated'),
        ]
        context = dict(task_id='task', workspace_scope={'owner': 'analyst'},
                       history=history, private_experiences=[{'lesson': old}],
                       authorized_artifacts={'note': old})
        original = json.dumps(context, ensure_ascii=False)
        runner = Orchestrator(Mock(spec=[]), self.log, FakeExecution)
        projected = runner._request_context(context)
        for index, field, expected in ((0, 'action.content', old), (1, 'output', read_output)):
            item = projected['history'][index]
            value = item['action']['content'] if field == 'action.content' else item[field]
            restored = []
            for part in value['history_text_parts']:
                if isinstance(part, str):
                    restored.append(part)
                    continue
                reference = part['history_text_reference']
                target = projected['history'][reference['history_index']]
                self.assertEqual(target['result_id'], reference['result_id'])
                self.assertEqual(target['owner'], item['owner'])
                self.assertEqual(target['task_id'], item['task_id'])
                self.assertEqual(target['action']['path'], item['action']['path'])
                self.assertEqual(reference['field'], 'action.content')
                anchor = target['action']['content']
                self.assertIsInstance(anchor, str)
                restored.append(anchor[reference['start']:reference['end']])
            self.assertEqual(''.join(restored), expected)
            self.assertEqual({k: v for k, v in item.items() if k not in ('action', 'output')},
                             {k: v for k, v in history[index].items() if k not in ('action', 'output')})
        self.assertEqual(projected['history'][-1], history[-1])
        self.assertEqual(projected['private_experiences'], context['private_experiences'])
        self.assertEqual(projected['authorized_artifacts'], context['authorized_artifacts'])
        self.assertEqual(json.dumps(context, ensure_ascii=False), original)
        baseline = dict(projected, history=history)
        baseline.pop('history_text_parts_format')
        self.assertLess(len(json.dumps(projected, ensure_ascii=False)),
                        len(json.dumps(baseline, ensure_ascii=False)) * 0.7)

    def test_source_span_references_do_not_cross_paths_roles_tasks_or_failed_writes(self):
        block = ''.join('value_%s = "unchanged long source text"\n' % i for i in range(70))
        old, latest = '# old\n' + block, '# new\n' + block
        old_action = dict(operation='create', path='app.py', content=old)
        base = dict(source='current_task_tool', owner='analyst', task_id='task',
                    status='succeeded', result_id='first',
                    action=old_action, output='')
        target = dict(base, result_id='last',
                      action=dict(operation='update', path='app.py', content=latest))
        variants = (
            dict(base, owner='reviewer'), dict(base, task_id='other-task'),
            dict(base, source='delegated_tool'), dict(base, status='failed'),
            dict(base, action=dict(old_action, path='other.py')),
            dict(base, action=dict(old_action, path='notes.md')),
            dict(base, action=dict(old_action, content='# short\n')),
            dict(base, action=dict(old_action, content='# unrelated text\n' * 70)),
        )
        runner = Orchestrator(Mock(spec=[]), self.log, FakeExecution)
        for index, item in enumerate(variants):
            with self.subTest(case=index):
                context = dict(task_id='task', workspace_scope={'owner': 'analyst'}, history=[item, target])
                projected = runner._request_context(context)
                self.assertEqual(projected['history'], context['history'])
                self.assertNotIn('history_text_parts_format', projected)

    def test_large_tool_context_is_deduplicated_without_losing_source_or_history(self):
        source = 'print("source remains available")\n' * 600

        class EmptyWriteExecution(FakeExecution):
            def call_tool(self, role, operation, path, content):
                turn = super().call_tool(role, operation, path, content)
                previous = turn.results[0]
                result = TaskResult(
                    previous.task_id, previous.parent_task_id, role, (role,),
                    'task', 'succeeded', 'exit_code=0\nstdout:\n\nstderr:\n', stdout='')
                return Turn(turn.task_id, turn.recipients, turn.channel, turn.status, (result,))

        def finish(context):
            recent = context['history'][-1]
            self.assertEqual(recent['action']['content'], source)
            self.assertEqual(recent['file_effect'], 'created')
            self.assertEqual(recent['owner'], 'analyst')
            self.assertEqual(recent['task_id'], context['task_id'])
            self.assertEqual(recent['source'], 'current_task_tool')
            self.assertEqual(recent['status'], 'succeeded')
            self.assertIn('exit_code=0', recent['output'])
            self.assertEqual(context['latest_tool_result']['history_index'], 0)
            self.assertEqual(context['latest_tool_result']['result_id'], recent['result_id'])
            self.assertEqual(context['workspace_scope']['owner'], 'analyst')
            self.assertFalse(context['workspace_scope']['shared_with_other_roles'])
            original = runner.state['frames'][-1]['context']
            self.assertEqual(original['latest_tool_result'], recent)
            original_size = len(json.dumps(original, ensure_ascii=False))
            projected_size = len(json.dumps(context, ensure_ascii=False))
            self.assertLess(projected_size, original_size * 0.6)
            return dict(action='finish', text='Created the file.',
                        evidence_ids=[recent['result_id']])

        client = ScriptedClient(negotiation() + [ACCEPT,
            dict(action='tool', operation='create', path='app.py', content=source),
            finish])
        runner = Orchestrator(client, self.log, EmptyWriteExecution)
        self.assertEqual(runner.run('Create a script.').status, 'succeeded')
        self.assertEqual(len(FakeExecution.instances[-1].calls), 1)

    def test_repairs_reuse_system_protocol_and_report_decreasing_budget(self):
        client = Mock(spec=['complete'])
        responses = iter([
            '{"action":"finish","text":"done","evidence_ids":[],"extra":true}',
            json.dumps(FINISH)])
        requests = []

        def complete(messages):
            requests.append(json.loads(json.dumps(messages)))
            return next(responses)

        client.complete.side_effect = complete
        runner = Orchestrator(client, self.log, FakeExecution, max_steps=10)
        self.assertEqual(runner.ask('analyst', 'task', ACTION_PROTOCOL, {},
                                  validator=lambda value: runner.validate_action(
                                      value, 'analyst', 0, (), {})), FINISH)
        first_messages, second_messages = requests
        self.assertIn(ACTION_PROTOCOL, second_messages[0]['content'])
        self.assertNotIn(ACTION_PROTOCOL, second_messages[-1]['content'])
        self.assertGreater(len(ACTION_PROTOCOL), len(second_messages[-1]['content']) * 3)
        self.assertEqual(json.loads(first_messages[1]['content'])[
            'execution_budget']['task_steps_remaining'], 10)
        self.assertEqual(json.loads(second_messages[1]['content'])[
            'execution_budget']['task_steps_remaining'], 9)
        self.assertEqual(runner.steps, 2)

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


    def test_protocol_repair_can_create_root_dockerfile(self):
        content = 'FROM python:3.12-slim\nCMD ["python3", "app.py"]\n'
        malformed = dict(action='tool', operation='create', path='Dockerfile',
                         content=content, content_placeholder=None)
        corrected = dict(action='tool', operation='create', path='Dockerfile',
                         content=content)
        turn, runner, _ = self.run_actions(
            negotiation() + [ACCEPT, malformed, corrected, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(len([event for event in runner.events
                              if event['kind'] == 'invalid_response']), 1)
        self.assertEqual(FakeExecution.instances[-1].calls,
                         [('analyst', 'create', 'Dockerfile', content)])


    def test_file_edits_reject_nontext_and_oversized_content_before_execution(self):
        for operation in ('create', 'update'):
            for content in (None, False, 0, [], {}, 'x' * 24001):
                with self.subTest(operation=operation, content_type=type(content).__name__):
                    action = dict(action='tool', operation=operation,
                                  path='data.txt', content=content)
                    turn, _, _ = self.run_actions(negotiation() + [ACCEPT, action, action])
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
        self.assertEqual(client.complete.call_count, 2)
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
        self.assertEqual(child_request['workspace_scope']['owner'], 'reviewer')
        self.assertEqual(child_request['history'], [])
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
        self.assertEqual(runner.steps, 2)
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
