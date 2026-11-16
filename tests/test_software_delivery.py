import tempfile
import unittest
from pathlib import Path

from multiagent.chat import Role
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from test_memory import LocalExecution
from test_orchestrator import ACCEPT, ScriptedClient


ROLES = tuple(Role(role, role, role) for role in ('lead', 'dev', 'qa', 'release'))


def tool(operation, path, content=None):
    return dict(action='tool', operation=operation, path=path, content=content)


def finish_qa(context):
    return dict(action='finish', text='QA checked the actual source.',
                evidence_ids=[context['history'][-1]['result_id']])


def final(context):
    return dict(action='finish', text='Final software delivery.',
                evidence_ids=list(context['available_evidence_ids']))


def qa_round(paths=('app.py',)):
    def create(context):
        root = context['authorized_artifacts']['workspace_path']
        return tool('create', root + '/check.py',
                    'from pathlib import Path\n'
                    'assert "VALUE =" in Path(__file__).with_name("app.py").read_text()\n'
                    'print("QA_OK")\n')

    return [
        dict(action='delegate', to='qa', goal='Test this actual source.', artifacts=list(paths)),
        ACCEPT, create,
        lambda c: tool('test', c['authorized_artifacts']['workspace_path'] + '/check.py'),
        finish_qa,
    ]


def release_round():
    return [dict(action='delegate', to='release', goal='Summarize the reported QA result.'),
            ACCEPT, dict(action='finish', text='Release notes based on QA report.', evidence_ids=[])]


class SoftwareDeliveryTests(unittest.TestCase):
    def run_actions(self, actions, enabled=True, lead='dev'):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')
        negotiation = ([dict(lead=lead, plan='Build, QA, release.')] * len(ROLES)
                       + [dict(lead=lead, reason='Appropriate responsibility.')] * len(ROLES))
        client = ScriptedClient(negotiation + [ACCEPT] + actions)
        runner = Orchestrator(client, log, LocalExecution, roles=ROLES,
                              max_steps=100, software_delivery=enabled)
        result = runner.run('Build and verify software.')
        return result, runner

    def test_missing_qa_or_release_is_recoverable_without_automatic_delegation(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'), final,
            *qa_round(), final, *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 2)
        self.assertFalse(rejected[0]['checks'][-1]['passed'])
        self.assertEqual(rejected[0]['checks'][-1]['id'], 'current_source_qa')
        self.assertEqual(rejected[1]['checks'][-1]['id'], 'release_after_current_qa')
        published = [e for e in runner.events if e['kind'] == 'finished' and e['role'] == 'release']
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]['evidence'], {})
        self.assertIn('software_qa_bundle_sha256', published[0])

    def test_source_change_after_qa_requires_new_qa_and_new_release(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            *qa_round(), *release_round(),
            tool('update', 'app.py', 'VALUE = 2\n'), final,
            *qa_round(), final, *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        checks = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual([e['checks'][-1]['id'] for e in checks],
                         ['current_source_qa', 'release_after_current_qa'])
        published = [e for e in runner.events if e['kind'] == 'finished' and e['role'] == 'release']
        self.assertNotEqual(published[0]['software_qa_bundle_sha256'],
                            published[1]['software_qa_bundle_sha256'])

    def test_unselected_qa_cannot_complete(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'page.html', '<p>Actual frontend</p>'),
            *qa_round(('app.py', 'page.html')), *release_round(),
            dict(action='finish', text='Not selecting QA.', evidence_ids=[]), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 1)
        self.assertTrue(all(e['checks'][-1]['id'] == 'current_source_qa' for e in rejected))

    def test_execution_side_effect_cannot_reuse_old_qa_hash(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'mutate.py',
                 'from pathlib import Path\nPath("app.py").write_text("VALUE = 2\\n")\n'),
            *qa_round(('app.py', 'mutate.py')), *release_round(),
            tool('run', 'mutate.py'), final,
            *qa_round(('app.py', 'mutate.py')), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]['checks'][-1]['id'], 'current_source_qa')

    def test_disabled_gate_preserves_existing_teams(self):
        result, _ = self.run_actions([final], enabled=False)
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_write_then_revert_still_requires_revalidation(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            *qa_round(), *release_round(),
            tool('update', 'app.py', 'VALUE = 2\n'),
            tool('update', 'app.py', 'VALUE = 1\n'), final,
            *qa_round(), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]['checks'][-1]['id'], 'current_source_qa')

    def test_read_only_qa_delivery_is_not_execution_evidence(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            dict(action='delegate', to='qa', goal='Inspect the source.', artifacts=['app.py']),
            ACCEPT,
            lambda c: tool('read', c['authorized_artifacts']['workspace_path'] + '/app.py'),
            finish_qa, final,
            *qa_round(), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]['checks'][-1]['id'], 'current_source_qa')

    def test_independent_qa_cannot_be_its_own_root_ancestor(self):
        result, runner = self.run_actions([], lead='qa')
        self.assertEqual(result.status, 'failed')
        self.assertNotIn('qa', runner.choice_schema('plan')['properties']['lead']['enum'])
        self.assertFalse(any(e['kind'] == 'tool' for e in runner.events))

    def test_missing_source_after_execution_is_reported_for_repair_not_recreated(self):
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'remove.py', 'from pathlib import Path\nPath("app.py").unlink()\n'),
            *qa_round(('app.py', 'remove.py')), *release_round(),
            tool('run', 'remove.py'), final,
            tool('create', 'app.py', 'VALUE = 2\n'),
            *qa_round(('app.py', 'remove.py')), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        failed_reads = [e for e in runner.events if e['kind'] == 'artifact_read'
                        and e['role'] == 'dev' and e['status'] == 'failed']
        self.assertEqual(len(failed_reads), 1)
        rejected = [e for e in runner.events if e['kind'] == 'verification' and e['status'] == 'rejected']
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]['checks'][-1]['id'], 'current_source_qa')

    def test_lead_can_coordinate_dev_qa_and_release_without_owning_the_source(self):
        result, _ = self.run_actions([
            dict(action='delegate', to='dev', goal='Implement, verify and release.'),
            ACCEPT, tool('create', 'app.py', 'VALUE = 1\n'),
            *qa_round(), *release_round(), final, final], lead='lead')
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_release_can_be_the_negotiated_root_without_self_delegation(self):
        result, _ = self.run_actions([
            dict(action='delegate', to='dev', goal='Implement and get independent QA.'),
            ACCEPT, tool('create', 'app.py', 'VALUE = 1\n'),
            *qa_round(), final, final], lead='release')
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_stale_document_returns_release_to_source_owner_for_revalidation(self):
        def repair(context):
            self.assertEqual(context['workspace_scope']['owner'], 'dev')
            notice = context['history'][-1]
            self.assertEqual(notice['status'], 'blocked')
            self.assertEqual(notice['recipient'], 'release')
            self.assertEqual(notice['software_delivery_checks'][0]['file_issues'],
                             [{'path': 'README.md', 'issue': 'content_changed'}])
            self.assertEqual(notice['software_delivery_checks'][0]['source_owner'], 'dev')
            return qa_round(('app.py', 'README.md'))[0]

        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'README.md', 'Initial usage.\n'),
            *qa_round(('app.py', 'README.md')),
            tool('update', 'README.md', 'Usage including QA limitations.\n'),
            *release_round(), repair, *qa_round(('app.py', 'README.md'))[1:],
            final, *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        blocked, = [e for e in runner.events if e['kind'] == 'software_release_blocked']
        blocked_record = runner.log.get(blocked['child_task_id'])
        if blocked_record is None:
            self.fail('Blocked release task was not recorded')
        self.assertEqual(blocked_record.status, 'failed')
        successful, = [e for e in runner.events if e['kind'] == 'finished' and e['role'] == 'release']
        self.assertEqual(successful['evidence'], {})
        recovered, = [e for e in runner.events if e['kind'] == 'delegation_recovered']
        self.assertEqual(recovered['replacement_task_id'], successful['task_id'])
        self.assertEqual(recovered['rejected_task_ids'], [blocked['child_task_id']])

    def test_missing_source_release_feedback_identifies_failed_read(self):
        def repair(context):
            self.assertEqual(context['workspace_scope']['owner'], 'dev')
            check = context['history'][-1]['software_delivery_checks'][0]
            self.assertEqual(check['file_issues'], [{'path': 'app.py', 'issue': 'read_failed'}])
            return tool('create', 'app.py', 'VALUE = 2\n')

        result, _ = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'remove.py', 'from pathlib import Path\nPath("app.py").unlink()\n'),
            *qa_round(('app.py', 'remove.py')), tool('run', 'remove.py'),
            *release_round(), repair, *qa_round(('app.py', 'remove.py')),
            *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_release_feedback_identifies_source_writes_even_when_bytes_are_restored(self):
        def repair(context):
            check = context['history'][-1]['software_delivery_checks'][0]
            self.assertEqual(check['file_issues'], [{'path': 'app.py', 'issue': 'written_after_qa'}])
            return qa_round()[0]

        result, _ = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'), *qa_round(),
            tool('update', 'app.py', 'VALUE = 2\n'),
            tool('update', 'app.py', 'VALUE = 1\n'),
            *release_round(), repair, *qa_round()[1:], *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_incomplete_source_handoff_is_repaired_before_creating_qa(self):
        result, _ = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'page.html', '<p>Actual frontend</p>'),
            qa_round()[0], *qa_round(('app.py', 'page.html')),
            *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_missing_top_level_artifacts_is_corrected_before_qa_exists(self):
        def corrected(context):
            self.assertEqual(context['workspace_scope']['owner'], 'dev')
            self.assertFalse(any('delegated_task' in item for item in context['history']))
            return qa_round()[0]

        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            dict(action='delegate', to='qa', goal='All source was handed over in this message.'),
            corrected, *qa_round()[1:], *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)
        invalid, = [e for e in runner.events if e['kind'] == 'invalid_response']
        self.assertIn('artifacts', invalid['error'])
        self.assertFalse(any(e['kind'] == 'artifact_read' for e in runner.events[:runner.events.index(invalid)]))
        delegated = [e for e in runner.events if e['kind'] == 'delegated' and e['recipient'] == 'qa']
        self.assertEqual(len(delegated), 1)

    def test_repeated_missing_handoff_does_not_extend_protocol_retry_budget(self):
        missing = dict(action='delegate', to='qa', goal='Source paths are in the goal, not artifacts.')
        result, runner = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'), missing, missing,
            *qa_round(), *release_round(), final])
        self.assertEqual(result.status, 'failed')
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'invalid_response']), 2)
        self.assertFalse(any(e['kind'] in ('delegated', 'artifact_read', 'artifacts_authorized')
                             for e in runner.events))

    def test_document_only_handoff_does_not_replace_actual_source(self):
        result, _ = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'README.md', 'Usage only.\n'),
            dict(action='delegate', to='qa', goal='Test this implementation.', artifacts=['README.md']),
            *qa_round(('app.py', 'README.md')), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_deleted_and_failed_source_changes_do_not_pollute_handoff_requirements(self):
        result, _ = self.run_actions([
            tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'page.html', '<p>Removed frontend</p>'),
            tool('delete', 'page.html'), tool('delete', 'missing.py'),
            *qa_round(), *release_round(), final])
        self.assertEqual(result.status, 'succeeded', result.results)

    def test_disabled_gate_keeps_qa_delegation_without_artifacts_valid(self):
        result, runner = self.run_actions([
            dict(action='delegate', to='qa', goal='Review the supplied text without source files.'),
            ACCEPT, dict(action='finish', text='Text review complete.', evidence_ids=[]), final], enabled=False)
        self.assertEqual(result.status, 'succeeded', result.results)
        self.assertFalse(any(e['kind'] == 'invalid_response' for e in runner.events))

    def test_blocked_release_does_not_disclose_unshared_source_paths(self):
        def inspect(context):
            self.assertEqual(context['workspace_scope']['owner'], 'lead')
            notice = context['history'][-1]
            self.assertEqual(notice['status'], 'blocked')
            self.assertEqual(notice['software_delivery_checks'][0]['file_issues'], [])
            self.assertNotIn('private-usage.md', str(notice))
            self.assertEqual(context['available_evidence_ids'], [])
            return dict(action='fail', reason='Source owner must repair the snapshot.')

        result, runner = self.run_actions([
            dict(action='delegate', to='dev', goal='Implement and test privately.'),
            ACCEPT, tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'private-usage.md', 'Private working notes.\n'),
            *qa_round(('app.py', 'private-usage.md')),
            tool('update', 'private-usage.md', 'Updated private working notes.\n'),
            dict(action='finish', text='Implementation complete.', evidence_ids=[]),
            *release_round(), inspect], lead='lead')
        self.assertEqual(result.status, 'failed')
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'software_release_blocked']), 1)

    def test_root_release_and_ordinary_fail_keep_existing_termination_semantics(self):
        result, runner = self.run_actions([
            dict(action='delegate', to='dev', goal='Implement and test.'),
            ACCEPT, tool('create', 'app.py', 'VALUE = 1\n'),
            tool('create', 'README.md', 'Initial.\n'),
            *qa_round(('app.py', 'README.md')),
            tool('update', 'README.md', 'Changed.\n'), final, final,
            dict(action='fail', reason='Root cannot repair the source itself.')], lead='release')
        self.assertEqual(result.status, 'failed')
        self.assertFalse(any(e['kind'] == 'software_release_blocked' for e in runner.events))
        for enabled in (False, True):
            with self.subTest(software_delivery=enabled):
                result, runner = self.run_actions([
                    dict(action='delegate', to='release', goal='Prepare notes.'),
                    ACCEPT, dict(action='fail', reason='Explicit unrecoverable failure.')], enabled=enabled)
                self.assertEqual(result.status, 'failed')
                self.assertFalse(any(e['kind'] == 'software_release_blocked' for e in runner.events))
