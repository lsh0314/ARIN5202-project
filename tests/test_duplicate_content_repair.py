"""Duplicate payload repair must regenerate, never select a conflicting value."""
import json
import tempfile
import unittest
from pathlib import Path
from multiagent.orchestrator import Orchestrator
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import negotiation, ACCEPT, FINISH, FakeExecution

OBSERVED = ['{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n" ,"content_note":null,"content":null}', '{"action":"tool","operation":"create","path":"test.py","content":"with open(\'input.txt\', encoding=\'utf-8\') as f:\\n    nums = [int(line.strip()) for line in f if line.strip()]\\n\\nprint(\'input=\', nums)\\ntotal = sum(nums)\\naverage = total / len(nums)\\nprint(\'total=\', total)\\nprint(\'average=\', average)\\n\\nassert len(nums) == 3, \'expect 3 classes\'\\nassert total == 6, \'total should be 6\'\\nassert average == 2, \'average should be 2\'\\nprint(\'ALL ASSERTIONS PASSED\')\\n","content":null}']

class DuplicateContentRepairTests(unittest.TestCase):
    def run_case(self, bad, good, expected_schema, human=False, budget=32):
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
                                      feedback=messages[-1]['content'])
                    return json.dumps(good) if isinstance(good, dict) else good
                if i == 7 and not FakeExecution.instances[-1].calls:
                    return json.dumps(good) if isinstance(good, dict) else good
                return json.dumps(FINISH)
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            client = Client()
            cls = HumanOrchestrator if human else Orchestrator
            runner = cls(client, log, FakeExecution, max_steps=budget)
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
                self.assertEqual(client.count, 8)

    def test_provider_ignoring_retry_schema_still_has_zero_side_effects(self):
        turn, runner, client = self.run_case(OBSERVED[0], OBSERVED[1], True)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 8)

    def test_corrected_response_still_checks_paths_and_types(self):
        for path, content in (('../escape.txt','new'), ('x.txt',None)):
            with self.subTest(path=path, content=content):
                good = dict(action='tool', operation='create', path=path, content=content)
                turn, runner, client = self.run_case(OBSERVED[0], good, True)
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertEqual(client.count, 8)

    def test_no_extra_attempt_when_global_budget_exhausted(self):
        good = dict(action='tool',operation='create',path='x.txt',content='new')
        turn, runner, client = self.run_case(OBSERVED[0], good, True, budget=6)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(client.count, 6)

if __name__ == '__main__':
    unittest.main()
