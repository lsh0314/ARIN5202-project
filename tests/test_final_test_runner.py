import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from multiagent.human import digest
from scripts.run_final_test import (
    DEFAULT_INPUT, WEB_REQUIREMENT, _expected_manifest, _export_application,
    load_task_package, main, recover_export, run_experiment,
)


def bundle_fixture(contents):
    root = 'root-1'
    base = 'artifacts/qa-task'
    files = [{
        'path': path, 'local_path': base + '/' + path,
        'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
    } for path, content in contents.items()]
    manifest = {
        'source_owner': 'dev', 'source_root_task_id': root, 'source_task_id': 'dev-task',
        'recipient': 'qa',
        'workspace_path': base, 'files': files,
    }
    manifest['bundle_sha256'] = digest(manifest)
    event = {
        'kind': 'finished', 'task_id': 'dev-task', 'recipient': 'human',
        'software_qa_bundle_sha256': manifest['bundle_sha256'],
        'evidence': {'test': {'owner': 'qa', 'operation': 'test',
                              'artifact_manifest': manifest}},
    }
    return root, manifest, [event]


class FixtureSession:
    def __init__(self, contents):
        self.contents = contents

    def call_tool(self, role, operation, path):
        content = self.contents[path.removeprefix('artifacts/qa-task/')]
        result = SimpleNamespace(role_id=role, status='succeeded', stdout=content)
        return SimpleNamespace(status='succeeded', results=[result])

    def checkpoint(self):
        return {'fixture': 'preserved'}


class FinalTestPackageTests(unittest.TestCase):
    def test_loads_exactly_four_roles_and_only_the_fenced_task_prompt(self):
        scenario, metadata = load_task_package(DEFAULT_INPUT)
        self.assertEqual(scenario.scenario_id, 'final_test_equipment_lending')
        self.assertEqual({role.id for role in scenario.roles},
                         {'lead', 'dev', 'qa', 'release'})
        self.assertEqual(len(scenario.tasks), 1)
        self.assertTrue(scenario.tasks[0].startswith('Our student society lends'))
        self.assertNotIn('Task 1: Equipment Lending System', scenario.tasks[0])
        self.assertEqual(metadata['task_sha256'],
                         hashlib.sha256(scenario.task_paths[0].read_bytes()).hexdigest())

    def test_dry_run_has_no_client_docker_or_output_side_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'must-not-exist'
            with patch('scripts.run_final_test.load_env') as load_env, \
                    patch('scripts.run_final_test._validate_docker') as docker, \
                    patch('scripts.run_final_test.DeepSeekClient') as client:
                self.assertEqual(main([
                    '--input', str(DEFAULT_INPUT), '--output', str(output), '--dry-run',
                ]), 0)
            load_env.assert_not_called()
            docker.assert_not_called()
            client.assert_not_called()
            self.assertFalse(output.exists())

    def test_manifest_marks_no_external_tools_and_shared_request_budget(self):
        scenario, package = load_task_package(DEFAULT_INPUT)
        manifest = _expected_manifest(
            scenario, package, 300, 400, 400, 3600,
            SimpleNamespace(model='fixture-model', url='fixture://local', timeout=300))
        self.assertTrue(manifest['software_delivery'])
        self.assertFalse(manifest['web_tools_enabled'])
        self.assertFalse(manifest['sandbox_network_enabled'])
        self.assertEqual(manifest['model_call_limit'], 400)
        self.assertEqual(manifest['model_timeout_seconds'], 300)
        self.assertFalse(manifest['retry_gateway_once'])

    def test_package_rejects_missing_role_or_task_code_block(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / '01_role_initialization.md').write_text('# no roles', encoding='utf-8')
            (directory / '02_task.md').write_text('# Task 1: Empty\nNo fenced prompt.', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Expected exactly the lead/dev/qa/release roles'):
                load_task_package(directory)

    def test_exports_selected_verified_files_with_exact_bytes(self):
        contents = {'web/index.html': '<h1>借用</h1>\n', 'README.md': 'Run locally\n'}
        root, manifest, events = bundle_fixture(contents)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            export = _export_application(events, root, FixtureSession(contents), output)
            self.assertEqual(export['bundle_sha256'], manifest['bundle_sha256'])
            for path, content in contents.items():
                self.assertEqual((output / 'application' / path).read_bytes(), content.encode('utf-8'))
            with self.assertRaises(FileExistsError):
                _export_application(events, root, FixtureSession(contents), output)

    def test_export_rejects_changed_or_unsafe_files_without_partial_output(self):
        for path, changed in [('index.html', True), ('../escape', False)]:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as temp:
                root, _, events = bundle_fixture({path: 'original'})
                contents = {path: 'changed' if changed else 'original'}
                output = Path(temp)
                with self.assertRaises((ValueError, RuntimeError)):
                    _export_application(events, root, FixtureSession(contents), output)
                self.assertFalse((output / 'application').exists())
                self.assertEqual(list(output.iterdir()), [])

    def test_experiment_appends_web_requirement_and_exports_before_cleanup(self):
        contents = {'index.html': '<h1>Web app</h1>', 'README.md': 'Run server'}
        root, _, events = bundle_fixture(contents)
        session = FixtureSession(contents)
        workspace = SimpleNamespace(session=session, close=unittest.mock.Mock())
        runner = SimpleNamespace(
            events=events, store=SimpleNamespace(pending=lambda: []),
            save_trace=lambda path: Path(path).write_text('trace', encoding='utf-8'),
        )
        turn = SimpleNamespace(task_id=root, status='succeeded',
                               results=[SimpleNamespace(content='done')])
        runner.run = unittest.mock.Mock(return_value=turn)
        scenario, package = load_task_package(DEFAULT_INPUT)
        with tempfile.TemporaryDirectory() as temp, \
                patch('scripts.run_final_test.DeepSeekClient',
                      return_value=SimpleNamespace(model='test', url='local')), \
                patch('scripts.run_final_test.TeamWorkspaceFactory', return_value=workspace), \
                patch('scripts.run_final_test.HumanOrchestrator', return_value=runner):
            output = Path(temp) / 'run'
            self.assertTrue(run_experiment(scenario, package, output))
            self.assertEqual(runner.run.call_args.args[0],
                             scenario.tasks[0] + '\n\n' + WEB_REQUIREMENT)
            self.assertEqual((output / 'application' / 'index.html').read_text(encoding='utf-8'),
                             contents['index.html'])
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['scenario_status'], 'succeeded')
            self.assertEqual(manifest['application']['directory'], str(output / 'application'))
            workspace.close.assert_called_once()

    def test_export_failure_is_reported_and_preserves_workspace(self):
        root, _, events = bundle_fixture({'index.html': 'original'})
        session = FixtureSession({'index.html': 'changed'})
        workspace = SimpleNamespace(session=session, close=unittest.mock.Mock())
        runner = SimpleNamespace(
            events=events, store=SimpleNamespace(pending=lambda: []),
            save_trace=lambda path: Path(path).write_text('trace', encoding='utf-8'),
            run=lambda goal: SimpleNamespace(
                task_id=root, status='succeeded', results=[SimpleNamespace(content='done')]),
        )
        scenario, package = load_task_package(DEFAULT_INPUT)
        with tempfile.TemporaryDirectory() as temp, \
                patch('scripts.run_final_test.DeepSeekClient',
                      return_value=SimpleNamespace(model='test', url='local')), \
                patch('scripts.run_final_test.TeamWorkspaceFactory', return_value=workspace), \
                patch('scripts.run_final_test.HumanOrchestrator', return_value=runner):
            output = Path(temp) / 'run'
            with self.assertRaisesRegex(RuntimeError, 'workspace is preserved'):
                run_experiment(scenario, package, output)
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['scenario_status'], 'export_failed')
            self.assertEqual(manifest['workspace_checkpoint'], {'fixture': 'preserved'})
            workspace.close.assert_not_called()

    def test_recovers_saved_export_without_model_or_workspace_cleanup(self):
        contents = {'static/index.html': '<h1>Recovered</h1>', 'README.md': 'Run locally'}
        root, _, events = bundle_fixture(contents)
        checkpoint = {'fixture': 'preserved'}
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            manifest = {'scenario_id': 'final_test_equipment_lending',
                        'scenario_status': 'export_failed', 'workspace_checkpoint': checkpoint}
            (output / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            (output / 'results.json').write_text(
                json.dumps([{'root_task_id': root, 'status': 'succeeded'}]), encoding='utf-8')
            (output / 'task_1.trace.md').write_text(
                '```json\n' + json.dumps(events[0]) + '\n```\n', encoding='utf-8')
            with patch('scripts.run_final_test.ExecutionSession.restore',
                       return_value=FixtureSession(contents)) as restore, \
                    patch('scripts.run_final_test.DeepSeekClient') as client:
                recover_export(output)
            restore.assert_called_once_with(checkpoint, None, root)
            client.assert_not_called()
            self.assertEqual((output / 'application' / 'static' / 'index.html')
                             .read_text(encoding='utf-8'), contents['static/index.html'])
            saved = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['scenario_status'], 'succeeded')
            self.assertIn('export_recovered_at', saved)


if __name__ == '__main__':
    unittest.main()
