import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import redirect_stderr, redirect_stdout

from multiagent.chat import ROLES, Role
from multiagent.hkgai import ModelError, RetryableModelError
from multiagent.team import TeamScenario
from scripts.run_mid_test import (
    BoundedClient, ROOT, _configure_model_timeout, _file_sha256, _manifest_for, _task_prompt,
    _run_scenario, _write_json, main,
)
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient, negotiation


class BoundaryClient(ScriptedClient):
    model = 'boundary-fixture'
    url = 'controlled://local'
    timeout = 30

    def __init__(self, actions):
        super().__init__(actions)
        self.requirement_goals = []

    def complete_structured(self, messages, schema=None):
        return self.complete(messages)

    def extract_task_requirements(self, goal):
        self.requirement_goals.append(goal)
        return {'delegation_quote': None, 'required_text': [], 'numeric_presentation': None}


class BoundarySession(FakeExecution):
    def __init__(self, run_log, root_task_id, roles):
        super().__init__(run_log, root_task_id)
        self.identity, self.roles = root_task_id, roles

    def checkpoint(self):
        return {'roles': [role.id for role in self.roles], 'identity': self.identity}


class BoundaryFactory:
    preserve_workspace = True
    sessions = {}
    instances = []

    def __init__(self, roles):
        self.roles = roles
        self.session = None
        self.closed = False
        self.instances.append(self)

    def __call__(self, run_log, root_task_id):
        factory = self

        class Context:
            def __enter__(self):
                if factory.session is None:
                    factory.session = BoundarySession(run_log, root_task_id, factory.roles)
                    factory.sessions[root_task_id] = factory.session
                factory.session.root_task_id = root_task_id
                return factory.session

            def __exit__(self, *_args):
                return False

        return Context()

    def restore(self, snapshot, run_log, root_task_id):
        session = self.sessions.get(snapshot['identity'])
        if session is None or session.closed:
            raise RuntimeError('Saved workspace is missing')
        self.session = session
        return session

    def discard(self, snapshot, run_log, root_task_id):
        self.sessions[snapshot['identity']].closed = True

    def close(self):
        self.closed = True
        if self.session is not None:
            self.session.closed = True


class TaskBoundaryRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        role_path = self.root / 'roles.md'
        paths = (self.root / 'task1.md', self.root / 'task2.md')
        role_path.write_text('fixture roles', encoding='utf-8')
        for path in paths:
            path.write_text(path.name, encoding='utf-8')
        self.scenario = TeamScenario('scenario_1', 'Fixture', ROLES,
                                     ('First task.', 'Second task.'), role_path, paths)
        self.output = self.root / 'scenario_1'
        BoundaryFactory.sessions, BoundaryFactory.instances = {}, []
        self.factory_patch = patch('scripts.run_mid_test.TeamWorkspaceFactory', BoundaryFactory)
        self.factory_patch.start()
        self.addCleanup(self.factory_patch.stop)
        self.first_client = BoundaryClient(negotiation() + [ACCEPT, FINISH])
        with patch('scripts.run_mid_test._create_client', return_value=self.first_client), \
                patch('scripts.run_mid_test.handoff_context', side_effect=ValueError('fixture handoff blocked')), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertFalse(_run_scenario(self.scenario, self.output, 3600, 80))
        self.original_records = (self.output / 'results.json').read_bytes()
        self.original_manifest = json.loads((self.output / 'manifest.json').read_text(encoding='utf-8'))

    def test_blocked_success_continues_only_next_task_without_resetting_budget(self):
        boundary = json.loads((self.output / 'continuation.json').read_text(encoding='utf-8'))
        self.assertEqual(boundary['status'], 'blocked')
        self.assertFalse(BoundaryFactory.instances[0].closed)
        self.assertEqual(len(json.loads(self.original_records)), 1)
        self.assertFalse((self.output / 'runner.lock').exists())
        client = BoundaryClient(negotiation() + [ACCEPT, FINISH])
        with patch('scripts.run_mid_test._create_client', return_value=client), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertTrue(_run_scenario(self.scenario, self.output, 3600, 80,
                                          continue_scenario=True))
        records = json.loads((self.output / 'results.json').read_text(encoding='utf-8'))
        self.assertEqual(records[0], json.loads(self.original_records)[0])
        self.assertNotEqual(records[0]['root_task_id'], records[1]['root_task_id'])
        self.assertEqual(client.requirement_goals, [_task_prompt(self.scenario, 2)[0]])
        manifest = json.loads((self.output / 'manifest.json').read_text(encoding='utf-8'))
        count = self.original_manifest['model_calls_total']
        self.assertEqual(manifest['model_calls_total'], count + len(client.requests) + 1)
        self.assertEqual(manifest['request_metrics'][:count], self.original_manifest['request_metrics'])
        self.assertTrue(BoundaryFactory.instances[-1].closed)
        self.assertEqual(json.loads((self.output / 'continuation.json').read_text(encoding='utf-8'))['status'], 'consumed')
        empty = BoundaryClient([])
        with patch('scripts.run_mid_test._create_client', return_value=empty):
            with self.assertRaisesRegex(ValueError, 'consumed'):
                _run_scenario(self.scenario, self.output, 3600, 80, continue_scenario=True)
        self.assertEqual(empty.requests, [])

    def test_still_blocked_continuation_uses_no_calls_and_retains_workspace(self):
        client = BoundaryClient([])
        with patch('scripts.run_mid_test._create_client', return_value=client), \
                patch('scripts.run_mid_test.handoff_context', side_effect=ValueError('still oversized')), \
                redirect_stderr(io.StringIO()):
            self.assertFalse(_run_scenario(self.scenario, self.output, 3600, 80,
                                           continue_scenario=True))
        self.assertEqual(client.requests, [])
        self.assertEqual(client.requirement_goals, [])
        self.assertFalse(BoundaryFactory.instances[-1].closed)
        self.assertEqual((self.output / 'results.json').read_bytes(), self.original_records)

    def test_invalid_or_missing_boundary_and_concurrent_claim_never_execute(self):
        client = BoundaryClient([])
        path = self.output / 'continuation.json'
        original = path.read_bytes()
        with patch('scripts.run_mid_test._create_client', return_value=client):
            with self.assertRaisesRegex(ValueError, 'settings changed'):
                _run_scenario(self.scenario, self.output, 3600, 81, continue_scenario=True)
            changed = json.loads(original)
            changed['root_task_id'] = 'wrong-root'
            _write_json(path, changed)
            with self.assertRaisesRegex(ValueError, 'no longer matches'):
                _run_scenario(self.scenario, self.output, 3600, 80, continue_scenario=True)
            path.unlink()
            with self.assertRaisesRegex(ValueError, 'old runs'):
                _run_scenario(self.scenario, self.output, 3600, 80, continue_scenario=True)
            path.write_bytes(original)
            BoundaryFactory.sessions.clear()
            with self.assertRaisesRegex(RuntimeError, 'workspace is missing'):
                _run_scenario(self.scenario, self.output, 3600, 80, continue_scenario=True)
            lock = self.output / 'runner.lock'
            lock.write_text('another process', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'already claimed'):
                _run_scenario(self.scenario, self.output, 3600, 80, continue_scenario=True)
            self.assertEqual(lock.read_text(), 'another process')
        self.assertEqual(client.requests, [])
        self.assertEqual(client.requirement_goals, [])

    def test_explicit_discard_needs_no_model_and_preserves_task_evidence(self):
        trace = self.output / 'task_1.trace.md'
        before_trace = trace.read_bytes()
        with patch('scripts.run_mid_test.discover_scenarios', return_value=(self.scenario,)), \
                patch('scripts.run_mid_test._create_client') as create, \
                patch('scripts.run_mid_test.load_env') as environment, \
                patch('scripts.run_mid_test._validate_docker') as validate, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--scenario', 'scenario_1', '--output', str(self.root),
                                   '--discard-continuation']), 0)
        create.assert_not_called()
        environment.assert_not_called()
        validate.assert_not_called()
        self.assertEqual((self.output / 'results.json').read_bytes(), self.original_records)
        self.assertEqual(trace.read_bytes(), before_trace)
        self.assertEqual(json.loads((self.output / 'continuation.json').read_text(encoding='utf-8'))['status'], 'discarded')
        self.assertTrue(next(iter(BoundaryFactory.sessions.values())).closed)


class MidTestRunnerTests(unittest.TestCase):
    def test_request_progress_metrics_include_failures_without_prompt_content(self):
        class FakeClient:
            label = 'fixture'
            timeout = 120

            def complete(self, messages):
                raise ModelError('private-error')

        bounded = BoundedClient(FakeClient(), 2)
        messages = [{'role': 'user', 'content': 'private-prompt'}]
        stderr = io.StringIO()
        with redirect_stderr(stderr), patch(
                'scripts.run_mid_test.time.perf_counter', side_effect=[10, 12.5]):
            with self.assertRaisesRegex(ModelError, 'private-error'):
                bounded.complete(messages)
        progress = stderr.getvalue()
        self.assertIn('request 1/2', progress)
        self.assertIn('started', progress)
        self.assertIn('elapsed=2.50s', progress)
        self.assertIn('remaining=1', progress)
        self.assertNotIn('private-prompt', progress)
        self.assertNotIn('private-error', progress)
        self.assertEqual(bounded.request_metrics, [{
            'request_index': 1, 'operation': 'complete', 'status': 'failed',
            'duration_seconds': 2.5, 'input_chars': len('private-prompt'),
        }])
        self.assertEqual(bounded.budget_status(), {
            'requests_used': 1, 'request_limit': 2, 'requests_remaining': 1})

    def test_invalid_request_and_task_limits_are_rejected_before_client_creation(self):
        for option in ('--max-model-calls', '--max-task-steps'):
            for value in ('0', '401'):
                with self.subTest(option=option, value=value), redirect_stderr(io.StringIO()), \
                        patch('scripts.run_mid_test._create_client') as create:
                    with self.assertRaises(SystemExit) as caught:
                        main([option, value, '--output', 'unused'])
                    self.assertEqual(caught.exception.code, 2)
                    create.assert_not_called()

    def test_gateway_retry_is_opt_in_once_and_counts_against_limit(self):
        class FakeClient:
            def __init__(self, outcomes):
                self.outcomes = iter(outcomes)
                self.calls = 0

            def complete(self, _messages):
                self.calls += 1
                outcome = next(self.outcomes)
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome

        with patch('scripts.run_mid_test.time.sleep') as sleep:
            retrying = FakeClient([RetryableModelError(504, 'gateway timeout'), 'ok'])
            bounded = BoundedClient(retrying, 2, retry_gateway_once=True)
            self.assertEqual(bounded.complete([]), 'ok')
            self.assertEqual((retrying.calls, bounded.requests), (2, 2))
            self.assertEqual([item['request_index'] for item in bounded.request_metrics], [1, 2])
            self.assertEqual([item['status'] for item in bounded.request_metrics],
                             ['failed', 'succeeded'])
            sleep.assert_called_once_with(1)

        no_retry = FakeClient([RetryableModelError(504, 'gateway timeout'), 'unused'])
        bounded = BoundedClient(no_retry, 2)
        with self.assertRaises(RetryableModelError):
            bounded.complete([])
        self.assertEqual((no_retry.calls, bounded.requests), (1, 1))

        exhausted = FakeClient([RetryableModelError(504, 'gateway timeout')])
        bounded = BoundedClient(exhausted, 1, retry_gateway_once=True)
        with patch('scripts.run_mid_test.time.sleep') as sleep:
            with self.assertRaisesRegex(ModelError, 'model-call limit'):
                bounded.complete([])
        self.assertEqual((exhausted.calls, bounded.requests), (1, 1))
        sleep.assert_not_called()

    def test_gateway_retry_does_not_repeat_more_than_once(self):
        class FailingClient:
            def __init__(self):
                self.calls = 0

            def complete(self, _messages):
                self.calls += 1
                raise RetryableModelError(503, 'gateway unavailable')

        client = FailingClient()
        bounded = BoundedClient(client, 3, retry_gateway_once=True)
        with patch('scripts.run_mid_test.time.sleep'):
            with self.assertRaises(RetryableModelError):
                bounded.complete([])
        self.assertEqual((client.calls, bounded.requests), (2, 2))

    def test_model_timeout_defaults_to_120_and_respects_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            _configure_model_timeout(None)
            self.assertEqual(os.environ['HKGAI_TIMEOUT_SECONDS'], '120')

        with patch.dict(os.environ, {'HKGAI_TIMEOUT_SECONDS': '90'}):
            _configure_model_timeout(None)
            self.assertEqual(os.environ['HKGAI_TIMEOUT_SECONDS'], '90')
            _configure_model_timeout(150)
            self.assertEqual(os.environ['HKGAI_TIMEOUT_SECONDS'], '150')

        with patch.dict(os.environ, {'HKGAI_TIMEOUT_SECONDS': '77'}, clear=True):
            _configure_model_timeout(None, 'deepseek')
            self.assertEqual(os.environ['DEEPSEEK_TIMEOUT_SECONDS'], '120')
            _configure_model_timeout(90, 'deepseek')
            self.assertEqual(os.environ['DEEPSEEK_TIMEOUT_SECONDS'], '90')
            self.assertEqual(os.environ['HKGAI_TIMEOUT_SECONDS'], '77')

    def test_provider_selection_reaches_scenario_without_fallback(self):
        for provider, limit, steps in (('hkgai', None, None), ('deepseek', None, 40),
                                      ('hkgai', 400, 400), ('deepseek', 400, 400)):
            with self.subTest(provider=provider, limit=limit), tempfile.TemporaryDirectory() as temp, \
                    patch('scripts.run_mid_test.load_env'), \
                    patch('scripts.run_mid_test._configure_model_timeout'), \
                    patch('scripts.run_mid_test.HKGAIClient') as course, \
                    patch('scripts.run_mid_test.DeepSeekClient') as deepseek, \
                    patch('scripts.run_mid_test._validate_docker'), \
                    patch('scripts.run_mid_test._run_scenario', return_value=True) as run:
                arguments = ['--scenario', 'scenario_1', '--output',
                             str(Path(temp) / 'new'), '--provider', provider]
                if limit is not None:
                    arguments += ['--max-model-calls', str(limit)]
                if steps is not None:
                    arguments += ['--max-task-steps', str(steps)]
                self.assertEqual(main(arguments), 0)
                self.assertEqual(run.call_args.kwargs['provider'], provider)
                self.assertEqual(run.call_args.args[3], limit if limit is not None else 200)
                self.assertEqual(run.call_args.kwargs['max_task_steps'], steps)
                self.assertEqual(course.call_count, int(provider == 'hkgai'))
                self.assertEqual(deepseek.call_count, int(provider == 'deepseek'))

    def test_resume_fingerprint_covers_orchestration_and_runtime_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            role_path = root / 'roles.md'
            task_paths = (root / 'task1.md', root / 'task2.md')
            role_path.write_text('roles', encoding='utf-8')
            for path in task_paths:
                path.write_text(path.name, encoding='utf-8')
            scenario = TeamScenario(
                'scenario_1', 'Scenario 1: fixture',
                (Role('lead', 'Lead', 'Coordinate.'),),
                ('task one', 'task two'), role_path, task_paths)
            client = SimpleNamespace(
                model='fixture-model', url='https://example.invalid', timeout=30)

            original = _manifest_for(scenario, 3600, 80, client)
            retry_enabled = _manifest_for(
                scenario, 3600, 80, client, retry_gateway_once=True)
            self.assertFalse(original['retry_gateway_once'])
            self.assertTrue(retry_enabled['retry_gateway_once'])
            self.assertEqual(original['max_steps_per_task'], 80)
            smaller_steps = _manifest_for(
                scenario, 3600, 80, client, max_task_steps=40)
            self.assertEqual(smaller_steps['max_steps_per_task'], 40)
            self.assertEqual(smaller_steps['model_call_limit'], 80)
            experimental = _manifest_for(scenario, 3600, 80, client, provider='deepseek')
            self.assertTrue(original['experiment_only'])
            self.assertEqual(original['task_input_mode'], 'original_with_user_confirmed_scope')
            self.assertIn('Aurora、Beacon、Cedar', original['tasks'][0]['confirmed_scope'])
            self.assertIn('30分钟', original['tasks'][1]['confirmed_scope'])
            other_scenario = TeamScenario(
                'scenario_2', scenario.title, scenario.roles, scenario.tasks,
                scenario.role_path, scenario.task_paths)
            self.assertFalse(_manifest_for(other_scenario, 3600, 80, client)['experiment_only'])
            for index, task in enumerate(other_scenario.tasks, start=1):
                self.assertEqual(_task_prompt(other_scenario, index), (task, None))
            self.assertEqual(experimental['provider'], 'deepseek')
            self.assertTrue(experimental['experiment_only'])
            self.assertEqual(experimental['structured_output_mode'],
                             'json_object_with_local_validation')
            target = ROOT / 'multiagent' / 'human_orchestrator.py'
            original_hash = _file_sha256

            def changed_hash(path):
                if Path(path).resolve() == target.resolve():
                    return '0' * 64
                return original_hash(path)

            with patch('scripts.run_mid_test._file_sha256', side_effect=changed_hash):
                changed = _manifest_for(scenario, 3600, 80, client)
            self.assertNotEqual(original['runtime_sha256'], changed['runtime_sha256'])
            self.assertEqual(original['version'], 2)
            for index, name in enumerate(('_SCENARIO_1_BOOKING_SCOPE', '_SCENARIO_1_DASHBOARD_SCOPE')):
                with self.subTest(scope=name), patch(
                        'scripts.run_mid_test.' + name,
                        original['tasks'][index]['confirmed_scope'] + '\nChanged requirement.'):
                    changed_scope = _manifest_for(scenario, 3600, 80, client)
                self.assertEqual(original['runtime_sha256'], changed_scope['runtime_sha256'])
                self.assertEqual(original['tasks'][index]['sha256'], changed_scope['tasks'][index]['sha256'])
                self.assertNotEqual(original['tasks'][index]['prompt_sha256'],
                                    changed_scope['tasks'][index]['prompt_sha256'])
                self.assertEqual(original['tasks'][1 - index]['prompt_sha256'],
                                 changed_scope['tasks'][1 - index]['prompt_sha256'])

    def test_confirmed_scopes_reach_extraction_negotiation_and_shared_input(self):
        class RecordingClient(ScriptedClient):
            model = 'fixture-model'
            url = 'controlled://local'
            timeout = 30

            def __init__(self, actions):
                super().__init__(actions)
                self.requirement_goals = []

            def complete_structured(self, messages, schema=None):
                return self.complete(messages)

            def extract_task_requirements(self, goal):
                self.requirement_goals.append(goal)
                return {'delegation_quote': None, 'required_text': [], 'numeric_presentation': None}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            role_path = root / 'roles.md'
            paths = (root / 'task1.md', root / 'task2.md')
            role_path.write_text('fixture roles', encoding='utf-8')
            for path in paths:
                path.write_text('unchanged original input', encoding='utf-8')
            scenario = TeamScenario(
                'scenario_1', 'Fixture', ROLES, ('Original booking task.', 'Original dashboard task.'),
                role_path, paths)
            client = RecordingClient(
                negotiation() + [ACCEPT, FINISH] + negotiation() + [ACCEPT, FINISH])
            factory = Mock(side_effect=lambda **options: FakeExecution(**options))
            factory.preserve_workspace = False
            output = root / 'evidence'
            with patch('scripts.run_mid_test.HKGAIClient', return_value=client), \
                    patch('scripts.run_mid_test.TeamWorkspaceFactory', return_value=factory), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertTrue(_run_scenario(scenario, output, 3600, 200))
            booking = client.requirement_goals[0]
            self.assertTrue(booking.startswith(scenario.tasks[0] + '\n\n'))
            for requirement in ('Aurora、Beacon、Cedar', '容量暂不填', '09:00–18:00',
                                '预订粒度30分钟', '不允许跨日', '允许背靠背',
                                '保留原记录并标记cancelled', '不增加登录账号', 'UTC+8',
                                '暂不部署公网', '不导入历史表格', 'JSON文件持久化',
                                '顶层artifacts'):
                self.assertIn(requirement, booking)
            self.assertNotIn('最近30个自然日', booking)
            effective = client.requirement_goals[1]
            self.assertTrue(effective.startswith(scenario.tasks[1] + '\n\n'))
            for requirement in ('最近30个自然日', '最大跨度365天', '分母为零时显示“—”',
                                '30分钟粒度', '本次不新增利用率', '则选A，只读JSON',
                                '不迁移、不导入、不同步、不双写', 'artifacts字段'):
                self.assertIn(requirement, effective)
            for index, prompt in enumerate(client.requirement_goals):
                negotiation_input = json.loads(client.requests[index * 6][1]['content'])
                acceptance_input = json.loads(client.requests[index * 6 + 4][1]['content'])
                self.assertEqual(negotiation_input['goal'], prompt)
                self.assertEqual(acceptance_input['shared_task_input']['text'], prompt)
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            results = json.loads((output / 'results.json').read_text(encoding='utf-8'))
            self.assertIn('则选A，只读JSON', manifest['tasks'][1]['confirmed_scope'])
            self.assertIn('保留原记录并标记cancelled', manifest['tasks'][0]['confirmed_scope'])
            self.assertTrue(manifest['experiment_only'])
            self.assertTrue(all(record['experiment_only'] for record in results))
            for path in paths:
                self.assertEqual(path.read_text(encoding='utf-8'), 'unchanged original input')

    def test_json_evidence_write_preserves_previous_file_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'state.json'
            original = '{"old": true}\n'
            path.write_text(original, encoding='utf-8')
            with patch('multiagent.evaluation.os.replace',
                       side_effect=OSError('replace failed')):
                with self.assertRaisesRegex(OSError, 'replace failed'):
                    _write_json(path, {'new': True})
            self.assertEqual(path.read_text(encoding='utf-8'), original)
            self.assertEqual(list(Path(temp).glob('state.json.*.tmp')), [])

            _write_json(path, {'new': True})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'new': True})

    def test_waiting_workspace_is_preserved_when_terminal_input_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            role_path = root / 'roles.md'
            task_path = root / 'task1.md'
            role_path.write_text('roles', encoding='utf-8')
            task_path.write_text('task', encoding='utf-8')
            scenario = TeamScenario(
                'scenario_1', 'Scenario 1: fixture',
                (Role('lead', 'Lead', 'Coordinate.'),),
                ('task',), role_path, (task_path,))
            raw_client = SimpleNamespace(
                model='fixture-model', url='https://example.invalid', timeout=30)
            waiting_turn = SimpleNamespace(
                task_id='root-task', status='waiting', results=[])
            request = {
                'request_id': 'request-1', 'root_id': 'root-task',
                'kind': 'clarify', 'payload': '{}',
            }
            runner_options = {}

            class FakeWorkspaceFactory:
                instances = []

                def __init__(self, _roles):
                    self.closed = False
                    self.roles = _roles
                    self.instances.append(self)

                def close(self):
                    self.closed = True

            class FakeRunner:
                def __init__(self, *_args, **_kwargs):
                    runner_options.update(_kwargs)
                    self.configuration = (_args, _kwargs)
                    self.store = SimpleNamespace(pending=lambda: [request])

                def run(self, goal, team_context=None):
                    self.goal = goal
                    self.team_context = team_context
                    return waiting_turn

                def save_trace(self, path):
                    Path(path).write_text('trace', encoding='utf-8')

            output = root / 'evidence'
            progress = io.StringIO()
            with patch('scripts.run_mid_test.DeepSeekClient', return_value=raw_client), \
                    patch('scripts.run_mid_test.TeamWorkspaceFactory',
                          FakeWorkspaceFactory), \
                    patch('scripts.run_mid_test.HumanOrchestrator', FakeRunner), \
                    patch('builtins.input', side_effect=EOFError), redirect_stdout(progress):
                with self.assertRaises(EOFError):
                    _run_scenario(scenario, output, 3600, 64, provider='deepseek',
                                  max_task_steps=40)

            self.assertEqual(runner_options['max_steps'], 40)
            self.assertIn('task 1: started', progress.getvalue())
            self.assertIn('remaining_calls=64', progress.getvalue())
            self.assertFalse(FakeWorkspaceFactory.instances[-1].closed)
            results = json.loads((output / 'results.json').read_text(encoding='utf-8'))
            self.assertEqual(results[0]['status'], 'waiting')
            self.assertEqual(results[0]['provider'], 'deepseek')
            self.assertTrue(results[0]['experiment_only'])
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['request_metrics'], [])
            self.assertEqual(manifest['max_steps_per_task'], 40)
            with patch('scripts.run_mid_test.DeepSeekClient', return_value=raw_client):
                with self.assertRaisesRegex(ValueError, 'settings changed'):
                    _run_scenario(scenario, output, 3600, 64,
                                  resume_request='request-1', provider='deepseek',
                                  max_task_steps=41)
            with patch('scripts.run_mid_test.HKGAIClient', return_value=raw_client), \
                    patch('scripts.run_mid_test.HumanOrchestrator') as runner:
                with self.assertRaisesRegex(ValueError, 'settings changed'):
                    _run_scenario(scenario, output, 3600, 64, resume_request='request-1')
                runner.assert_not_called()


if __name__ == '__main__':
    unittest.main()
