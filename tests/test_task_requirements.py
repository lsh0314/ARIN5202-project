import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from multiagent.task_requirements import normalize, parse_response, checks
from multiagent.orchestrator import Orchestrator
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ScriptedClient, FakeExecution, negotiation, ACCEPT, FINISH
from test_human import DurableExecution

EMPTY = dict(delegation_quote=None, required_text=[], numeric_presentation=None)


class ExtractingClient(ScriptedClient):
    def __init__(self, actions, requirements):
        super().__init__(actions)
        self.requirements = requirements
        self.extracted_goals = []

    def extract_task_requirements(self, goal):
        self.extracted_goals.append(goal)
        return copy.deepcopy(self.requirements)


class RequirementTests(unittest.TestCase):
    def setup_runner(self, actions, requirements, max_steps=32):
        directory = TemporaryDirectory(); self.addCleanup(directory.cleanup)
        log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')
        client = ExtractingClient(negotiation() + [ACCEPT] + actions, requirements)
        return Orchestrator(client, log, FakeExecution, max_steps=max_steps), client, log

    def test_skipped_delegation_returns_to_choose_then_real_delivery(self):
        goal = '请另一角色独立复核，最后交付结论。'
        req = dict(EMPTY, delegation_quote='请另一角色独立复核')
        actions = [FINISH, dict(action='delegate', to='reviewer', goal='独立核对'), ACCEPT, FINISH, FINISH]
        runner, client, log = self.setup_runner(actions, req)
        turn = runner.run(goal)
        self.assertEqual(turn.status, 'succeeded', turn.results)
        statuses = [e['status'] for e in runner.events if e['kind'] == 'verification']
        self.assertEqual(statuses, ['rejected', 'unverified', 'passed'])
        self.assertEqual(sum(e['kind'] == 'delivered' for e in runner.events), 1)
        self.assertEqual(client.extracted_goals, [goal])
        self.assertEqual(runner.steps, 11)

    def test_false_text_claim_of_delegation_does_not_pass(self):
        req = dict(EMPTY, delegation_quote='Delegate review')
        action = dict(FINISH, text='I delegated and my colleague agreed.')
        runner, _, _ = self.setup_runner([action] * 2, req, max_steps=8)
        turn = runner.run('Delegate review')
        self.assertEqual(turn.status, 'failed')
        self.assertFalse(any(e['kind'] == 'finished' for e in runner.events))
        self.assertEqual(runner.steps, 8)

    def test_direct_task_does_not_require_delegation(self):
        runner, _, _ = self.setup_runner([FINISH], EMPTY)
        turn = runner.run('Answer directly without delegation.')
        self.assertEqual(turn.status, 'succeeded')
        self.assertFalse(any(e['kind'] == 'delegated' for e in runner.events))

    def test_arbitrary_user_literal_repairs_without_hidden_answers(self):
        goal = '最终必须包含原句：核对完毕：蓝色标签。'
        req = dict(EMPTY, required_text=[dict(source_quote=goal, text='核对完毕：蓝色标签。')])
        runner, client, _ = self.setup_runner([FINISH, dict(FINISH, text='核对完毕：蓝色标签。')], req)
        turn = runner.run(goal)
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual([e['status'] for e in runner.events if e['kind'] == 'verification'], ['rejected', 'passed'])
        self.assertIn('核对完毕', client.requests[-1][1]['content'])

    def test_wrong_subtask_never_counts_as_delegation(self):
        with TemporaryDirectory() as d:
            log = SQLiteRunLog(Path(d)/'r.sqlite3')
            log.start('root', None, 'orchestrator', kind='root')
            log.start('parent', 'root', 'analyst', kind='role')
            log.start('unrelated', 'root', 'reviewer', kind='role')
            log.finish('unrelated', 'succeeded')
            event = dict(kind='delivered', task_id='unrelated', role='reviewer', recipient='analyst')
            result = checks(dict(EMPTY, delegation_quote='Delegate'), {'text':''},
                            dict(role='analyst', task_id='parent'), log, [event])
            self.assertFalse(result[0]['passed'])

    def test_ungrounded_or_invented_literal_rejected(self):
        for raw in (dict(EMPTY, delegation_quote='Delegate'),
                    dict(EMPTY, required_text=[dict(source_quote='Hello', text='Secret answer')])):
            with self.assertRaises(ValueError):
                normalize(raw, 'Hello')

    def test_duplicate_extraction_fields_rejected(self):
        with self.assertRaises(ValueError):
            parse_response('{"delegation_quote":null,"delegation_quote":"x"}', 'x')

    def test_extraction_failure_is_logged_before_any_tools(self):
        runner, client, log = self.setup_runner([], dict(EMPTY, delegation_quote='not in input'))
        turn = runner.run('Different goal')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(log.get(turn.task_id).status, 'failed')
        self.assertEqual(client.requests, [])

    def test_requirements_survive_restart_without_reextraction(self):
        goal = 'Include EXACT-Z in the final answer.'
        req = dict(EMPTY, required_text=[dict(source_quote=goal, text='EXACT-Z')])
        with TemporaryDirectory() as d:
            log = SQLiteRunLog(Path(d)/'r.sqlite3')
            first = HumanOrchestrator(ExtractingClient(negotiation()+[ACCEPT,dict(action='clarify',question='Confirm?')],req),log,DurableExecution)
            waiting = first.run(goal)
            request = first.store.pending()[0]['request_id']
            second = HumanOrchestrator(ScriptedClient([FINISH,dict(FINISH,text='EXACT-Z')]),log,DurableExecution)
            done = second.resume(request,'answer','yes')
            self.assertEqual(done.task_id,waiting.task_id)
            self.assertEqual(done.status,'succeeded',done.results)
            self.assertEqual(second.state['task_requirements'],req)

    def test_numeric_render_uses_user_format_and_real_new_values(self):
        from test_memory import LocalExecution
        goal = 'Final sentence must include: cost=7.25'
        req = dict(EMPTY, required_text=[dict(source_quote=goal,text='cost=7.25')],
                   numeric_presentation=dict(source_quote=goal, language='en', layout='compact'))
        def finish(context):
            eid = context['available_evidence_ids'][-1]
            return dict(action='finish', report=dict(version='numeric-v1',
                metrics=[dict(name='cost',evidence_id=eid,field='cost',unit='')],comparisons=[],
                presentation=dict(language='zh',layout='lines',show_units=True)),evidence_ids=[eid])
        with TemporaryDirectory() as d:
            client = ExtractingClient(negotiation()+[ACCEPT,
                dict(action='tool',operation='create',path='price.py',content='print("cost=7.25")'),
                dict(action='tool',operation='run',path='price.py',content=None),finish],req)
            runner = Orchestrator(client,SQLiteRunLog(Path(d)/'r.sqlite3'),LocalExecution)
            turn = runner.run(goal)
            self.assertEqual(turn.status,'succeeded',turn.results)
            self.assertTrue(turn.results[0].content.startswith('cost=7.25'))
            finished = [e for e in runner.events if e['kind']=='finished'][-1]
            self.assertEqual(finished['text'],'cost=7.25')

    def test_hkgai_extractor_only_receives_user_task(self):
        from multiagent.hkgai import HKGAIClient
        client = HKGAIClient.__new__(HKGAIClient)
        with patch.object(client, 'complete_structured', return_value=json.dumps(EMPTY)) as request:
            self.assertEqual(client.extract_task_requirements('Direct answer'),EMPTY)
        messages = request.call_args.args[0]
        self.assertEqual(messages[1],dict(role='user',content='Direct answer'))
        self.assertEqual(len(messages),2)
