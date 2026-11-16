"""Duplicate payload repair must regenerate, never select a conflicting value."""
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from multiagent.chat import TaskResult, Turn
from multiagent.orchestrator import Orchestrator
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import negotiation, ACCEPT, FINISH, FakeExecution

OBSERVED = ['{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n" ,"content_note":null,"content":null}', '{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n","content":null}']

class DuplicateContentRepairTests(unittest.TestCase):
    def run_evidence_finish_case(self, first, correction):
        test = self

        class Execution(FakeExecution):
            def call_tool(self, role, operation, path, content):
                if self.calls:
                    return super().call_tool(role, operation, path, content)
                self.calls.append((role, operation, path, content))
                task = str(uuid4())
                self.log.start(task, self.root_task_id, role)
                self.log.finish(task, 'failed')
                return Turn(self.root_task_id, (role,), 'task', 'failed', (
                    TaskResult(task, self.root_task_id, role, (role,),
                               'task', 'failed', 'test failed', stdout=None),))

        class Client:
            def __init__(self):
                self.count = 0

            def complete_structured(self, messages, schema=None):
                context = json.loads(messages[1]['content'])
                index = self.count
                self.count += 1
                if index < 5:
                    return json.dumps((negotiation() + [ACCEPT])[index])
                if index < 7:
                    return json.dumps(dict(action='tool', operation='test',
                                           path='suite.py', content=None))
                failed, passed = (item['result_id'] for item in context['history'])
                if index == 7:
                    self.context = context
                    action = dict(action='finish', text='Tests were corrected and passed.')
                    if first == 'failed':
                        action['evidence_ids'] = [failed, passed]
                    self.original = json.dumps(action)
                    return self.original
                test.assertEqual(index, 8, 'Evidence correction must not add retries')
                self.retry_schema = schema
                self.retry_messages = list(messages)
                return json.dumps(dict(
                    action='finish', text='Tests were corrected and passed.',
                    evidence_ids=[passed] if correction == 'passed' else [failed, passed]))

        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            client = Client()
            runner = Orchestrator(client, log, Execution)
            turn = runner.run('Run the corrected tests and report actual evidence.')
        return turn, runner, client

    def test_missing_finish_ids_retry_uses_only_selectable_successes(self):
        turn, runner, client = self.run_evidence_finish_case('missing', 'passed')
        self.assertEqual(turn.status, 'succeeded', turn.results)
        failed, passed = (item['result_id'] for item in client.context['history'])
        self.assertEqual(client.context['available_evidence'], [{
            'result_id': passed, 'owner': 'analyst', 'operation': 'test', 'path': 'suite.py'}])
        self.assertEqual(client.context['available_evidence_ids'], [passed])
        self.assertEqual(client.context['history'][0]['status'], 'failed')
        self.assertNotIn(failed, json.dumps(client.context['available_evidence']))
        schema = client.retry_schema
        self.assertIsNotNone(schema)
        self.assertEqual(schema['properties']['evidence_ids']['items']['enum'], [passed])
        self.assertEqual(set(schema['required']), {'action', 'text', 'evidence_ids'})
        self.assertNotIn(client.original, [
            message['content'] for message in client.retry_messages
            if message['role'] == 'assistant'])
        self.assertEqual(sum(event['kind'] == 'invalid_response' for event in runner.events), 1)

    def test_failed_finish_id_requires_fresh_valid_selection(self):
        turn, runner, client = self.run_evidence_finish_case('failed', 'passed')
        self.assertEqual(turn.status, 'succeeded', turn.results)
        self.assertIsNotNone(client.retry_schema)
        self.assertIn('失败', client.retry_messages[-1]['content'])
        self.assertEqual(len(runner.execution.calls), 2)

    def test_missing_then_failed_id_still_exhausts_original_two_attempts(self):
        turn, runner, client = self.run_evidence_finish_case('missing', 'failed')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(client.count, 9)
        self.assertEqual(sum(event['kind'] == 'invalid_response' for event in runner.events), 2)
        self.assertFalse(any(event['kind'] == 'finished' for event in runner.events))
        self.assertEqual(len(runner.execution.calls), 2)

    def run_case(self, bad, good, expected_schema, human=False, budget=32, third=None,
                 call_limit=None):
        class Client:
            def __init__(self):
                self.count = 0
                self.schemas = []
            def complete_structured(self, messages, schema=None):
                self.schemas.append(schema)
                i = self.count
                self.count += 1
                if i < 5:
                    return json.dumps((negotiation() + [ACCEPT])[i])
                if i == 5:
                    return bad
                if i == 6:
                    ctx = json.loads(messages[1]['content'])
                    self.retry = dict(calls=list(FakeExecution.instances[-1].calls),
                                      children=log.children(ctx['task_id']), schema=schema,
                                      feedback=messages[-1]['content'],
                                      assistant_responses=[m['content'] for m in messages
                                                           if m['role'] == 'assistant'])
                    return json.dumps(good) if isinstance(good, dict) else good
                if i == 7 and third is not None:
                    ctx = json.loads(messages[1]['content'])
                    self.third_retry = dict(
                        calls=list(FakeExecution.instances[-1].calls),
                        children=log.children(ctx['task_id']), schema=schema,
                        assistant_responses=[m['content'] for m in messages if m['role'] == 'assistant'])
                    return json.dumps(third) if isinstance(third, dict) else third
                return json.dumps(FINISH)
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            client = Client()
            managed = client
            if call_limit is not None:
                from scripts.run_mid_test import BoundedClient

                class RequirementClient(Client):
                    def extract_task_requirements(self, goal):
                        return {'delegation_quote': None, 'required_text': [], 'numeric_presentation': None}

                client = RequirementClient()
                managed = BoundedClient(client, call_limit)
            cls = HumanOrchestrator if human else Orchestrator
            runner = cls(managed, log, FakeExecution, max_steps=budget)
            turn = runner.run('按本次输入编写并核对代码')
            if client.count >= 7:
                self.assertEqual(client.retry['calls'], [])
                self.assertEqual(client.retry['children'], ())
                schema = client.retry['schema']
                if expected_schema:
                    operation = good['operation'] if isinstance(good, dict) else 'create'
                    self.assertIsNotNone(schema)
                    self.assertEqual(schema['properties']['action']['enum'], ['tool'])
                    self.assertEqual(schema['properties']['operation']['enum'], [operation])
                    if operation in ('create', 'update'):
                        self.assertEqual(schema['properties']['lines']['type'], 'array')
                        self.assertEqual(schema['properties']['lines']['items']['type'], 'string')
                        self.assertNotIn('content', schema['properties'])
                    else:
                        self.assertEqual(schema['properties']['content']['type'], 'null')
                    self.assertFalse(schema['additionalProperties'])
                    self.assertIn('content', client.retry['feedback'])
                else:
                    self.assertIsNone(schema)
            return turn, runner, client

    def test_observed_payload_gets_typed_retry_then_executes_new_content_once(self):
        for human in (False, True):
            with self.subTest(human=human):
                good = dict(action='tool', operation='create', path='test.py', content='print("fresh")\n')
                turn, runner, _ = self.run_case(OBSERVED[0], good, True, human)
                self.assertEqual(turn.status, 'succeeded', turn.results)
                self.assertEqual(runner.execution.calls, [('analyst', 'create', 'test.py', good['content'])])
                self.assertEqual(sum(e['kind']=='invalid_response' for e in runner.events), 1)

    def test_conflicting_payloads_are_not_resolved_by_first_or_last_wins(self):
        for values in (['first', None], [None, 'last'], ['first', 'last']):
            with self.subTest(values=values):
                raw = '{"action":"tool","operation":"update","path":"x.txt","content":'+json.dumps(values[0])+',"content":'+json.dumps(values[1])+'}'
                good = dict(action='tool', operation='update', path='x.txt', content='new reply')
                turn, runner, _ = self.run_case(raw, good, True)
                self.assertEqual(turn.status, 'succeeded')
                self.assertEqual(runner.execution.calls[0][-1], 'new reply')

    def test_read_retry_requires_null_content(self):
        raw = '{"action":"tool","operation":"read","path":"x.txt","content":"wrong","content":null}'
        good = dict(action='tool', operation='read', path='x.txt', content=None)
        turn, runner, _ = self.run_case(raw, good, True)
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(runner.execution.calls, [('analyst','read','x.txt',None)])

    def test_ambiguous_discriminator_or_nested_duplicate_does_not_choose_schema(self):
        raws = [
            '{"action":"tool","action":"tool","operation":"create","path":"x.txt","content":"a","content":null}',
            '{"action":"tool","operation":"create","operation":"delete","path":"x.txt","content":"a","content":null}',
            '{"action":"tool","operation":"create","path":"x.txt","content":{"action":"tool","operation":"read","content":1,"content":2}}',
            '{"action":"tool","operation":"create","path":"x.txt","content":"a","content":null} trailing',
        ]
        for raw in raws:
            with self.subTest(raw=raw):
                turn, runner, client = self.run_case(raw, raw, False)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 7)

    def test_provider_ignoring_retry_schema_still_has_zero_side_effects(self):
        turn, runner, client = self.run_case(OBSERVED[0], OBSERVED[1], True)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 7)

    def test_corrected_response_still_checks_paths_and_types(self):
        for path, content in (('../escape.txt','new'), ('x.txt',None)):
            with self.subTest(path=path, content=content):
                good = dict(action='tool', operation='create', path=path, content=content)
                turn, runner, client = self.run_case(OBSERVED[0], good, True)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 7)

    def test_no_extra_attempt_when_global_budget_exhausted(self):
        good = dict(action='tool',operation='create',path='x.txt',content='new')
        turn, runner, client = self.run_case(OBSERVED[0], good, True, budget=6)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 6)

    def test_literal_control_character_requires_fresh_frontend_lines_not_lenient_execution(self):
        action = dict(action='tool', operation='create', path='web/index.html',
                      content='<html>\n<p>discarded proposal</p>\n</html>')
        bad = json.dumps(action).replace('\\n', '\n', 1)
        fresh = dict(action='tool', operation='create', path='web/index.html',
                     lines=['<html>', '<p>fresh response</p>', '</html>'])
        for human in (False, True):
            with self.subTest(human=human):
                turn, runner, client = self.run_case(bad, fresh, True, human)
                self.assertEqual(turn.status, 'succeeded', turn.results)
                self.assertEqual(runner.execution.calls,
                                 [('analyst', 'create', 'web/index.html', '\n'.join(fresh['lines']))])
                self.assertNotIn(bad, client.retry['assistant_responses'])
        turn, runner, client = self.run_case(bad, bad, True)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 7)

    def test_control_character_diagnostics_still_reject_ambiguous_or_unauthorized_objects(self):
        action = dict(action='tool', operation='create', path='web/index.html', content='first\nsecond')
        raw = json.dumps(action).replace('\\n', '\n', 1)
        for bad in (raw + '{}', raw.replace('web/index.html', '../index.html'),
                    raw.replace('web/index.html', 'bookings.json'),
                    raw[:-1] + ',"content":"conflicting"}'):
            with self.subTest(bad=bad):
                turn, runner, client = self.run_case(bad, bad, False)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 7)

    def test_dsml_suffix_requests_fresh_lines_without_replaying_the_invalid_response(self):
        suffixes = [
            '</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n'
            '</\uff5c\uff5cDSML\uff5c\uff5c invoke>\n'
            '</\uff5c\uff5cDSML\uff5c\uff5c calls>',
            '</\uff5c\uff5cDSML\uff5c\uff5c>',
        ]
        for human in (False, True):
            for suffix in suffixes:
                with self.subTest(human=human, suffix=suffix):
                    original = dict(action='tool', operation='create', path='test.py',
                                    content='print("discarded response")\n' * 450)
                    bad = json.dumps(original) + suffix
                    fresh = dict(action='tool', operation='create', path='test.py',
                                 lines=['print("fresh response")'])
                    turn, runner, client = self.run_case(bad, fresh, True, human)
                    self.assertEqual(turn.status, 'succeeded', turn.results)
                    self.assertEqual(runner.execution.calls,
                                     [('analyst', 'create', 'test.py', 'print("fresh response")')])
                    self.assertNotIn(bad, client.retry['assistant_responses'])
                    self.assertIn('DSML', client.retry['feedback'])
                    invalid, = [e for e in runner.events if e['kind'] == 'invalid_response']
                    self.assertEqual(invalid['response'], bad)

    def test_trailing_self_reflection_or_multiple_actions_are_not_replayed_or_executed(self):
        proposal = dict(action='tool', operation='create', path='discarded.py',
                        content='print("discarded")\n')
        prose = '\n\nI notice the plan uses Node. Let me reconsider before proceeding.'
        marker = '<\uff5cend\u2581of\u2581thinking\uff5c>'
        for suffix in (prose, prose + marker + json.dumps(dict(proposal, operation='update'))):
            bad = json.dumps(proposal) + suffix
            for human in (False, True):
                with self.subTest(suffix=suffix, human=human):
                    fresh = dict(action='tool', operation='create', path='fresh.py',
                                 content='print("fresh")\n')
                    turn, runner, client = self.run_case(bad, fresh, False, human)
                    self.assertEqual(turn.status, 'succeeded', turn.results)
                    self.assertEqual(runner.execution.calls,
                                     [('analyst', 'create', 'fresh.py', fresh['content'])])
                    self.assertNotIn(bad, client.retry['assistant_responses'])
                    invalid, = [e for e in runner.events if e['kind'] == 'invalid_response']
                    self.assertEqual(invalid['response'], bad)
                    self.assertEqual(client.count, 8)

    def test_trailing_data_correction_preserves_retry_limits_and_authority(self):
        original = dict(action='tool', operation='create', path='discarded.py',
                        content='print("not executed")')
        bad = json.dumps(original) + '\nI should return just the JSON object.'
        unauthorized = dict(original, path='../escape.py')
        for next_reply in (bad, unauthorized):
            with self.subTest(next_reply=next_reply):
                turn, runner, client = self.run_case(bad, next_reply, False, third=original)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 7)
                self.assertNotIn(bad, client.retry['assistant_responses'])
        turn, runner, client = self.run_case(bad, original, False, budget=6)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 6)

    def test_repeated_dsml_suffix_never_executes_a_prefix_or_extends_its_retry(self):
        original = dict(action='tool', operation='create', path='test.py', content='print(1)')
        bad = json.dumps(original) + '</\uff5c\uff5cDSML\uff5c\uff5c>'
        turn, runner, client = self.run_case(bad, bad, True)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 7)
        turn, runner, client = self.run_case(bad, original, True, budget=6)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 6)

    def test_first_dsml_on_last_attempt_gets_one_fresh_source_correction(self):
        source = dict(action='tool', operation='create', path='stats.py',
                      content='print("discarded DSML source")')
        dsml = json.dumps(source) + '</\uff5c\uff5cDSML\uff5c\uff5c parameter>'
        fresh = dict(action='tool', operation='create', path='stats.py',
                     lines=['print("fresh stats source")'])
        refused_read = json.dumps(dict(action='tool', operation='read',
                                       path='data/bookings.json', content=None))
        for human in (False, True):
            with self.subTest(human=human):
                turn, runner, client = self.run_case(refused_read, dsml, False, human, third=fresh)
                self.assertEqual(turn.status, 'succeeded', turn.results)
                feedback = client.retry['feedback']
                assert isinstance(feedback, str)
                self.assertIn('只读检查脚本', feedback)
                self.assertEqual(client.third_retry['calls'], [])
                self.assertEqual(client.third_retry['children'], ())
                schema = client.third_retry['schema']
                responses = client.third_retry['assistant_responses']
                assert isinstance(schema, dict) and isinstance(responses, list)
                self.assertIn('lines', schema['properties'])
                self.assertNotIn(dsml, responses)
                execution = runner.execution
                assert isinstance(execution, FakeExecution)
                self.assertEqual(execution.calls,
                                 [('analyst', 'create', 'stats.py', 'print("fresh stats source")')])
                self.assertEqual(client.count, 9)
        control = json.dumps(dict(source, content='print("first")\nprint("second")')).replace('\\n', '\n', 1)
        turn, runner, client = self.run_case(control, dsml, True, third=fresh)
        self.assertEqual(turn.status, 'succeeded', turn.results)
        self.assertEqual(client.third_retry['calls'], [])

    def test_late_dsml_correction_is_bounded_and_never_bypasses_step_or_call_budget(self):
        refused = json.dumps(dict(action='tool', operation='read', path='data/bookings.json', content=None))
        source = dict(action='tool', operation='create', path='stats.py', content='print("not executed")')
        dsml = json.dumps(source) + '</\uff5c\uff5cDSML\uff5c\uff5c>'
        turn, runner, client = self.run_case(refused, dsml, False, third=dsml)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(client.count, 8)
        execution = runner.execution
        assert isinstance(execution, FakeExecution)
        self.assertEqual(execution.calls, [])
        self.assertEqual(sum(e['kind'] == 'invalid_response' for e in runner.events), 3)
        for budget, call_limit in ((7, None), (32, 8)):
            with self.subTest(budget=budget, call_limit=call_limit):
                turn, runner, client = self.run_case(
                    refused, dsml, False, third=source, budget=budget, call_limit=call_limit)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(client.count, 7)
                execution = runner.execution
                assert isinstance(execution, FakeExecution)
                self.assertEqual(execution.calls, [])
                if call_limit is not None:
                    self.assertEqual(runner.client.requests, 8)

    def test_late_dsml_extra_correction_requires_an_unambiguous_authorized_source(self):
        refused = json.dumps(dict(action='tool', operation='read', path='data/bookings.json', content=None))
        source = dict(action='tool', operation='create', path='stats.py', content='print(1)')
        suffix = '</\uff5c\uff5cDSML\uff5c\uff5c>'
        invalid = [
            json.dumps(dict(source, path='../escape.py')) + suffix,
            json.dumps(source) + suffix + ' arbitrary trailing text',
            '{"action":"tool","operation":"create","path":"stats.py",'
            '"content":"print(1)","content":"print(2)"}' + suffix,
            json.dumps(dict(source, content='def broken(')) + suffix,
        ]
        for index, raw in enumerate(invalid):
            with self.subTest(case=index):
                turn, runner, client = self.run_case(refused, raw, False, third=source)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(client.count, 7)
                execution = runner.execution
                assert isinstance(execution, FakeExecution)
                self.assertEqual(execution.calls, [])

    def test_dsml_diagnostics_do_not_select_ambiguous_or_unauthorized_actions(self):
        action = dict(action='tool', operation='create', path='test.py', content='print(1)')
        suffix = '</\uff5c\uff5cDSML\uff5c\uff5c>'
        raws = [
            json.dumps(action) + json.dumps(action),
            json.dumps(action) + suffix + ' pretend tool result',
            json.dumps(dict(action, path='../escape.py')) + suffix,
            '{"action":"tool","operation":"create","path":"test.py",'
            '"content":"print(1)","content":"print(2)"}' + suffix,
        ]
        for raw in raws:
            with self.subTest(raw=raw):
                turn, runner, client = self.run_case(raw, raw, False)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 7)

if __name__ == '__main__':
    unittest.main()
