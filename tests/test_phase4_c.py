import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from multiagent.__main__ import main as cli_main
from multiagent.evaluation import EvaluationBatch, load_batch, rescore_file
from multiagent.hkgai import HKGAIClient
from multiagent.human import HumanStateError
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.memory import SQLiteRoleMemory
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
import scripts.verify_phase4_c as phase4_c
from scripts.verify_memory import GOAL, SIMILAR_GOAL
from scripts.verify_phase4_c import (
    compare, copy_database, copy_fixed_snapshot, digest, run_condition, summarize,
)
from scripts.verify_phase4_c_controlled import CALC, TEST
from test_human import Artifact, DurableExecution
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient, negotiation


class Phase4Execution(FakeExecution, ExecutionSession):
    pass


class Phase4DurableExecution(DurableExecution, ExecutionSession):
    pass


class Phase4CTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.source = self.path / 'source.sqlite3'
        log = SQLiteRunLog(self.source)
        memory = SQLiteRoleMemory(log)
        log.start('old-root', None, 'orchestrator', kind='root')
        log.start('old-role', 'old-root', 'analyst', kind='role')
        log.start('old-tool', 'old-role', 'analyst', kind='tool')
        log.finish('old-tool', 'failed', 'missing input')
        memory.remember_tool('analyst', GOAL, 'old-tool', 'read', 'input.txt',
                             'failed', 'missing input')
        self.batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'new-case', 'goal': SIMILAR_GOAL,
            'expected_answer_contains': ['完成文本比较'],
        }]})

    def test_comparison_uses_independent_snapshots_and_recomputes_summary(self):
        original_hash = digest(self.source)
        clients = {}

        def runner(label, _case, log):
            client = ScriptedClient(negotiation() + [ACCEPT, FINISH])
            clients[label] = client
            return HumanOrchestrator(client, log, execution_factory=Phase4Execution)

        out = self.path / 'comparison'
        reports, code = compare(self.batch, self.source, out, lambda: object(),
                                runner_factory=runner)
        self.assertEqual(code, 0)
        self.assertTrue(all(report['cases'][0]['succeeded'] for report in reports.values()))
        empty = json.loads(clients['empty'].requests[4][1]['content'])['private_experiences']
        retained = json.loads(clients['retained'].requests[4][1]['content'])['private_experiences']
        self.assertEqual(empty, [])
        self.assertEqual([item['source_task_id'] for item in retained], ['old-tool'])
        self.assertEqual(digest(self.source), original_hash)
        self.assertEqual(reports['empty']['snapshot_sha256'],
                         reports['retained']['snapshot_sha256'])
        actions = json.loads((out / 'retained' / 'new-case.actions.json').read_text('utf-8'))
        self.assertTrue(any(event.get('memory_ids') == [retained[0]['memory_id']]
                            for event in actions))
        comparison_input = json.loads((out / 'comparison-input.json').read_text('utf-8'))
        self.assertEqual(comparison_input['source_snapshot_sha256'], original_hash)
        self.assertEqual(Path(comparison_input['source_snapshot']), self.source.resolve())
        report_path = out / 'retained' / 'report.json'
        report = json.loads(report_path.read_text('utf-8'))
        self.assertTrue(report['evidence_complete'])
        expected = report['summary']
        report['summary']['root_tasks']['succeeded'] = 999
        report_path.write_text(json.dumps(report), encoding='utf-8')
        actual = summarize(report_path)
        self.assertEqual(actual['root_tasks']['succeeded'], 1)
        self.assertEqual(actual['total_duration_seconds'],
                         report['cases'][0]['duration_seconds'])
        self.assertEqual(actual['role_tasks'], expected['role_tasks'])
        self.assertTrue((out / 'comparison.json').is_file())
        with self.assertRaises(FileExistsError):
            compare(self.batch, self.source, out, lambda: object())

    def test_rejects_old_or_unrelated_goal(self):
        for goal, error in ((GOAL, 'matches a stored experience'),
                            ('completely unrelated topic', 'No retained experience')):
            batch = EvaluationBatch.model_validate({'cases': [{
                'id': 'one', 'goal': goal, 'expected_answer_contains': ['answer'],
            }]})
            with self.subTest(goal=goal), self.assertRaisesRegex(ValueError, error):
                compare(batch, self.source, self.path / ('out' + str(len(goal))), lambda: object())

    def test_snapshot_includes_committed_wal_and_never_overwrites(self):
        with closing(sqlite3.connect(str(self.source))) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA wal_autocheckpoint=0')
            conn.execute("INSERT INTO task_runs(task_id, owner, started_at, status, kind) "
                         "VALUES ('wal-entry', 'analyst', '2026-01-01', 'running', 'root')")
            conn.commit()
            snapshot = self.path / 'snapshot.sqlite3'
            copy_database(self.source, snapshot)
            self.assertIsNotNone(SQLiteRunLog(snapshot).get('wal-entry'))
            with closing(sqlite3.connect(str(snapshot))) as snapshot_conn:
                self.assertEqual(snapshot_conn.execute('PRAGMA journal_mode').fetchone()[0],
                                 'delete')
            with self.assertRaises(FileExistsError):
                copy_database(self.source, snapshot)

    def test_fixed_snapshot_rejects_wal_on_symlink_target(self):
        alias = self.path / 'alias.sqlite3'
        try:
            alias.symlink_to(self.source)
        except OSError as exc:
            self.skipTest('Creating symbolic links is unavailable: %s' % exc)
        with closing(sqlite3.connect(str(self.source))) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA wal_autocheckpoint=0')
            conn.execute("INSERT INTO task_runs(task_id, owner, started_at, status, kind) "
                         "VALUES ('wal-entry', 'analyst', '2026-01-01', 'running', 'root')")
            conn.commit()
            self.assertTrue(Path(str(self.source) + '-wal').exists())
            with self.assertRaisesRegex(ValueError, 'active WAL'):
                copy_fixed_snapshot(alias, self.path / 'invalid-fixed.sqlite3')

    def test_snapshot_does_not_duplicate_historical_pending_approval(self):
        source_log = SQLiteRunLog(self.source)
        artifact = Artifact()
        action = {'action': 'critical', 'operation': 'overwrite',
                  'target': 'allowed.txt', 'content': 'new'}
        runner = HumanOrchestrator(
            ScriptedClient(negotiation() + [ACCEPT, action]), source_log,
            execution_factory=Phase4DurableExecution, adapters={'overwrite': artifact})
        self.assertEqual(runner.run('approval fixture').status, 'waiting')
        request = runner.store.pending()[0]['request_id']
        snapshot = self.path / 'clean-snapshot.sqlite3'
        copy_database(self.source, snapshot)
        copied = HumanOrchestrator(
            ScriptedClient([FINISH]), SQLiteRunLog(snapshot),
            execution_factory=Phase4DurableExecution, adapters={'overwrite': artifact})
        self.assertEqual(copied.store.pending(), [])
        with self.assertRaises(HumanStateError):
            copied.resume(request, 'approve')
        self.assertEqual(artifact.writes, 0)
        self.assertEqual(runner.store.pending()[0]['request_id'], request)
        self.assertEqual([item.source_task_id for item in
                          copied.memory.retrieve('analyst', SIMILAR_GOAL)], ['old-tool'])

        def evaluation_runner(_case, log):
            result = HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4DurableExecution)
            self.assertEqual(result.store.pending(), [])
            return result

        with closing(sqlite3.connect(str(self.source))) as conn:
            conn.execute('PRAGMA journal_mode=DELETE')
        report = run_condition(self.batch, self.source, self.path / 'isolated-run', object(),
                               runner_factory=evaluation_runner)
        self.assertTrue(report['cases'][0]['succeeded'])
        self.assertEqual(runner.store.pending()[0]['request_id'], request)
        self.assertEqual(
            HumanOrchestrator(ScriptedClient([FINISH]), source_log,
                              execution_factory=Phase4DurableExecution,
                              adapters={'overwrite': artifact}).resume(request, 'approve').status,
            'succeeded')
        self.assertEqual(artifact.writes, 1)

    def test_new_evaluation_human_wait_can_still_resume_and_rescore(self):
        def runner(_case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT,
                               {'action': 'clarify', 'question': 'Please confirm inputs'}]),
                log, execution_factory=Phase4DurableExecution)

        out = self.path / 'new-human-wait'
        report = run_condition(self.batch, self.source, out, object(), runner_factory=runner)
        case = report['cases'][0]
        self.assertEqual(case['status'], 'waiting')
        request = case['pending_request']['request_id']
        resumed = HumanOrchestrator(
            ScriptedClient([FINISH]), SQLiteRunLog(out / 'runs.sqlite3'),
            execution_factory=Phase4DurableExecution).resume(request, 'answer', 'confirmed')
        self.assertEqual(resumed.status, 'succeeded')
        target = out / 'rescored.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(rescore_file(out / 'report.json', target), 0)
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertTrue(rescored['cases'][0]['succeeded'])
        self.assertTrue(rescored['evidence_complete'])

    def test_comparison_keeps_both_conditions_when_first_answer_fails(self):
        labels = []

        def runner(label, _case, log):
            labels.append(label)
            answer = FINISH if label == 'retained' else {
                'action': 'finish', 'text': 'incorrect', 'evidence_ids': []}
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, answer]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'failure'
        reports, code = compare(self.batch, self.source, out, lambda: object(),
                                runner_factory=runner)
        self.assertEqual(labels, ['empty', 'retained'])
        self.assertEqual(code, 1)
        self.assertFalse(reports['empty']['cases'][0]['succeeded'])
        self.assertTrue(reports['retained']['cases'][0]['succeeded'])
        comparison = json.loads((out / 'comparison.json').read_text('utf-8'))
        self.assertIsNotNone(comparison['conditions']['empty']['failure'])

    def test_batch_keeps_report_if_interrupted_before_first_result(self):
        def runner(_case, _log):
            raise SystemExit('interrupted')

        out = self.path / 'interrupted'
        with self.assertRaises(SystemExit):
            run_condition(self.batch, self.source, out, object(), runner_factory=runner)
        report = json.loads((out / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['summary']['not_started'], 1)
        self.assertFalse(report['evidence_complete'])
        with self.assertRaisesRegex(ValueError, 'Evidence incomplete'):
            summarize(out / 'report.json')

    def test_batch_saves_scored_case_before_action_evidence_fails(self):
        def runner(_case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        from scripts.verify_phase4_c import _json

        def fail_actions(path, value):
            if path.name.endswith('.actions.json'):
                raise OSError('action evidence unavailable')
            _json(path, value)

        out = self.path / 'failed-action-evidence'
        with patch('scripts.verify_phase4_c._json', side_effect=fail_actions):
            with self.assertRaisesRegex(OSError, 'action evidence unavailable'):
                run_condition(self.batch, self.source, out, object(), runner_factory=runner)
        report = json.loads((out / 'report.json').read_text(encoding='utf-8'))
        self.assertTrue(report['cases'][0]['succeeded'])
        self.assertFalse(report['evidence_complete'])
        with self.assertRaisesRegex(ValueError, 'Evidence incomplete'):
            summarize(out / 'report.json')
        self.assertFalse((out / 'new-case.actions.json').exists())

    def test_batch_marks_trace_write_failure_as_incomplete(self):
        def runner(_case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'failed-trace'
        with patch.object(HumanOrchestrator, 'save_trace', side_effect=OSError('trace unavailable')):
            with self.assertRaisesRegex(OSError, 'trace unavailable'):
                run_condition(self.batch, self.source, out, object(), runner_factory=runner)
        report = json.loads((out / 'report.json').read_text(encoding='utf-8'))
        self.assertTrue(report['cases'][0]['succeeded'])
        self.assertFalse(report['evidence_complete'])
        self.assertTrue((out / 'new-case.actions.json').is_file())
        with self.assertRaisesRegex(ValueError, 'Evidence incomplete'):
            summarize(out / 'report.json')
        target = out / 'rescored.json'
        warning = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(warning):
            self.assertEqual(rescore_file(out / 'report.json', target), 1)
        self.assertIn('Evidence incomplete', warning.getvalue())
        rescored = json.loads(target.read_text(encoding='utf-8'))
        self.assertTrue(rescored['cases'][0]['succeeded'])
        self.assertFalse(rescored['evidence_complete'])
        with self.assertRaisesRegex(ValueError, 'Evidence incomplete'):
            summarize(target)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli_main([
                '--rescore', str(target), '--evaluation-report',
                str(out / 'rescored-again.json')]), 1)
        self.assertFalse(json.loads((out / 'rescored-again.json').read_text(
            encoding='utf-8'))['evidence_complete'])
        for invalid in (None, 'false'):
            rescored['evidence_complete'] = invalid
            target.write_text(json.dumps(rescored), encoding='utf-8')
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                    ValueError, 'Invalid evaluation report'):
                rescore_file(target, out / 'invalid-rescored.json')

    def test_provided_new_case_matches_phase_two_memory(self):
        batch = load_batch(Path(__file__).parent / 'fixtures' / 'phase4_c_memory_case.json')
        matches = SQLiteRoleMemory(SQLiteRunLog(self.source)).retrieve(
            'analyst', batch.cases[0].goal)
        self.assertEqual([item.source_task_id for item in matches], ['old-tool'])

    def test_comparison_reuses_one_configured_client(self):
        created = []
        seen = []

        def client_factory():
            client = object()
            created.append(client)
            return client

        def runner(client, log, **kwargs):
            seen.append(client)
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        with patch('scripts.verify_phase4_c.HumanOrchestrator', side_effect=runner):
            _, code = compare(self.batch, self.source, self.path / 'same-client', client_factory)
        self.assertEqual(code, 0)
        self.assertEqual(len(created), 1)
        self.assertEqual(seen, [created[0], created[0]])

    def test_comparison_stops_if_model_configuration_changes(self):
        for attribute, changed in (('model', 'different-model'),
                                   ('timeout', 17),
                                   ('url', 'https://api1.hkgai.net/changed'),
                                   ('key', 'different-test-key')):
            with self.subTest(attribute=attribute):
                settings = {'HKGAI_API_KEY': 'test-key', 'HKGAI_MODEL': 'standard',
                            'HKGAI_BASE_URL': 'https://api1.hkgai.net',
                            'HKGAI_CHAT_PATH': '/v1/chat/completions',
                            'HKGAI_TIMEOUT_SECONDS': '45'}
                with patch.dict(os.environ, settings), \
                        patch('multiagent.hkgai.build_opener', return_value=object()):
                    client = HKGAIClient()
                labels = []

                def runner(label, _case, log):
                    labels.append(label)
                    if label == 'empty':
                        setattr(client, attribute, changed)
                    return HumanOrchestrator(
                        ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                        execution_factory=Phase4Execution)

                out = self.path / ('changed-' + attribute)
                with self.assertRaisesRegex(ValueError, 'configuration.*changed'):
                    compare(self.batch, self.source, out, lambda: client, runner_factory=runner)
                self.assertEqual(labels, ['empty'])
                self.assertTrue((out / 'empty' / 'report.json').is_file())
                self.assertFalse((out / 'comparison.json').exists())
                if attribute == 'key':
                    for evidence in (out / 'comparison-input.json',
                                     out / 'empty' / 'manifest.json',
                                     out / 'empty' / 'report.json'):
                        text = evidence.read_text(encoding='utf-8')
                        self.assertNotIn('test-key', text)
                        self.assertNotIn(changed, text)

    def test_comparison_stops_if_recorded_code_version_changes(self):
        for field in ('revision', 'runner'):
            with self.subTest(field=field):
                versions = {'revision': 'baseline-revision', 'runner': 'baseline-runner'}
                labels = []

                def runner(label, _case, log):
                    labels.append(label)
                    if label == 'empty':
                        versions[field] = 'changed'
                    return HumanOrchestrator(
                        ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                        execution_factory=Phase4Execution)

                def file_digest(path):
                    if Path(path).resolve() == Path(phase4_c.__file__).resolve():
                        return versions['runner']
                    return digest(path)

                out = self.path / ('code-changed-' + field)
                with patch('scripts.verify_phase4_c._git_revision',
                           side_effect=lambda: versions['revision']), \
                        patch('scripts.verify_phase4_c.digest', side_effect=file_digest):
                    with self.assertRaisesRegex(ValueError, 'code.*changed'):
                        compare(self.batch, self.source, out, lambda: object(),
                                runner_factory=runner)
                self.assertEqual(labels, ['empty'])
                self.assertTrue((out / 'empty' / 'report.json').is_file())
                self.assertFalse((out / 'comparison.json').exists())

    def test_comparison_rejects_mismatched_recorded_code_version(self):
        labels = []
        revisions = iter(['baseline', 'baseline', 'temporary-change', 'baseline'])

        def revision():
            return next(revisions, 'baseline')

        def runner(label, _case, log):
            labels.append(label)
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'manifest-code-changed'
        with patch('scripts.verify_phase4_c._git_revision', side_effect=revision):
            with self.assertRaisesRegex(ValueError, 'code.*changed'):
                compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        self.assertEqual(labels, ['empty'])
        self.assertTrue((out / 'empty' / 'report.json').is_file())
        self.assertFalse((out / 'comparison.json').exists())

    def test_comparison_rejects_mismatched_recorded_model_configuration(self):
        labels = []
        calls = []
        configuration = phase4_c._model_configuration

        def model_configuration(client):
            calls.append(None)
            result = configuration(client)
            if len(calls) == 3:
                result['model'] = 'temporary-change'
            return result

        def runner(label, _case, log):
            labels.append(label)
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'manifest-model-changed'
        with patch('scripts.verify_phase4_c._model_configuration',
                   side_effect=model_configuration):
            with self.assertRaisesRegex(ValueError, 'configuration.*changed'):
                compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        self.assertEqual(labels, ['empty'])
        self.assertTrue((out / 'empty' / 'report.json').is_file())
        self.assertFalse((out / 'comparison.json').exists())

    def test_summarize_rejects_contradictory_success_records(self):
        def runner(_label, _case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'contradictory'
        compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        path = out / 'empty' / 'report.json'
        report = json.loads(path.read_text(encoding='utf-8'))
        for case_status, role_status, verification in (
                ('failed', 'succeeded', 'passed'),
                ('succeeded', 'failed', 'passed'),
                ('succeeded', 'succeeded', 'unverified')):
            with self.subTest(case_status=case_status, role_status=role_status,
                              verification=verification):
                report['cases'][0]['status'] = case_status
                report['cases'][0]['role_tasks'][0]['status'] = role_status
                report['cases'][0]['role_tasks'][0]['verification_status'] = verification
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'success'):
                    summarize(path)

    def test_summarize_rejects_success_with_failed_root_checks(self):
        def runner(_label, _case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'root-checks'
        compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        path = out / 'empty' / 'report.json'
        report = json.loads(path.read_text(encoding='utf-8'))
        for field, value in (('verification_status', 'rejected'),
                             ('failure', 'verification failed'),
                             ('missing_roles', ['reviewer']),
                             ('checks', [{'id': 'answer_0', 'passed': False}]),
                             ('checks', [])):
            with self.subTest(field=field):
                case = report['cases'][0]
                original = case[field]
                case[field] = value
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'success'):
                    summarize(path)
                case[field] = original

        role = report['cases'][0]['role_tasks'][0]
        role['checks'][0]['passed'] = False
        path.write_text(json.dumps(report), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'success'):
            summarize(path)

    def test_summarize_rejects_failed_records_with_passed_or_missing_details(self):
        def runner(_case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'contradictory-failures'
        run_condition(self.batch, self.source, out, object(), runner_factory=runner)
        path = out / 'report.json'
        original = json.loads(path.read_text(encoding='utf-8'))
        for defect in ('root', 'role'):
            with self.subTest(defect=defect):
                report = json.loads(json.dumps(original))
                if defect == 'root':
                    report['cases'][0]['succeeded'] = False
                else:
                    report['cases'][0]['role_tasks'][0]['succeeded'] = False
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'Contradictory'):
                    summarize(path)

    def test_summarize_rejects_success_without_required_role_records(self):
        def runner(_label, _case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'missing-role-records'
        compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        path = out / 'empty' / 'report.json'
        original = json.loads(path.read_text(encoding='utf-8'))
        for defect in ('required_role', 'lead', 'invalid_owner'):
            with self.subTest(defect=defect):
                report = json.loads(json.dumps(original))
                if defect == 'lead':
                    report['cases'][0]['role_tasks'] = []
                elif defect == 'required_role':
                    report['batch']['cases'][0]['role_expectations']['reviewer'] = {
                        'expected_answer_contains': ['reviewed']}
                else:
                    report['cases'][0]['role_tasks'][0]['owner'] = []
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'success'):
                    summarize(path)

    def test_summarize_allows_root_success_when_role_expectations_fail(self):
        batch = EvaluationBatch.model_validate({'cases': [{
            'id': 'independent-scores', 'goal': SIMILAR_GOAL,
            'expected_answer_contains': ['完成文本比较'],
            'role_expectations': {
                'analyst': {'expected_answer_contains': ['not in the answer']}},
        }]})

        def runner(_case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'independent-scores'
        report = run_condition(batch, self.source, out, object(), runner_factory=runner)
        self.assertTrue(report['cases'][0]['succeeded'])
        self.assertFalse(report['cases'][0]['role_tasks'][0]['succeeded'])
        summary = summarize(out / 'report.json')
        self.assertEqual(summary['root_tasks']['succeeded'], 1)
        self.assertEqual(summary['role_tasks']['succeeded'], 0)

    def test_snapshot_rejects_non_project_database(self):
        unrelated = self.path / 'unrelated.sqlite3'
        with closing(sqlite3.connect(str(unrelated))) as connection:
            connection.execute('CREATE TABLE other (id INTEGER)')
        with self.assertRaisesRegex(ValueError, 'task_runs'):
            copy_database(unrelated, self.path / 'invalid-snapshot.sqlite3')

    def test_comparison_does_not_report_timing_difference_for_pending_case(self):
        def partial(_batch, _source, _output, _client, _timeout, empty, _factory,
                    expected_snapshot_sha256=None):
            final = not empty
            revision, runner_hash = phase4_c._code_identity()
            return {
                **phase4_c._model_configuration(_client),
                'git_revision': revision, 'runner_sha256': runner_hash,
                'interrupted': False,
                'summary': {'pending': 0 if final else 1,
                            'root_tasks': {'succeeded': 1 if final else 0, 'total': 1}},
                'cases': [{'succeeded': final, 'status': 'succeeded' if final else 'waiting',
                           'failure': None, 'duration_seconds': 1.0,
                           'duration_final': final, 'answer': None}],
            }

        out = self.path / 'pending'
        with patch('scripts.verify_phase4_c.run_condition', side_effect=partial):
            _, code = compare(self.batch, self.source, out, lambda: object())
        self.assertEqual(code, 2)
        result = json.loads((out / 'comparison.json').read_text(encoding='utf-8'))
        self.assertIsNone(result['retained_minus_empty_seconds'])

    def test_comparison_stops_if_starting_snapshot_changes_between_conditions(self):
        labels = []

        def runner(label, _case, log):
            labels.append(label)
            if label == 'empty':
                source = log.path.parent.parent / 'starting.sqlite3'
                with closing(sqlite3.connect(str(source))) as connection:
                    connection.execute('CREATE TABLE changed_between_runs (id INTEGER)')
                    connection.commit()
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'changed'
        with self.assertRaisesRegex(ValueError, 'snapshot.*changed'):
            compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        self.assertEqual(labels, ['empty'])
        self.assertTrue((out / 'empty' / 'report.json').is_file())
        self.assertFalse((out / 'comparison.json').exists())

    def test_case_ids_are_safe_for_cross_platform_evidence_files(self):
        for ids in (('Case', 'case'), ('CON',), ('nul.txt',)):
            batch = EvaluationBatch.model_validate({'cases': [
                {'id': case_id, 'goal': 'goal', 'expected_answer_contains': ['answer']}
                for case_id in ids]})
            out = self.path / ('invalid-' + ids[0])
            with self.subTest(ids=ids):
                with self.assertRaisesRegex(ValueError, 'case.*ID'):
                    run_condition(batch, self.source, out, object())
                self.assertFalse(out.exists())

    def test_summarize_rejects_nonfinal_terminal_or_final_pending_duration(self):
        def runner(_label, _case, log):
            return HumanOrchestrator(
                ScriptedClient(negotiation() + [ACCEPT, FINISH]), log,
                execution_factory=Phase4Execution)

        out = self.path / 'duration'
        compare(self.batch, self.source, out, lambda: object(), runner_factory=runner)
        path = out / 'empty' / 'report.json'
        report = json.loads(path.read_text(encoding='utf-8'))
        for status, final in (('succeeded', False), ('waiting', True)):
            with self.subTest(status=status, final=final):
                report['cases'][0]['status'] = status
                report['cases'][0]['succeeded'] = False
                report['cases'][0]['duration_final'] = final
                path.write_text(json.dumps(report), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'duration'):
                    summarize(path)

    def test_controlled_test_checks_calculation_for_multiple_inputs(self):
        workspace = self.path / 'script-check'
        workspace.mkdir()
        (workspace / 'input.txt').write_text('4 5 6', encoding='utf-8')
        (workspace / 'test_calc.py').write_text(TEST, encoding='utf-8')
        calc = workspace / 'calc.py'
        for source, expected_code in (
                (CALC, 0), ('print(\'{"total": 15, "average": 5}\')\n', 1)):
            with self.subTest(expected_code=expected_code):
                calc.write_text(source, encoding='utf-8')
                result = subprocess.run([sys.executable, '-B', 'test_calc.py'], cwd=workspace,
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode == 0, expected_code == 0)
                self.assertEqual((workspace / 'input.txt').read_text(encoding='utf-8'), '4 5 6')


if __name__ == '__main__':
    unittest.main()
