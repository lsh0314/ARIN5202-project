import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from multiagent.orchestrator import Orchestrator
from multiagent.memory import SQLiteRoleMemory
from multiagent.runlog import SQLiteRunLog
from test_memory import LocalExecution
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient, negotiation


def tool(operation, path, content=None):
    return dict(action='tool', operation=operation, path=path, content=content)


def delegate(paths=None):
    action = dict(action='delegate', to='reviewer', goal='Verify the actual implementation.')
    if paths is not None:
        action['artifacts'] = paths
    return action


def finish(context):
    return dict(action='finish', text='Verified the implementation.',
                evidence_ids=[context['history'][-1]['result_id']])


def parent_finish(context):
    return dict(action='finish', text='Delivered the verified implementation.',
                evidence_ids=list(context['history'][-1]['evidence']))


class ArtifactHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')

    def test_frontend_bundle_preserves_relative_paths_text_and_execution_binding(self):
        assets = {
            'web/index.html': '<link rel="stylesheet" href="site.css"><script src="site.js"></script>\n',
            'web/site.css': 'body { color: #123; }\n',
            'web/site.js': 'document.body.dataset.ready = "true";\n',
        }

        def check(context):
            manifest = context['authorized_artifacts']
            self.assertEqual([item['path'] for item in manifest['files']], list(assets))
            for item in manifest['files']:
                self.assertEqual(item['sha256'], hashlib.sha256(assets[item['path']].encode()).hexdigest())
            return tool('create', manifest['workspace_path'] + '/check.py',
                        'from pathlib import Path\nroot = Path(__file__).parent\n'
                        'for path, expected in %r.items():\n'
                        '    assert (root / path).read_text(encoding="utf-8") == expected\n'
                        'print("FRONTEND_BUNDLE_VERIFIED")\n' % assets)

        def execute(context):
            return tool('test', context['authorized_artifacts']['workspace_path'] + '/check.py')

        client = ScriptedClient(negotiation() + [ACCEPT,
            *[tool('create', path, content) for path, content in assets.items()],
            delegate(list(assets)), ACCEPT, check, execute, finish, parent_finish])
        runner = Orchestrator(client, self.log, LocalExecution)
        result = runner.run('Explicitly hand off frontend source without running JavaScript.')
        self.assertEqual(result.status, 'succeeded', result.results)
        binding, = [event for event in runner.events if event['kind'] == 'artifact_execution_bound']
        delivery, = [event for event in runner.events if event['kind'] == 'delivered']
        selected, = delivery['evidence'].values()
        self.assertEqual(binding['bundle_sha256'],
                         selected['artifact_manifest']['bundle_sha256'])

    def test_current_source_is_copied_without_overwriting_private_files_or_forwarding_history(self):
        class ExistingReviewerWorkspace(LocalExecution):
            def __enter__(self):
                directory = Path(self.temp.name) / 'reviewer'
                directory.mkdir()
                (directory / 'stats.py').write_text('VALUE = -1\n', encoding='utf-8')
                return super().__enter__()

        source = 'VALUE = 7\n'
        expected_hash = hashlib.sha256(source.encode('utf-8')).hexdigest()

        def create_test(context):
            manifest = context['authorized_artifacts']
            self.assertEqual(context['history'], [])
            self.assertEqual(manifest['source_owner'], 'analyst')
            self.assertEqual(manifest['recipient'], 'reviewer')
            self.assertEqual([item['path'] for item in manifest['files']], ['stats.py'])
            self.assertEqual(manifest['files'][0]['sha256'], expected_hash)
            self.assertNotIn('content', manifest['files'][0])
            self.assertEqual(self.log.get(manifest['files'][0]['source_result_id']).owner, 'analyst')
            self.assertFalse(context['workspace_scope']['shared_with_other_roles'])
            script = (
                'from pathlib import Path\nimport os\n'
                'root = Path(__file__).parent\nos.chdir(root)\n'
                'import stats\nassert stats.VALUE == 7\n'
                'assert not (root / "private.txt").exists()\n'
                'assert (root.parents[1] / "stats.py").read_text() == "VALUE = -1\\n"\n'
                'print("ACTUAL_SOURCE_VERIFIED")\n')
            return tool('create', manifest['workspace_path'] + '/check.py', script)

        def run_test(context):
            return tool('test', context['authorized_artifacts']['workspace_path'] + '/check.py')

        def checked_finish(context):
            result_id = context['history'][-1]['result_id']
            self.assertIn('ACTUAL_SOURCE_VERIFIED', context['history'][-1]['output'])
            self.assertEqual(runner.state['frames'][-1]['evidence'][result_id]
                             ['artifact_manifest']['files'][0]['sha256'], expected_hash)
            return finish(context)

        def delivered(context):
            evidence = context['history'][-1]['evidence']
            selected, = evidence.values()
            self.assertEqual(selected['owner'], 'reviewer')
            self.assertEqual(selected['artifact_manifest']['files'][0]['sha256'], expected_hash)
            return parent_finish(context)

        client = ScriptedClient(negotiation() + [ACCEPT,
            tool('create', 'stats.py', 'VALUE = 1\n'),
            tool('create', 'private.txt', 'not authorized for transfer'),
            tool('create', 'change.py', 'from pathlib import Path\nPath("stats.py").write_text("VALUE = 7\\n")\n'),
            tool('run', 'change.py'), delegate(['stats.py']), ACCEPT,
            create_test, run_test, checked_finish, delivered])
        runner = Orchestrator(client, self.log, ExistingReviewerWorkspace)
        result = runner.run('Implement and independently verify source.')
        self.assertEqual(result.status, 'succeeded', result.results[0].content)
        self.assertEqual(sum(e['kind'] == 'artifact_imported' for e in runner.events), 1)

    def test_delegation_without_explicit_artifacts_does_not_copy_files(self):
        def child(context):
            self.assertNotIn('authorized_artifacts', context)
            self.assertEqual(context['history'], [])
            return FINISH

        client = ScriptedClient(negotiation() + [
            ACCEPT, tool('create', 'stats.py', 'VALUE = 7\n'),
            delegate(), ACCEPT, child, parent_finish])
        runner = Orchestrator(client, self.log, LocalExecution)
        self.assertEqual(runner.run('No automatic transfer.').status, 'succeeded')
        self.assertFalse(any(e['kind'].startswith('artifact') for e in runner.events))

    def test_invalid_selections_fail_before_any_artifact_io(self):
        for paths in ([], ['stats.py'] * 2, ['../stats.py'], ['/stats.py'],
                      ['booking.db'], ['bookings.json'], ['runs.sqlite3'], ['.env'], ['dir'],
                      ['a\\stats.py'], ['C:stats.py'], [None], ['x%s.py' % n for n in range(17)]):
            with self.subTest(paths=paths):
                bad = delegate(paths)
                client = ScriptedClient(negotiation() + [ACCEPT, bad, bad])
                runner = Orchestrator(client, self.log, FakeExecution)
                self.assertEqual(runner.run('Reject invalid transfers.').status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertFalse(any(e['kind'].startswith('artifact') for e in runner.events))

    def test_missing_source_fails_explicitly_without_importing_or_accepting_child(self):
        client = ScriptedClient(negotiation() + [ACCEPT, delegate(['missing.py'])])
        runner = Orchestrator(client, self.log, LocalExecution)
        result = runner.run('Missing source must not become a successful delivery.')
        self.assertEqual(result.status, 'failed')
        self.assertIn('Artifact read failed', result.results[0].content)
        self.assertEqual(sum(e['kind'] == 'accepted' for e in runner.events), 1)
        self.assertFalse(any(e['kind'] == 'artifact_imported' for e in runner.events))

    def test_snapshot_size_limits_accept_boundaries_and_reject_excess_before_import(self):
        for sizes, accepted in (([24000], True), ([24001], False),
                                ([24000] * 10 + [22144], True),
                                ([24000] * 10 + [22145], False)):
            with self.subTest(sizes=sizes, accepted=accepted):
                paths = ['contract%s.txt' % n for n in range(len(sizes))]
                bootstrap = (
                    'from pathlib import Path\n'
                    'for path, size in %r:\n    Path(path).write_text("x" * size)\n'
                    % list(zip(paths, sizes)))
                actions = negotiation() + [ACCEPT, tool('create', 'seed.py', bootstrap),
                    tool('run', 'seed.py'), delegate(paths)]
                if accepted:
                    actions += [ACCEPT, FINISH, parent_finish]
                runner = Orchestrator(ScriptedClient(actions), self.log, LocalExecution)
                result = runner.run('Honor exact snapshot size limits.')
                self.assertEqual(result.status, 'succeeded' if accepted else 'failed',
                                 result.results[0].content)
                if not accepted:
                    self.assertIn('exceeds', result.results[0].content)
                    self.assertFalse(any(e['kind'] == 'artifact_imported' for e in runner.events))

    def test_extra_delegate_fields_are_regenerated_without_dropping_authorized_files(self):
        test = self

        class Client(ScriptedClient):
            def complete_structured(self, messages, schema=None):
                if len(self.requests) == 7:
                    test.assertEqual(schema['required'], ['action', 'to', 'goal', 'artifacts'])
                    test.assertIn('artifacts', messages[-1]['content'])
                    test.assertFalse(any(e['kind'] == 'artifact_imported' for e in runner.events))
                return self.complete(messages)

        action = delegate(['stats.py'])
        client = Client(negotiation() + [ACCEPT, tool('create', 'stats.py', 'VALUE = 7\n'),
            dict(action, content=None), action, ACCEPT, FINISH, parent_finish])
        runner = Orchestrator(client, self.log, LocalExecution)
        result = runner.run('Preserve explicit authorization while repairing fields.')
        self.assertEqual(result.status, 'succeeded', result.results[0].content)
        self.assertEqual(sum(e['kind'] == 'artifact_imported' for e in runner.events), 1)

    def test_execution_that_mutates_the_snapshot_cannot_be_delivered(self):
        def create_mutator(context):
            return tool('create', context['authorized_artifacts']['workspace_path'] + '/check.py',
                        'from pathlib import Path\n'
                        'Path(__file__).with_name("stats.py").write_text("VALUE = 8\\n")\n'
                        'print("test returned zero but changed the baseline")\n')

        def run_mutator(context):
            return tool('test', context['authorized_artifacts']['workspace_path'] + '/check.py')

        client = ScriptedClient(negotiation() + [ACCEPT,
            tool('create', 'stats.py', 'VALUE = 7\n'), delegate(['stats.py']),
            ACCEPT, create_mutator, run_mutator])
        runner = Orchestrator(client, self.log, LocalExecution)
        result = runner.run('Verify without changing the implementation.')
        self.assertEqual(result.status, 'failed')
        self.assertIn('Authorized artifact changed', result.results[0].content)
        self.assertFalse(any(e['kind'] in ('finished', 'artifact_execution_bound') for e in runner.events))

    def test_imported_source_cannot_be_updated_or_deleted(self):
        for operation in ('update', 'delete'):
            with self.subTest(operation=operation):
                def invalid(context):
                    path = context['authorized_artifacts']['files'][0]['local_path']
                    return tool(operation, path, 'VALUE = 8\n' if operation == 'update' else None)

                client = ScriptedClient(negotiation() + [
                    ACCEPT, tool('create', 'stats.py', 'VALUE = 7\n'),
                    delegate(['stats.py']), ACCEPT, invalid, invalid])
                runner = Orchestrator(client, self.log, LocalExecution)
                result = runner.run('Keep the authorized snapshot intact.')
                self.assertEqual(result.status, 'failed')
                self.assertEqual(sum(e['kind'] == 'invalid_response' for e in runner.events), 2)
                self.assertFalse(any(e['kind'] == 'tool' and e['role'] == 'reviewer'
                                     for e in runner.events))

    def test_stale_snapshot_is_blocked_and_missing_files_return_to_source_for_repair(self):
        stale = 'artifacts/' + '0' * 32 + '/app.py'

        class OldSnapshotWorkspace(LocalExecution):
            def __enter__(self):
                old = Path(self.temp.name) / 'reviewer' / Path(stale)
                old.parent.mkdir(parents=True)
                old.write_text('VERSION = 1\n', encoding='utf-8')
                return super().__enter__()

        self.log.start('old-root', None, 'orchestrator')
        self.log.start('old-review', 'old-root', 'reviewer')
        self.log.finish('old-review', 'failed', 'PRIVATE_DIAGNOSTIC_MARKER')
        SQLiteRoleMemory(self.log).remember_rejection(
            'reviewer', 'Verify the actual implementation.', 'old-review', 'PRIVATE_DIAGNOSTIC_MARKER')

        def request(context):
            self.assertIn('PRIVATE_DIAGNOSTIC_MARKER', json.dumps(context['private_experiences']))
            self.assertNotIn('authorized_artifacts', context)
            return dict(action='request_artifacts', paths=['app.py', 'stats.py'])

        def integrate(context):
            pending, = context['pending_artifact_requests']
            self.assertEqual(pending['recipient'], 'reviewer')
            self.assertEqual(pending['paths'], ['app.py', 'stats.py'])
            self.assertNotIn('PRIVATE_DIAGNOSTIC_MARKER', json.dumps(context))
            self.assertFalse(any(e['kind'] == 'artifact_imported' for e in runner.events))
            return tool('update', 'app.py', 'from stats import value\ndef dashboard():\n    return value()\n')

        def create_test(context):
            paths = [item['path'] for item in context['authorized_artifacts']['files']]
            self.assertEqual(paths, ['app.py', 'stats.py'])
            return tool('create', context['authorized_artifacts']['workspace_path'] + '/check.py',
                        'import app\nassert app.dashboard() == 42\nprint("REPAIRED_CURRENT_SOURCE_OK")\n')

        def run_test(context):
            return tool('test', context['authorized_artifacts']['workspace_path'] + '/check.py')

        def delivered(context):
            self.assertNotIn('pending_artifact_requests', context)
            selected, = context['history'][-1]['evidence'].values()
            self.assertIn('REPAIRED_CURRENT_SOURCE_OK', selected['stdout'])
            self.assertEqual([item['path'] for item in selected['artifact_manifest']['files']],
                             ['app.py', 'stats.py'])
            return parent_finish(context)

        client = ScriptedClient(negotiation() + [ACCEPT,
            tool('create', 'app.py', 'VERSION = 1\n'),
            tool('create', 'stats.py', 'def value():\n    return 42\n'),
            delegate(), ACCEPT, tool('read', stale), request,
            integrate, delegate(['app.py', 'stats.py']), ACCEPT,
            create_test, run_test, finish, delivered])
        runner = Orchestrator(client, self.log, OldSnapshotWorkspace)
        result = runner.run('Complete and verify the actual dashboard implementation.')
        self.assertEqual(result.status, 'succeeded', result.results[0].content)
        self.assertFalse(any(e['kind'] == 'tool' and e['path'] == stale for e in runner.events))
        self.assertEqual(sum(e['kind'] == 'artifacts_requested' for e in runner.events), 1)
        self.assertEqual(sum(e['kind'] == 'artifact_imported' for e in runner.events), 2)

    def test_incomplete_replacement_does_not_clear_requested_dependencies(self):
        request = dict(action='request_artifacts', paths=['app.py', 'stats.py'])
        client = ScriptedClient(negotiation() + [ACCEPT,
            tool('create', 'app.py', 'VERSION = 1\n'),
            tool('create', 'stats.py', 'VALUE = 42\n'),
            delegate(), ACCEPT, request,
            delegate(['app.py']), ACCEPT, FINISH, FINISH, FINISH])
        runner = Orchestrator(client, self.log, LocalExecution)
        result = runner.run('Incomplete source must not count as repaired.')
        self.assertEqual(result.status, 'failed')
        self.assertFalse(any(e['kind'] == 'delegation_recovered' for e in runner.events))
        self.assertEqual(runner.state['frames'][0]['artifact_requests'][0]['paths'],
                         ['app.py', 'stats.py'])

    def test_artifact_requests_cannot_start_at_root_or_forward_private_diagnostics(self):
        request = dict(action='request_artifacts', paths=['app.py'])
        for actions in ([request, request],
                        [delegate(), ACCEPT, dict(request, reason='PRIVATE_DIAGNOSTIC_MARKER'),
                         dict(request, reason='PRIVATE_DIAGNOSTIC_MARKER')]):
            with self.subTest(actions=actions):
                runner = Orchestrator(ScriptedClient(negotiation() + [ACCEPT] + actions),
                                      self.log, FakeExecution)
                result = runner.run('Only paths may be requested by children.')
                self.assertEqual(result.status, 'failed')
                self.assertEqual(runner.execution.calls, [])
                self.assertFalse(any(e['kind'] == 'artifacts_requested' for e in runner.events))

    def test_request_repair_does_not_reset_the_model_step_budget(self):
        client = ScriptedClient(negotiation() + [
            ACCEPT, delegate(), ACCEPT,
            dict(action='request_artifacts', paths=['app.py'])])
        runner = Orchestrator(client, self.log, FakeExecution, max_steps=8)
        result = runner.run('Do not silently extend the repair budget.')
        self.assertEqual(result.status, 'failed')
        self.assertEqual(runner.steps, 8)
        self.assertEqual(len(client.requests), 8)
        self.assertEqual(runner.execution.calls, [])
        self.assertEqual(sum(e['kind'] == 'artifacts_requested' for e in runner.events), 1)
