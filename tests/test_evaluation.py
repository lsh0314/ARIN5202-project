import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from multiagent.chat import TaskResult, Turn
from multiagent.__main__ import main as cli_main
from multiagent.evaluation import EvaluationBatch, evaluate_batch, load_batch, rescore_file
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.orchestrator import DuplicateJSONField
from multiagent.runlog import SQLiteRunLog
from test_human import DurableExecution
from test_orchestrator import ACCEPT, ScriptedClient, negotiation


class SteppingClock:
    def __init__(self):
        self.value = datetime(2026, 11, 12, tzinfo=timezone.utc)

    def __call__(self):
        value = self.value
        self.value += timedelta(seconds=1)
        return value


class FixtureRunner:
    def __init__(self, run_log, fixture):
        self.log = run_log
        self.fixture = fixture
        self.events = []
        self.state = {}

    def run(self, goal):
        root = self.fixture['root']
        self.state = {'root_id': root}
        self.log.start(root, None, 'orchestrator', kind='root')
        self.events.append({'kind': 'started', 'task_id': root})
        if self.fixture.get('crash'):
            child = root + '-role'
            self.log.start(child, root, 'analyst', kind='role')
            raise RuntimeError('fixture crash')

        children = []
        for index, status in enumerate(self.fixture['roles']):
            child = '%s-role-%s' % (root, index)
            self.log.start(child, root if index == 0 else children[0],
                           'analyst' if index == 0 else 'reviewer', kind='role')
            self.log.finish(child, status)
            self.events.append({
                'kind': 'finished', 'task_id': child,
                'role': 'analyst' if index == 0 else 'reviewer',
                'recipient': 'human' if index == 0 else 'analyst',
                'text': self.fixture['answer'] if index == 0 else 'reviewed',
                'evidence': {},
            })
            children.append(child)
        for index, status in enumerate(self.fixture.get('tools', [])):
            tool = '%s-tool-%s' % (root, index)
            parent = children[0] if children else root
            self.log.start(tool, parent, 'analyst', kind='tool')
            self.log.finish(tool, status)
        self.log.finish(root, self.fixture['status'])
        result = TaskResult(root, None, 'analyst', ('human',), 'task',
                            self.fixture['status'], self.fixture['answer'])
        return Turn(root, ('analyst',), 'task', self.fixture['status'], (result,))


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = SQLiteRunLog(Path(self.temp.name) / 'runs.sqlite3', clock=SteppingClock())

    def test_batch_scores_known_roots_and_excludes_tool_tasks(self):
        batch = EvaluationBatch.model_validate({
            'version': 1,
            'cases': [
                {'id': 'right', 'goal': 'first goal',
                 'expected_answer_contains': ['correct-one'],
                 'role_expectations': {
                     'reviewer': {'expected_answer_contains': ['reviewed']}}},
                {'id': 'wrong-answer', 'goal': 'second goal',
                 'expected_answer_contains': ['correct-two'],
                 'role_expectations': {
                     'analyst': {'expected_answer_contains': ['wrong']},
                     'reviewer': {'expected_answer_contains': ['reviewed']}}},
            ],
        })
        fixtures = iter([
            {'root': 'root-one', 'status': 'succeeded', 'answer': 'correct-one',
             'roles': ['succeeded', 'failed'], 'tools': ['succeeded']},
            {'root': 'root-two', 'status': 'succeeded', 'answer': 'wrong',
             'roles': ['succeeded', 'succeeded'], 'tools': ['failed']},
        ])
        report = evaluate_batch(
            batch, self.log,
            lambda case: FixtureRunner(self.log, next(fixtures)))

        self.assertEqual(report['summary']['root_tasks'],
                         {'succeeded': 1, 'total': 2, 'completion_rate': 0.5})
        self.assertEqual(report['summary']['role_tasks'],
                         {'succeeded': 3, 'total': 4, 'completion_rate': 0.75, 'unverified': 0})
        self.assertEqual(report['summary']['tool_tasks_excluded'], 2)
        self.assertFalse(report['cases'][1]['succeeded'])
        self.assertEqual(report['cases'][1]['failure'],
                         'Final delivery did not satisfy trusted expectations')
        self.assertGreater(report['summary']['total_duration_seconds'], 0)
        self.assertTrue(all(case['duration_seconds'] is not None for case in report['cases']))

    def test_tool_output_in_turn_cannot_stand_in_for_missing_final_explanation(self):
        batch = {'cases': [{'id': 'explanation', 'goal': 'explain the result',
                            'expected_answer_contains': ['required conclusion']}]}

        class OutputOnlyRunner(FixtureRunner):
            def run(self, goal):
                turn = super().run(goal)
                result = TaskResult(turn.task_id, None, 'analyst', ('human',), 'task',
                                    'succeeded', 'omitted\nTool stdout: required conclusion')
                return Turn(turn.task_id, ('analyst',), 'task', 'succeeded', (result,))

        report = evaluate_batch(batch, self.log, lambda case: OutputOnlyRunner(
            self.log, {'root': 'output-only', 'roles': ['succeeded'],
                       'status': 'succeeded', 'answer': 'omitted'}))
        self.assertFalse(report['cases'][0]['succeeded'])

    def test_succeeded_role_with_wrong_answer_is_not_scored_correct(self):
        report = evaluate_batch(
            {'cases': [{'id': 'wrong', 'goal': 'answer',
                        'expected_answer_contains': ['correct']}]},
            self.log, lambda case: FixtureRunner(self.log, {
                'root': 'wrong-role', 'roles': ['succeeded', 'succeeded'],
                'status': 'succeeded', 'answer': 'wrong'}))
        self.assertEqual(report['summary']['role_tasks']['succeeded'], 0)
        self.assertEqual(report['summary']['role_tasks']['total'], 2)

    def test_crash_is_a_failed_root_and_role_with_terminal_duration(self):
        batch = EvaluationBatch.model_validate({
            'version': 1,
            'cases': [{'id': 'crash', 'goal': 'will crash',
                       'expected_answer_contains': ['never returned']}],
        })
        report = evaluate_batch(
            batch, self.log,
            lambda case: FixtureRunner(self.log, {'root': 'crashed-root', 'crash': True}))

        case = report['cases'][0]
        root = self.log.get('crashed-root')
        role, = self.log.children('crashed-root')
        self.assertFalse(case['succeeded'])
        self.assertEqual(case['status'], 'failed')
        self.assertEqual(case['failure'], 'RuntimeError: fixture crash')
        self.assertEqual(root.status, 'failed')
        self.assertIsNotNone(root.ended_at)
        self.assertGreaterEqual(root.duration_seconds, 0)
        self.assertEqual((role.kind, role.status), ('role', 'failed'))

    def test_trusted_verification_policy_is_required_when_configured(self):
        batch = EvaluationBatch.model_validate({
            'version': 1,
            'cases': [{
                'id': 'policy',
                'goal': 'check the result',
                'verification_policy': {
                    'version': 1,
                    'scope': 'root',
                    'rules': [{'id': 'contains_result', 'kind': 'text_contains',
                               'value': 'validated'}],
                },
            }],
        })

        class VerifiedFixtureRunner(FixtureRunner):
            def run(self, goal):
                turn = super().run(goal)
                self.events.append({'kind': 'finished', 'recipient': 'human',
                                    'verification_status': 'passed'})
                return turn

        report = evaluate_batch(
            batch, self.log,
            lambda case: VerifiedFixtureRunner(self.log, {
                'root': 'verified-root', 'status': 'succeeded', 'answer': 'validated',
                'roles': ['succeeded']}))
        self.assertTrue(report['cases'][0]['succeeded'])
        self.assertEqual(report['cases'][0]['verification_status'], 'passed')

    def test_cli_writes_new_report_and_refuses_to_overwrite(self):
        cases_path = Path(self.temp.name) / 'cases.json'
        report_path = Path(self.temp.name) / 'report.json'
        cases_path.write_text(json.dumps({
            'version': 1,
            'cases': [{'id': 'cli', 'goal': 'run fixture',
                       'expected_answer_contains': ['complete']}],
        }), encoding='utf-8')

        class CliFixtureRunner:
            def __init__(self, client, run_log, **kwargs):
                self.log = run_log
                self.events = []

            def run(self, goal):
                self.log.start('cli-root', None, 'orchestrator', kind='root')
                self.log.start('cli-lead', 'cli-root', 'analyst', kind='role')
                self.log.finish('cli-lead', 'succeeded')
                self.log.finish('cli-root', 'succeeded')
                self.events.append({
                    'kind': 'finished', 'task_id': 'cli-lead', 'role': 'analyst',
                    'recipient': 'human', 'text': 'complete', 'evidence': {}})
                result = TaskResult('cli-root', None, 'analyst', ('human',), 'task',
                                    'succeeded', 'complete')
                return Turn('cli-root', ('analyst',), 'task', 'succeeded', (result,))

            def save_trace(self, path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture trace', encoding='utf-8')

        with patch('multiagent.__main__.load_env'), \
                patch('multiagent.__main__.HKGAIClient'), \
                patch('multiagent.human_orchestrator.HumanOrchestrator', CliFixtureRunner), \
                patch('multiagent.runlog.SQLiteRunLog', return_value=self.log), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main([
                '--evaluate', str(cases_path), '--evaluation-report', str(report_path)]), 0)
            saved = json.loads(report_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['summary']['root_tasks']['completion_rate'], 1.0)
            self.assertEqual(cli_main([
                '--evaluate', str(cases_path), '--evaluation-report', str(report_path)]), 1)

    def test_batch_input_rejects_duplicate_json_fields_and_case_ids(self):
        path = Path(self.temp.name) / 'duplicate.json'
        path.write_text('{"version":1,"version":1,"cases":[]}', encoding='utf-8')
        with self.assertRaises(DuplicateJSONField):
            load_batch(path)

        with self.assertRaises(ValueError):
            EvaluationBatch.model_validate({
                'version': 1,
                'cases': [
                    {'id': 'same', 'goal': 'one', 'expected_answer_contains': ['one']},
                    {'id': 'same', 'goal': 'two', 'expected_answer_contains': ['two']},
                ],
            })

    def test_self_reported_pass_does_not_override_independent_checks(self):
        batch = {'cases': [{
            'id': 'fake_pass', 'goal': 'explain the result',
            'verification_policy': {
                'rules': [{'id': 'explanation', 'kind': 'text_contains', 'value': 'required'}],
            },
        }]}

        class FakePassRunner(FixtureRunner):
            def run(self, goal):
                turn = super().run(goal)
                self.events[-1]['verification_status'] = 'passed'
                return turn

        report = evaluate_batch(batch, self.log, lambda case: FakePassRunner(
            self.log, {'root': 'fake-pass', 'roles': ['succeeded'],
                       'status': 'succeeded', 'answer': 'omitted'}))
        self.assertFalse(report['cases'][0]['succeeded'])
        self.assertFalse(report['cases'][0]['checks'][0]['passed'])

    def test_missing_required_role_is_reported_instead_of_shrinking_denominator(self):
        batch = {'cases': [{
            'id': 'missing_role', 'goal': 'delegate and answer',
            'expected_answer_contains': ['complete'],
            'role_expectations': {'reviewer': {'expected_answer_contains': ['reviewed']}},
        }]}
        report = evaluate_batch(batch, self.log, lambda case: FixtureRunner(self.log, {
            'root': 'missing-role', 'roles': ['succeeded'],
            'status': 'succeeded', 'answer': 'complete'}))
        self.assertFalse(report['cases'][0]['succeeded'])
        self.assertEqual(report['cases'][0]['missing_roles'], ['reviewer'])

    def test_factory_failure_is_retained_and_next_case_still_runs(self):
        batch = {'cases': [
            {'id': 'initialization', 'goal': 'fail', 'expected_answer_contains': ['complete']},
            {'id': 'next', 'goal': 'continue', 'expected_answer_contains': ['complete']},
        ]}

        def factory(case):
            if case.id == 'initialization':
                raise RuntimeError('initialization failed')
            return FixtureRunner(self.log, {'root': 'next', 'roles': ['succeeded'],
                                           'status': 'succeeded', 'answer': 'complete'})

        report = evaluate_batch(batch, self.log, factory)
        self.assertEqual(report['summary']['root_tasks']['total'], 2)
        self.assertEqual(report['summary']['root_tasks']['succeeded'], 1)
        self.assertIn('initialization failed', report['cases'][0]['failure'])
        self.assertGreaterEqual(report['cases'][0]['duration_seconds'], 0)

    def test_interrupt_retains_failed_case_and_not_started_denominator(self):
        class InterruptedRunner(FixtureRunner):
            def run(self, goal):
                self.state = {'root_id': 'interrupt-root'}
                self.log.start('interrupt-root', None, 'orchestrator', kind='root')
                raise KeyboardInterrupt

        snapshots = []
        report = evaluate_batch(
            {'cases': [
                {'id': 'interrupt', 'goal': 'stop', 'expected_answer_contains': ['complete']},
                {'id': 'not_started', 'goal': 'not run', 'expected_answer_contains': ['complete']},
            ]}, self.log, lambda case: InterruptedRunner(self.log, {}),
            lambda result, runner, partial: snapshots.append(partial))
        self.assertTrue(report['interrupted'])
        self.assertEqual(report['summary']['root_tasks']['total'], 2)
        self.assertEqual(report['summary']['not_started'], 1)
        self.assertEqual(snapshots[0]['cases'][0]['status'], 'failed')
        self.assertIsNotNone(self.log.get('interrupt-root').ended_at)

    def test_waiting_can_resume_and_rescore_without_model_or_tool_calls(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'clarification', 'goal': 'answer after clarification',
            'expected_answer_contains': ['complete'],
        }]})
        runner = HumanOrchestrator(ScriptedClient(
            negotiation() + [ACCEPT, {'action': 'clarify', 'question': 'Which input?'}]),
            self.log, DurableExecution, human_timeout=3600)
        report = evaluate_batch(batch, self.log, lambda case: runner)
        case = report['cases'][0]
        self.assertEqual(case['status'], 'waiting')
        self.assertFalse(case['succeeded'])
        self.assertFalse(case['duration_final'])
        self.assertEqual(self.log.get(case['task_id']).status, 'waiting')
        self.assertEqual(report['summary']['pending'], 1)
        self.assertEqual(case['pending_request']['kind'], 'clarify')
        source = Path(self.temp.name) / 'waiting.json'
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source.write_text(json.dumps(report), encoding='utf-8')
        request = runner.store.pending()[0]['request_id']
        self.log.clock.value += timedelta(seconds=120)
        resumed = HumanOrchestrator(ScriptedClient([
            {'action': 'finish', 'text': 'complete', 'evidence_ids': []}]),
            self.log, DurableExecution, human_timeout=3600)
        turn = resumed.resume(request, 'answer', 'use supplied input')
        self.assertEqual(turn.status, 'succeeded')
        target = Path(self.temp.name) / 'rescored.json'
        with patch.object(HumanOrchestrator, 'run', side_effect=AssertionError('Must not run')), \
                patch.object(HumanOrchestrator, 'resume', side_effect=AssertionError('Must not resume')), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(source, target), 0)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertNotIn('evidence_complete', rescored)
        self.assertTrue(rescored['cases'][0]['succeeded'])
        self.assertTrue(rescored['cases'][0]['duration_final'])
        self.assertGreaterEqual(rescored['cases'][0]['duration_seconds'], 120)
        self.assertEqual(rescored['summary']['pending'], 0)
        self.assertEqual(json.loads(source.read_text(encoding='utf-8'))['cases'][0]['status'], 'waiting')

    def test_rejection_remains_failed_after_rescoring(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'reject', 'goal': 'ask clarification', 'expected_answer_contains': ['complete'],
        }]})
        runner = HumanOrchestrator(ScriptedClient(
            negotiation() + [ACCEPT, {'action': 'clarify', 'question': 'Which input?'}]),
            self.log, DurableExecution)
        report = evaluate_batch(batch, self.log, lambda case: runner)
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'rejected-source.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        request = runner.store.pending()[0]['request_id']
        HumanOrchestrator(None, self.log, DurableExecution).resume(request, 'reject')
        target = Path(self.temp.name) / 'rejected-score.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(source, target), 1)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(rescored['cases'][0]['status'], 'rejected')
        self.assertFalse(rescored['cases'][0]['succeeded'])
        self.assertTrue(rescored['cases'][0]['duration_final'])

    def test_utf8_bom_is_accepted_and_blank_expectations_are_rejected(self):
        path = Path(self.temp.name) / 'bom.json'
        path.write_text(json.dumps({'cases': [{
            'id': 'bom', 'goal': 'a task', 'expected_answer_contains': ['complete'],
        }]}), encoding='utf-8-sig')
        self.assertEqual(load_batch(path).cases[0].id, 'bom')
        with self.assertRaises(ValueError):
            EvaluationBatch.model_validate({'cases': [{
                'id': 'blank', 'goal': 'a task', 'expected_answer_contains': ['   '],
            }]})

    def test_partial_report_is_saved_before_next_task_starts(self):
        source = Path(self.temp.name) / 'cases.json'
        output = Path(self.temp.name) / 'partial.json'
        source.write_text(json.dumps({'cases': [
            {'id': 'one', 'goal': 'first', 'expected_answer_contains': ['complete']},
            {'id': 'two', 'goal': 'second', 'expected_answer_contains': ['complete']},
        ]}), encoding='utf-8')
        log = self.log
        observed = []

        class FileRunner(FixtureRunner):
            def __init__(self, client, run_log, **kwargs):
                saved = json.loads(output.read_text(encoding='utf-8'))
                observed.append(len(saved['cases']))
                super().__init__(log, {
                    'root': 'partial-%s' % len(observed), 'roles': ['succeeded'],
                    'status': 'succeeded', 'answer': 'complete'})

            def save_trace(self, path):
                pass

        with patch('multiagent.__main__.load_env'), \
                patch('multiagent.__main__.HKGAIClient'), \
                patch('multiagent.human_orchestrator.HumanOrchestrator', FileRunner), \
                patch('multiagent.runlog.SQLiteRunLog', return_value=log), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = cli_main(['--evaluate', str(source), '--evaluation-report', str(output)])
        self.assertEqual(code, 0)
        self.assertEqual(observed, [0, 1])
        self.assertEqual(len(json.loads(output.read_text(encoding='utf-8'))['cases']), 2)

    def test_invalid_cli_combinations_fail_before_client_initialization(self):
        with patch('multiagent.__main__.HKGAIClient') as provider, \
                redirect_stderr(io.StringIO()):
            for arguments in (
                    ['--rescore', 'report.json'],
                    ['--evaluate', 'cases.json', '--task', ''],
                    ['--evaluate', 'cases.json', '--rescore', 'report.json']):
                with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as caught:
                    cli_main(arguments)
                self.assertEqual(caught.exception.code, 2)
            provider.assert_not_called()

    def test_rescore_does_not_require_env_or_api_key(self):
        with patch('multiagent.__main__.load_env') as env, \
                patch('multiagent.__main__.HKGAIClient') as provider, \
                patch('multiagent.evaluation.rescore_file', return_value=0) as rescore:
            self.assertEqual(cli_main([
                '--rescore', 'old.json', '--evaluation-report', 'new.json']), 0)
        provider.assert_not_called()
        env.assert_not_called()
        rescore.assert_called_once_with(Path('old.json'), Path('new.json'))

    def test_rescore_retains_crash_without_durable_checkpoint(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'early_crash', 'goal': 'fail before graph persistence',
            'expected_answer_contains': ['complete'],
        }]})
        report = evaluate_batch(batch, self.log, lambda case: FixtureRunner(self.log, {
            'root': 'early-crash', 'crash': True}))
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'crash-source.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        target = Path(self.temp.name) / 'crash-rescore.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(source, target), 1)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(rescored['cases'][0]['status'], 'failed')
        self.assertFalse(rescored['cases'][0]['succeeded'])
        self.assertIn('fixture crash', rescored['cases'][0]['failure'])
        self.assertEqual(report['cases'][0]['duration_seconds'],
                         rescored['cases'][0]['duration_seconds'])

    def test_invalid_rescore_report_is_a_clear_cli_error_not_keyerror(self):
        source = Path(self.temp.name) / 'invalid-report.json'
        source.write_text('{}', encoding='utf-8')
        target = Path(self.temp.name) / 'invalid-rescore.json'
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
            code = cli_main(['--rescore', str(source), '--evaluation-report', str(target)])
        self.assertEqual(code, 1)
        self.assertIn('Invalid evaluation report', error.getvalue())
        self.assertFalse(target.exists())

    def test_rescore_rejects_case_goal_changed_since_execution(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'bound_goal', 'goal': 'original task',
            'expected_answer_contains': ['complete'],
        }]})
        runner = HumanOrchestrator(ScriptedClient(negotiation() + [
            ACCEPT, {'action': 'finish', 'text': 'complete', 'evidence_ids': []}]),
            self.log, DurableExecution)
        report = evaluate_batch(batch, self.log, lambda case: runner)
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        report['batch']['cases'][0]['goal'] = 'another task'
        source = Path(self.temp.name) / 'changed-goal.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        target = Path(self.temp.name) / 'changed-score.json'
        with self.assertRaisesRegex(ValueError, 'goal'):
            rescore_file(source, target)
        self.assertFalse(target.exists())

    def test_rescore_refuses_succeeded_task_without_checkpoint(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'missing_checkpoint', 'goal': 'complete task',
            'expected_answer_contains': ['complete'],
        }]})
        report = evaluate_batch(batch, self.log, lambda case: FixtureRunner(self.log, {
            'root': 'no-checkpoint', 'roles': ['succeeded'],
            'status': 'succeeded', 'answer': 'complete'}))
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'no-checkpoint.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        target = Path(self.temp.name) / 'no-checkpoint-score.json'
        with self.assertRaisesRegex(ValueError, 'checkpoint'):
            rescore_file(source, target)
        self.assertFalse(target.exists())

    def test_rescore_rejects_duplicate_case_records(self):
        report = evaluate_batch(
            {'cases': [{'id': 'duplicate', 'goal': 'answer',
                        'expected_answer_contains': ['complete']}]},
            self.log, lambda case: FixtureRunner(self.log, {
                'root': 'duplicate-root', 'roles': ['succeeded'],
                'status': 'succeeded', 'answer': 'complete'}))
        report['cases'].append(dict(report['cases'][0]))
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'duplicate-report.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        target = Path(self.temp.name) / 'duplicate-score.json'
        with self.assertRaisesRegex(ValueError, 'Repeated case'):
            rescore_file(source, target)
        self.assertFalse(target.exists())

    def test_rescore_validates_unrecorded_failure_before_aggregating(self):
        def broken_factory(case):
            raise RuntimeError('No runner')

        report = evaluate_batch(
            {'cases': [{'id': 'factory_failure', 'goal': 'answer',
                        'expected_answer_contains': ['complete']}]},
            self.log, broken_factory)
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'factory-failure.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        target = Path(self.temp.name) / 'factory-failure-score.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(source, target), 1)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(rescored['summary']['root_tasks']['succeeded'], 0)
        self.assertIn('No runner', rescored['cases'][0]['failure'])
        del report['cases'][0]['duration_final']
        source.write_text(json.dumps(report), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Invalid evaluation report'):
            rescore_file(source, Path(self.temp.name) / 'invalid-failure-score.json')

    def test_scoring_error_is_retained_and_next_case_runs(self):
        class InvalidEvidenceRunner(FixtureRunner):
            def run(self, goal):
                turn = super().run(goal)
                self.events[-1]['evidence'] = {'missing-tool': {'owner': 'analyst'}}
                return turn

        def factory(case):
            runner_type = InvalidEvidenceRunner if case.id == 'invalid' else FixtureRunner
            return runner_type(self.log, {
                'root': case.id, 'roles': ['succeeded'],
                'status': 'succeeded', 'answer': 'complete'})

        saved = []
        report = evaluate_batch({'cases': [
            {'id': 'invalid', 'goal': 'bad evidence', 'expected_answer_contains': ['complete']},
            {'id': 'next', 'goal': 'continue', 'expected_answer_contains': ['complete']},
        ]}, self.log, factory, lambda result, runner, partial: saved.append(result))
        self.assertEqual(len(saved), 2)
        self.assertEqual(report['summary']['root_tasks']['succeeded'], 1)
        failed = report['cases'][0]
        self.assertFalse(failed['succeeded'])
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('invalid tool evidence', failed['failure'])
        self.assertTrue(failed['duration_final'])
        self.assertEqual(failed['role_tasks'][0]['verification_status'], 'unverified')

    def test_invalid_task_topology_is_retained_as_failed_sample(self):
        class MultipleLeadsRunner(FixtureRunner):
            def run(self, goal):
                turn = super().run(goal)
                self.log.start('unexpected-lead', turn.task_id, 'reviewer', kind='role')
                return turn

        report = evaluate_batch({'cases': [{
            'id': 'topology', 'goal': 'answer', 'expected_answer_contains': ['complete'],
        }]}, self.log, lambda case: MultipleLeadsRunner(self.log, {
            'root': 'bad-topology', 'roles': ['succeeded'],
            'status': 'succeeded', 'answer': 'complete'}))
        failed = report['cases'][0]
        self.assertFalse(failed['succeeded'])
        self.assertIn('lead role', failed['failure'])
        self.assertEqual(len(failed['role_tasks']), 2)
        self.assertEqual(self.log.get('unexpected-lead').status, 'failed')
        report.update(run_db=str(self.log.path), engine='langgraph-human')
        source = Path(self.temp.name) / 'topology-failure.json'
        target = Path(self.temp.name) / 'topology-rescore.json'
        source.write_text(json.dumps(report), encoding='utf-8')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(source, target), 1)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertIn('lead role', rescored['cases'][0]['failure'])
        self.assertEqual(rescored['cases'][0]['duration_seconds'], failed['duration_seconds'])

    def test_scoring_failure_is_saved_before_next_file_case(self):
        source = Path(self.temp.name) / 'scoring-cases.json'
        output = Path(self.temp.name) / 'scoring-report.json'
        source.write_text(json.dumps({'cases': [
            {'id': 'bad', 'goal': 'bad evidence', 'expected_answer_contains': ['complete']},
            {'id': 'good', 'goal': 'continue', 'expected_answer_contains': ['complete']},
        ]}), encoding='utf-8')
        log = self.log
        observed = []

        class FileRunner(FixtureRunner):
            def __init__(self, client, run_log, **kwargs):
                saved = json.loads(output.read_text(encoding='utf-8'))
                observed.append(saved)
                super().__init__(log, {
                    'root': 'score-file-%s' % len(observed), 'roles': ['succeeded'],
                    'status': 'succeeded', 'answer': 'complete'})

            def run(self, goal):
                turn = super().run(goal)
                if goal == 'bad evidence':
                    self.events[-1]['evidence'] = {'missing-tool': {'owner': 'analyst'}}
                return turn

            def save_trace(self, path):
                pass

        with patch('multiagent.__main__.load_env'), \
                patch('multiagent.__main__.HKGAIClient'), \
                patch('multiagent.human_orchestrator.HumanOrchestrator', FileRunner), \
                patch('multiagent.runlog.SQLiteRunLog', return_value=log), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = cli_main(['--evaluate', str(source), '--evaluation-report', str(output)])
        self.assertEqual(code, 1)
        failed = observed[1]['cases'][0]
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('Scoring failed:', failed['failure'])
        self.assertEqual(failed['role_tasks'][0]['verification_status'], 'unverified')
        saved = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(saved['summary']['root_tasks']['succeeded'], 1)
        self.assertEqual(saved['summary']['root_tasks']['total'], 2)
        self.assertEqual(saved['summary']['not_started'], 0)
