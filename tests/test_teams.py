import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from multiagent.chat import Role, ChatSession, validate_roles, load_roles, role_snapshot, TaskResult, Turn
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
from multiagent.team import Team
from multiagent.filetools import tool_source
from multiagent.evaluation import EvaluationBatch
from test_orchestrator import ScriptedClient, FakeExecution, ACCEPT, FINISH
from test_human import DurableExecution

ROLES = tuple(Role(r, r, 'Responsibility ' + r) for r in ('lead', 'dev', 'qa', 'release'))

def negotiation(lead='lead'):
    return [dict(lead=lead, plan='Use all roles appropriately')] * 4 + [dict(lead=lead, reason='agreed')] * 4

def tool(op, path, content=None):
    return dict(action='tool', operation=op, path=path, content=content)

def finish(context):
    return dict(action='finish', text='Delivered', evidence_ids=context['available_evidence_ids'])


class MemoryWorkspace(ExecutionSession):
    files = {}

    def __enter__(self):
        for r in self.roles:
            self.volumes[r] = self.prefix + '-' + r
            self.files[self.volumes[r]] = {}
        return self

    @classmethod
    def restore(cls, snapshot, run_log, root_task_id):
        session = cls._from_checkpoint(snapshot, run_log, root_task_id)
        if any(v not in cls.files for v in session.volumes.values()):
            raise RuntimeError('Saved workspace is missing')
        return session

    @classmethod
    def discard(cls, snapshot, run_log, root_task_id):
        obj = cls._from_checkpoint(snapshot, run_log, root_task_id)
        for v in obj.volumes.values():
            cls.files.pop(v, None)

    def call_tool(self, role, operation, path, content=None):
        tool_source(operation, path, content)
        files = self.files[self.volumes[role]]
        task = str(uuid4())
        self.run_log.start(task, self.root_task_id, role, kind='tool')
        status, output = 'succeeded', ''
        if operation == 'create' and path not in files or operation == 'update' and path in files:
            files[path] = content
        elif operation == 'read' and path in files:
            output = files[path]
        else:
            status, output = 'failed', 'FileNotFoundError or FileExistsError'
        self.run_log.finish(task, status)
        result = TaskResult(task, self.root_task_id, role, (role,), 'task', status, output, output)
        return Turn(self.root_task_id, (role,), 'task', status, (result,))


class TeamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.patch = patch('multiagent.team.ExecutionSession', MemoryWorkspace)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        MemoryWorkspace.files = {}
        self.team = Team.create(self.directory / 'one', ROLES)

    def execute(self, actions, team=None, goal='Build an artifact'):
        client = ScriptedClient(negotiation() + [ACCEPT] + actions)
        turn, runner = (team or self.team).execute(client, goal=goal)
        self.assertEqual(turn.status, 'succeeded', turn.results)
        return turn, runner, client

    def test_identity_validation_and_original_role_material(self):
        for bad in ('../x', 'A', '', 'human', 'orchestrator', 'a-b'):
            with self.assertRaises(ValueError):
                validate_roles([Role(bad, 'name', 'instructions')])
        with self.assertRaises(ValueError):
            validate_roles([ROLES[0], ROLES[0]])
        document = self.directory / 'roles.md'
        document.write_text('\n'.join('## %s (%s)\n\n```text\n%s\n```' % (r.name, r.id, r.instructions) for r in ROLES), encoding='utf-8')
        actual = load_roles(document)
        self.assertEqual([r.id for r in actual], [r.id for r in ROLES])
        self.assertEqual(actual, ROLES)

    def test_restart_continuity_export_and_undelivered_private_files(self):
        self.execute([tool('create', 'app.html', '<h1>v1</h1>'),
                      tool('create', 'private.txt', 'SECRET'), tool('publish', 'app.html'), finish])
        first = next(iter(self.team.artifacts().values()))
        restarted = Team(self.team.directory)
        _, runner, client = self.execute([tool('read', 'app.html'),
            tool('update', 'app.html', '<h1>v2</h1>'), tool('publish', 'app.html'), finish], team=restarted)
        self.assertEqual(runner.events[[e['kind'] for e in runner.events].index('tool')]['stdout'], '<h1>v1</h1>')
        self.assertNotIn('SECRET', json.dumps(client.requests))
        versions = list(restarted.artifacts().values())
        self.assertEqual([a['content'] for a in versions], ['<h1>v1</h1>', '<h1>v2</h1>'])
        out = restarted.export([versions[-1]['id']], self.directory / 'export')
        self.assertEqual((out / 'app.html').read_text(), '<h1>v2</h1>')
        self.assertFalse((out / 'private.txt').exists())
        self.assertEqual(first['content'], '<h1>v1</h1>')
        with self.assertRaises(ValueError):
            restarted.export(['private.txt'], self.directory / 'bad')

    def test_result_package_rolls_back_when_snapshot_hash_is_invalid(self):
        turn, _, _ = self.execute([tool('create', 'answer.md', 'selected'), tool('publish', 'answer.md'), finish])
        delivery = self.team.root_delivery(turn.task_id)
        snapshot, = (e['artifact'] for e in delivery['evidence'].values() if 'artifact' in e)
        snapshot['content'] = 'damaged'
        out = self.directory / 'results' / 'Task 1'
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.team.export_result(turn.task_id, out)
        self.assertEqual(list(out.parent.iterdir()), [])
        self.assertEqual(self.team.log.get(turn.task_id).status, 'succeeded')
        with self.assertRaisesRegex(ValueError, 'No successful public delivery'):
            self.team.export_result(delivery['task_id'], out)

    def test_four_role_delegation_and_explicit_artifact_capabilities(self):
        def delegate(context):
            artifact = next(e['artifact'] for e in context['history'] if 'artifact' in e)
            return dict(action='delegate', to='dev', goal='Review delivered file', artifact_ids=[artifact['id']])
        def import_file(context):
            key = next(iter(context['received_artifacts']))
            return tool('import_artifact', key, 'received.html')
        actions = [tool('create', 'app.html', '<h1>real</h1>'), tool('publish', 'app.html'), delegate, ACCEPT,
            import_file, tool('read', 'received.html'),
            dict(action='delegate', to='qa', goal='Review scope'), ACCEPT, FINISH,
            dict(action='delegate', to='release', goal='Review delivery'), ACCEPT, FINISH, finish, finish]
        _, runner, _ = self.execute(actions)
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'delegated']), 3)
        self.assertTrue(any(e.get('stdout') == '<h1>real</h1>' for e in runner.events if e['kind'] == 'tool'))
        with self.assertRaises(ValueError):
            self.team.validate_artifact_action(tool('import_artifact', 'not-delivered', 'x.html'), {})

    def test_separate_team_same_role_and_close_only_owned_resources(self):
        self.execute([tool('create', 'app.html', 'one'), tool('publish', 'app.html'), finish])
        other = Team.create(self.directory / 'two', ROLES)
        self.execute([tool('create', 'app.html', 'two'), tool('publish', 'app.html'), finish], team=other)
        self.assertNotEqual(self.team.id, other.id)
        with self.assertRaises(ValueError):
            other.validate_artifact_action(tool('import_artifact', next(iter(self.team.artifacts())), 'x.html'), {})
        volumes = list(other.data['workspace']['volumes'].values())
        self.team.close()
        self.assertTrue(all(v in MemoryWorkspace.files for v in volumes))
        self.assertTrue(all(v not in MemoryWorkspace.files for v in self.team.data['workspace']['volumes'].values()))

    def test_private_chat_does_not_enter_task_or_other_team(self):
        client = ScriptedClient([dict(reply='PRIVATE_REPLY')])
        self.team.chat(client, 'PRIVATE_DM', 'dev')
        _, _, client = self.execute([FINISH])
        self.assertNotIn('PRIVATE_DM', str(client.requests))
        self.assertNotIn('PRIVATE_REPLY', str(client.requests))
        restored = Team(self.team.directory)
        c = ScriptedClient([dict(reply='ok')])
        restored.chat(c, 'again', 'dev')
        self.assertIn('PRIVATE_DM', str(c.requests))
        group = ScriptedClient([dict(reply='ok')] * 4)
        restored.chat(group, 'GROUP', None)
        self.assertNotIn('PRIVATE_DM', str(group.requests))

    def test_wait_restore_preserves_files_budget_identity_and_no_replay(self):
        client = ScriptedClient(negotiation() + [ACCEPT, tool('create', 'kept.txt', 'preserved'),
            dict(action='clarify', question='Actual requirement?')])
        turn, runner = self.team.execute(client, goal='Continue')
        self.assertEqual(turn.status, 'waiting')
        request = runner.store.pending()[0]['request_id']
        restarted = Team(self.team.directory)
        turn2, runner2 = restarted.execute(ScriptedClient([tool('read', 'kept.txt'), finish]),
            request=request, decision='answer', answer='Confirmed requirement')
        self.assertEqual(turn2.task_id, turn.task_id)
        self.assertEqual(turn2.status, 'succeeded', turn2.results)
        self.assertEqual(runner2.steps, runner.steps + 2)
        with self.assertRaises(ValueError):
            restarted.execute(None, request=request, decision='answer', answer='again')
        self.assertTrue(restarted.data['workspace'])
        self.assertIn('Confirmed requirement', str(restarted.public()))

    def test_restore_role_change_is_rejected_before_claim(self):
        log = SQLiteRunLog(self.directory / 'custom.sqlite3')
        runner = HumanOrchestrator(ScriptedClient(negotiation() + [ACCEPT, dict(action='clarify', question='q')]),
            log, DurableExecution, roles=ROLES)
        self.assertEqual(runner.run('goal').status, 'waiting')
        request = runner.store.pending()[0]['request_id']
        changed = list(ROLES)
        changed[0] = Role('lead', 'Changed', 'Changed instructions')
        with self.assertRaisesRegex(ValueError, 'identity changed'):
            HumanOrchestrator(None, log, DurableExecution, roles=changed).resume(request, 'answer', 'yes')
        self.assertEqual(runner.store.get(request)['status'], 'waiting')

    def test_all_peers_must_agree_on_reconciliation(self):
        log = SQLiteRunLog(self.directory / 'votes.sqlite3')
        actions = negotiation()
        actions[5] = dict(lead='dev', reason='different')
        actions += [dict(lead='lead', plan='resolution'), ACCEPT, ACCEPT, dict(accept=False, reason='reject')]
        runner = HumanOrchestrator(ScriptedClient(actions), log, FakeExecution, roles=ROLES)
        self.assertEqual(runner.run('goal').status, 'failed')
        self.assertEqual(runner.steps, 12)

    def test_published_negotiation_is_available_to_next_task(self):
        self.execute([FINISH])
        _, _, client = self.execute([FINISH], team=Team(self.team.directory))
        context = json.loads(client.requests[0][1]['content'])
        self.assertTrue(any('negotiation' in e for e in context['team_public']))
        self.assertNotIn('private_experiences', str(context['team_public']))

    def test_missing_team_volume_does_not_recreate_or_destroy_survivors(self):
        turn, runner = self.team.execute(ScriptedClient(negotiation() + [ACCEPT,
            tool('create', 'kept.txt', 'value'), dict(action='clarify', question='q')]), goal='goal')
        request = runner.store.pending()[0]['request_id']
        snapshot = self.team.data['workspace']
        missing = snapshot['volumes']['lead']
        del MemoryWorkspace.files[missing]
        restored = Team(self.team.directory)
        turn, _ = restored.execute(ScriptedClient([]), request=request, decision='answer', answer='yes')
        self.assertEqual(turn.status, 'failed')
        self.assertNotIn(missing, MemoryWorkspace.files)
        self.assertIn(snapshot['volumes']['dev'], MemoryWorkspace.files)
        restored.close()
        self.assertFalse(any(v in MemoryWorkspace.files for v in snapshot['volumes'].values()))

    def test_memory_is_scoped_by_team_database_even_for_identical_role(self):
        client = ScriptedClient(negotiation() + [ACCEPT, dict(action='fail', reason='missing input')])
        turn, runner = self.team.execute(client, goal='same example goal')
        self.assertEqual(turn.status, 'failed')
        self.assertTrue(runner.memory.retrieve('lead', 'same example goal'))
        other = Team.create(self.directory / 'other', ROLES)
        self.assertEqual(other.runner(None).memory.retrieve('lead', 'same example goal'), ())
        self.assertEqual(runner.memory.retrieve('dev', 'same example goal'), ())

    def test_time_budget_refuses_model_call(self):
        runner = self.team.runner(ScriptedClient([]))
        runner.state = {}
        runner._active_started = 1
        runner._prior_elapsed = 0
        with patch('multiagent.graph_runtime.time.monotonic', return_value=99999):
            with self.assertRaisesRegex(ValueError, 'time budget'):
                runner.ask('lead', 'task', 'instruction', {})
        self.assertEqual(runner.steps, 0)

    def test_extensions_paths_and_evaluation_roles(self):
        for suffix in ('.html', '.css', '.js', '.json', '.csv'):
            tool_source('create', 'app' + suffix, 'text')
            with self.assertRaises(ValueError):
                tool_source('run', 'app' + suffix)
        for path in ('../x.html', '/x.html', 'x/../a.js', 'x\\a.js'):
            with self.assertRaises(ValueError):
                tool_source('read', path)
        batch = EvaluationBatch.model_validate(dict(roles=role_snapshot(ROLES), cases=[dict(id='a', goal='g',
            expected_answer_contains=['done'], role_expectations={'qa': dict(expected_answer_contains=['review'])})]))
        self.assertEqual(batch.roles[2].id, 'qa')
        with self.assertRaises(ValueError):
            EvaluationBatch.model_validate(dict(cases=[dict(id='a', goal='g', expected_answer_contains=['done'],
                role_expectations={'qa': dict(expected_answer_contains=['review'])})]))

if __name__ == '__main__':
    unittest.main()
