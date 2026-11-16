import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from multiagent.chat import Role
from multiagent.orchestrator import Orchestrator
from multiagent.orchestrator import _control_character_finish_retry_schema
from multiagent.runlog import SQLiteRunLog
from multiagent.team import (
    TeamScenario, TeamWorkspaceFactory, discover_scenarios, handoff_context,
)
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient


ROOT = Path(__file__).resolve().parents[1]
MID_TEST = ROOT / 'Mid_Test'
TEAM = (
    Role('lead', 'Technical Lead', 'Coordinate delivery.'),
    Role('dev', 'Developer', 'Implement software.'),
    Role('qa', 'Test Engineer', 'Validate user outcomes.'),
    Role('release', 'Release Manager', 'Prepare releases.'),
)


class TeamInputTests(unittest.TestCase):
    def test_mid_test_defines_three_four_role_two_task_scenarios(self):
        if not MID_TEST.is_dir():
            self.skipTest('Mid_Test data is supplied separately from the source tree')
        scenarios = discover_scenarios(MID_TEST)
        self.assertEqual([scenario.scenario_id for scenario in scenarios],
                         ['scenario_1', 'scenario_2', 'scenario_3'])
        for scenario in scenarios:
            with self.subTest(scenario=scenario.scenario_id):
                self.assertEqual(len(scenario.roles), 4)
                self.assertEqual(len(scenario.tasks), 2)
                self.assertTrue(all(role.instructions for role in scenario.roles))
                self.assertTrue(all(task for task in scenario.tasks))

    def test_scenario_rejects_missing_role_or_task_files(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / 'scenario_1_fixture'
            directory.mkdir()
            (directory / '01_role_initialization.md').write_text('invalid', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'required local file'):
                from multiagent.team import load_scenario
                load_scenario(directory)

    def test_discovery_rejects_duplicate_scenario_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'scenario_1_first').mkdir()
            (root / 'scenario_1_second').mkdir()
            scenario = TeamScenario(
                'scenario_1', 'Scenario 1: fixture', (), (), root, ())
            with patch('multiagent.team.load_scenario', return_value=scenario):
                with self.assertRaisesRegex(ValueError, 'Duplicate Mid_Test scenario ID'):
                    discover_scenarios(root)

    def test_handoff_only_accepts_completed_single_result(self):
        from multiagent.chat import TaskResult, Turn
        completed = Turn('root', ('lead',), 'task', 'succeeded', (
            TaskResult('role-task', 'root', 'lead', ('human',), 'task',
                       'succeeded', 'Created the booking system.'),
        ))
        self.assertIn('Created the booking system.', handoff_context(completed))
        with self.assertRaisesRegex(ValueError, 'completed team task'):
            handoff_context(Turn('root', ('lead',), 'task', 'failed', completed.results))

    def test_large_handoff_reuses_published_manifests_without_losing_text_or_evidence(self):
        from multiagent.chat import TaskResult, Turn
        manifest = {'source_owner': 'dev', 'files': [{'path': 'app.py', 'note': 'source' * 900}]}
        evidence = {str(i): {'owner': 'qa', 'operation': 'test', 'path': 'qa%s.py' % i,
                             'stdout': 'PASS %s\n' % i, 'artifact_manifest': manifest}
                    for i in range(5)}
        delivery = {'kind': 'finished', 'task_id': 'role-task', 'role': 'lead',
                    'recipient': 'human', 'text': 'Complete delivery.\nKeep all lines.',
                    'evidence': evidence, 'verification_status': 'passed'}
        turn = Turn('root', ('lead',), 'task', 'succeeded', (
            TaskResult('role-task', 'root', 'lead', ('human',), 'task', 'succeeded',
                       delivery['text'] + '\n' + json.dumps(evidence)),))
        events = [dict(kind='memory_saved', private_diagnostic='DO_NOT_FORWARD'), delivery]
        saved = json.dumps(events)
        compact = handoff_context(turn, events=events)
        self.assertLessEqual(len(compact), 20000)
        self.assertNotIn('DO_NOT_FORWARD', compact)
        payload = json.loads(compact.split('\n', 1)[1])
        self.assertEqual(payload['delivery_text'], delivery['text'])
        self.assertEqual(payload['verification_status'], 'passed')
        self.assertEqual(len(payload['artifact_manifests']), 1)
        restored = {}
        for key, value in payload['evidence'].items():
            restored[key] = dict(value)
            restored[key]['artifact_manifest'] = payload['artifact_manifests'][
                value['artifact_manifest']['handoff_manifest_index']]
        self.assertEqual(restored, evidence)
        self.assertEqual(json.dumps(events), saved)

    def test_large_handoff_does_not_guess_a_delivery_or_truncate_unique_outputs(self):
        from multiagent.chat import TaskResult, Turn
        turn = Turn('root', ('lead',), 'task', 'succeeded', (
            TaskResult('role-task', 'root', 'lead', ('human',), 'task', 'succeeded', 'x' * 21000),))
        with self.assertRaisesRegex(ValueError, '20000'):
            handoff_context(turn)
        delivery = dict(kind='finished', task_id='role-task', role='lead',
                        recipient='human', text='Complete delivery.', verification_status='passed',
                        evidence={'test': {'owner': 'qa', 'operation': 'test', 'stdout': 'x' * 21000}})
        for index, events in enumerate(([], [dict(delivery, task_id='other-task')],
                                        [dict(delivery, recipient='dev')], [delivery, delivery])):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, 'published delivery'):
                handoff_context(turn, events=events)
        with self.assertRaisesRegex(ValueError, '20000'):
            handoff_context(turn, events=[delivery])


class ConfigurableTeamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = SQLiteRunLog(Path(self.temp.name) / 'runs.sqlite3')
        FakeExecution.instances = []

    def test_malformed_finish_diagnostic_rejects_ambiguous_or_nontext_deliveries(self):
        raw = '{"action":"finish","text":"reported\nresults","evidence_ids":["foreign-id"]}'
        invalid = (
            raw + '{}',
            raw[:-1] + ',"text":"conflicting"}',
            raw[:-1] + ',"report":{}}',
            raw.replace('["foreign-id"]', '[1]'),
            '{"action":"finish","report":{"note":"first\nsecond"},"evidence_ids":[]}',
        )
        for index, proposal in enumerate(invalid):
            with self.subTest(case=index):
                self.assertIsNone(_control_character_finish_retry_schema(proposal, []))

    def test_release_regenerates_malformed_text_without_inheriting_parent_test_ids(self):
        for unauthorized_retry in (False, True):
            with self.subTest(unauthorized_retry=unauthorized_retry):
                captured = {}

                def finish_qa(context):
                    result_id = context['history'][-1]['result_id']
                    captured['qa_id'] = result_id
                    return {'action': 'finish', 'text': 'QA test completed.', 'evidence_ids': [result_id]}

                def delegate_release(context):
                    captured['parent_ids'] = list(context['available_evidence_ids'])
                    self.assertIn(captured['qa_id'], captured['parent_ids'])
                    return {'action': 'delegate', 'to': 'release',
                            'goal': 'Write release notes using reported tests: '
                                    + ', '.join(captured['parent_ids'])}

                class ReleaseClient(ScriptedClient):
                    def complete_structured(inner, messages, schema=None):
                        action = next(inner.actions)
                        inner.requests.append(messages)
                        context = json.loads(messages[1]['content'])
                        value = action(context, messages, schema) if callable(action) else action
                        return value if isinstance(value, str) else json.dumps(value)

                def malformed_release(context, messages, schema):
                    self.assertEqual(context['available_evidence_ids'], [])
                    self.assertIn('由已持有开发与 QA 真实证据的委派者', messages[0]['content'])
                    raw = json.dumps({'action': 'finish', 'text': 'Reported tests.\nUI not verified.',
                                      'evidence_ids': captured['parent_ids']}).replace('\\n', '\n', 1)
                    captured['malformed'] = raw
                    execution = runner.execution
                    assert isinstance(execution, FakeExecution)
                    captured['calls_before_retry'] = len(execution.calls)
                    return raw

                def corrected_release(context, messages, schema):
                    self.assertEqual(context['available_evidence_ids'], [])
                    self.assertEqual(schema['properties']['evidence_ids']['maxItems'], 0)
                    self.assertEqual(schema['properties']['action']['enum'], ['finish'])
                    self.assertNotIn('lines', schema['properties'])
                    self.assertNotIn(captured['malformed'],
                                     [m['content'] for m in messages if m['role'] == 'assistant'])
                    execution = runner.execution
                    assert isinstance(execution, FakeExecution)
                    self.assertEqual(len(execution.calls), captured['calls_before_retry'])
                    return {'action': 'finish', 'text': 'Per developer and QA reports: tests passed.\n'
                            'I did not run them; browser rendering remains unverified.',
                            'evidence_ids': captured['parent_ids'] if unauthorized_retry else []}

                def final_delivery(context, messages, schema):
                    self.assertEqual(context['history'][-1]['sender'], 'release')
                    self.assertEqual(context['history'][-1]['evidence'], {})
                    self.assertEqual(context['available_evidence_ids'], captured['parent_ids'])
                    return {'action': 'finish', 'text': 'Delivered with release notes and test evidence.',
                            'evidence_ids': captured['parent_ids']}

                actions = (
                    [{'lead': 'dev', 'plan': 'Implement, test, then document.'}] * 4
                    + [{'lead': 'dev', 'reason': 'Implementation owner.'}] * 4 + [
                        ACCEPT, {'action': 'tool', 'operation': 'test', 'path': 'dev_test.py', 'content': None},
                        {'action': 'delegate', 'to': 'qa', 'goal': 'Perform independent checks.'},
                        ACCEPT, {'action': 'tool', 'operation': 'test', 'path': 'qa_test.py', 'content': None},
                        lambda c, m, s: finish_qa(c),
                        lambda c, m, s: delegate_release(c), ACCEPT,
                        malformed_release, corrected_release, final_delivery])
                client = ReleaseClient(actions)
                runner = Orchestrator(client, self.log, FakeExecution, roles=TEAM)
                turn = runner.run('Deliver tested software and release notes.')
                self.assertEqual(turn.status, 'failed' if unauthorized_retry else 'succeeded')
                execution = runner.execution
                assert isinstance(execution, FakeExecution)
                self.assertEqual(len(execution.calls), 2)
                self.assertEqual(sum(e['kind'] == 'invalid_response' for e in runner.events),
                                 2 if unauthorized_retry else 1)
                release_deliveries = [e for e in runner.events
                                      if e['kind'] == 'finished' and e['role'] == 'release']
                if unauthorized_retry:
                    self.assertEqual(release_deliveries, [])
                    self.assertIn('模型2次', turn.results[0].content)
                else:
                    self.assertEqual(release_deliveries[0]['evidence'], {})
                    published, = [e for e in runner.events if e['kind'] == 'finished'
                                  and e.get('recipient') == 'human']
                    self.assertEqual(set(published['evidence']), set(captured['parent_ids']))

    def test_four_roles_negotiate_delegate_and_receive_prior_team_context(self):
        proposals = [{'lead': 'lead', 'plan': 'Coordinate the team.'}] * 4
        votes = [{'lead': 'lead', 'reason': 'Best fit.'}] * 4
        delegated_goal = 'Implement the booking workflow.'
        actions = proposals + votes + [
            ACCEPT,
            {'action': 'delegate', 'to': 'dev', 'goal': delegated_goal},
            ACCEPT,
            FINISH,
            FINISH,
        ]
        client = ScriptedClient(actions)
        runner = Orchestrator(client, self.log, FakeExecution, roles=TEAM)
        turn = runner.run('Build a booking system.', team_context='Prior task: approved requirements.')
        self.assertEqual(turn.status, 'succeeded', turn.results[0].content)
        child_context = json.loads(client.requests[10][1]['content'])
        self.assertIn('Prior task: approved requirements.', child_context['team_context'])
        self.assertEqual(child_context['delegation_targets'], ['qa', 'release'])
        first_context = json.loads(client.requests[0][1]['content'])
        self.assertEqual(first_context['execution_budget']['task_steps_remaining'], 32)
        self.assertEqual(first_context['goal'], 'Build a booking system.')
        self.assertEqual(first_context['team_context'], 'Prior task: approved requirements.')
        self.assertEqual(len(runner.roles), 4)
        self.assertEqual(FakeExecution.instances[-1].calls, [])

    def test_disagreement_requires_every_other_role_to_agree(self):
        proposals = [{'lead': 'lead', 'plan': 'Proposed.'}] * 4
        votes = [
            {'lead': 'lead', 'reason': 'Agree.'},
            {'lead': 'dev', 'reason': 'Different view.'},
            {'lead': 'qa', 'reason': 'Different view.'},
            {'lead': 'release', 'reason': 'Different view.'},
        ]
        actions = proposals + votes + [
            {'lead': 'lead', 'plan': 'Reconciled plan.'},
            {'accept': True, 'reason': 'Accepted.'},
            {'accept': True, 'reason': 'Accepted.'},
            {'accept': False, 'reason': 'Not feasible.'},
        ]
        client = ScriptedClient(actions)
        runner = Orchestrator(client, self.log, FakeExecution, roles=TEAM)
        turn = runner.run('Ship the feature.')
        self.assertEqual(turn.status, 'failed')
        self.assertIn('未就负责人达成一致', turn.results[0].content)
        self.assertEqual(FakeExecution.instances, [])

    def test_role_validation_rejects_duplicate_ids(self):
        with self.assertRaisesRegex(ValueError, 'unique'):
            Orchestrator(ScriptedClient([]), self.log, FakeExecution,
                         roles=(TEAM[0], TEAM[0]))

    def test_team_workspace_factory_reuses_isolated_execution_until_closed(self):
        class FakeSession:
            def __init__(self, **kwargs):
                self.root_task_id = kwargs['root_task_id']
                self.closed = False
                self.close_count = 0

            def __enter__(self):
                return self

            def close(self):
                self.close_count += 1
                self.closed = True

        with patch('multiagent.team.ExecutionSession', FakeSession):
            factory = TeamWorkspaceFactory(TEAM)
            with factory(self.log, 'root-1') as first:
                pass
            with factory(self.log, 'root-2') as second:
                pass
            self.assertIs(first, second)
            self.assertEqual(second.root_task_id, 'root-2')
            self.assertFalse(second.closed)
            factory.close()
            self.assertEqual(second.close_count, 1)

    def test_execution_checkpoint_restores_configured_role_ids(self):
        from multiagent.sandbox import ExecutionSession
        session = ExecutionSession(run_log=self.log, root_task_id='root', roles=TEAM)
        session.volumes = {role.id: session.prefix + '-' + role.id for role in TEAM}
        snapshot = session.checkpoint()
        restored = ExecutionSession._from_checkpoint(snapshot, self.log, 'root')
        self.assertEqual(restored.roles, ('lead', 'dev', 'qa', 'release'))
        self.assertEqual(restored.volumes, session.volumes)


if __name__ == '__main__':
    unittest.main()
