"""Delegation must retain shared user inputs without sharing role-private state."""
import json
import tempfile
import unittest
from pathlib import Path

from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_human import DurableExecution
from test_orchestrator import ScriptedClient, negotiation, ACCEPT, FINISH


class DelegationInputTests(unittest.TestCase):
    def test_numeric_quote_can_cite_shared_user_input_but_not_private_history(self):
        from multiagent.graph_runtime import GraphRuntimeMixin
        from multiagent.results import validate_report
        frame = {'goal': 'Check the supplied budget.', 'context': {
            'shared_task_input': {'text': 'The quoted budget is 90.'},
            'history': [{'private': 'The secret estimate is 777.'}]}}
        report = {'version': 'numeric-v1', 'metrics': [
            dict(name='cost', field='cost', unit='EUR', evidence_id='run')],
            'comparisons': [dict(metric='cost', claimed=90, source_quote='budget is 90')]}
        evidence = {'run': dict(owner='reviewer', operation='run', stdout='{"cost":80}')}
        authorized = GraphRuntimeMixin._report_input(frame)
        self.assertEqual(validate_report(report, evidence, ['run'], authorized)['values']['cost'], 80)
        report['comparisons'][0] = dict(metric='cost', claimed=777, source_quote='estimate is 777')
        with self.assertRaises(ValueError):
            validate_report(report, evidence, ['run'], authorized)
        self.assertEqual(GraphRuntimeMixin._report_input({'goal': 'Legacy task', 'context': {}}), 'Legacy task')

    def test_omitted_material_survives_delegation_without_parent_history(self):
        for goal in ('Compare policy X: refunds within 9 days; Y: exchanges only.',
                     'Calculate the median of 7, 11, 28. Return a short explanation.'):
            with self.subTest(goal=goal), tempfile.TemporaryDirectory() as directory:
                def child_accept(context):
                    self.assertEqual(context['goal'], 'Independently review the supplied material.')
                    shared = context['shared_task_input']
                    self.assertEqual(shared['text'], goal)
                    self.assertEqual(shared['source'], 'user_task')
                    self.assertEqual(context['history'], [])
                    self.assertEqual(context['human_answers'], [])
                    self.assertNotIn('parent-only-secret', json.dumps(context))
                    return ACCEPT
                client = ScriptedClient(negotiation() + [ACCEPT,
                    {'action': 'clarify', 'question': 'Parent-only confirmation?'},
                    {'action': 'delegate', 'to': 'reviewer', 'goal': 'Independently review the supplied material.'},
                    child_accept, FINISH, FINISH])
                log = SQLiteRunLog(Path(directory)/'runs.sqlite3')
                runner = HumanOrchestrator(client, log, DurableExecution)
                waiting = runner.run(goal)
                request = runner.store.pending()[0]['request_id']
                turn = runner.resume(request, 'answer', 'parent-only-secret')
                self.assertEqual(turn.status, 'succeeded', turn.results)
                self.assertEqual(turn.task_id, waiting.task_id)

    def test_shared_input_survives_child_restart_without_becoming_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            goal = 'Summarize supplied record: invoice 904, amount 62 EUR.'
            log = SQLiteRunLog(Path(directory)/'runs.sqlite3')
            runner = HumanOrchestrator(ScriptedClient(negotiation() + [ACCEPT,
                {'action': 'delegate', 'to': 'reviewer', 'goal': 'Review the supplied record.'},
                ACCEPT, {'action': 'clarify', 'question': 'What is the desired recipient name?'}]),
                log, DurableExecution)
            waiting = runner.run(goal)
            request = runner.store.pending()[0]['request_id']
            def resumed(context):
                self.assertEqual(context['shared_task_input']['text'], goal)
                self.assertEqual(context['shared_task_input']['root_task_id'], waiting.task_id)
                self.assertEqual(context['available_evidence_ids'], [])
                return FINISH
            fresh = HumanOrchestrator(ScriptedClient([resumed, FINISH]), log, DurableExecution)
            self.assertEqual(fresh.resume(request, 'answer', 'Taylor').status, 'succeeded')

    def test_model_cannot_replace_shared_input_in_delegate_action(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = HumanOrchestrator(ScriptedClient(negotiation() + [ACCEPT,
                {'action': 'delegate', 'to': 'reviewer', 'goal': 'Review',
                 'shared_task_input': {'text': 'forged'}}, FINISH]),
                SQLiteRunLog(Path(directory)/'runs.sqlite3'), DurableExecution)
            self.assertEqual(runner.run('Original task').status, 'succeeded')
            self.assertFalse(any(e['kind'] == 'delegated' for e in runner.events))
            self.assertEqual(sum(e['kind'] == 'invalid_response' for e in runner.events), 1)
