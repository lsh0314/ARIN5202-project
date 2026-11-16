import json
import io
import copy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from typing import Optional
from uuid import uuid4

from multiagent.chat import TaskResult, Turn
from multiagent.__main__ import main, run_task
from multiagent.filetools import tool_source
from multiagent.memory import SQLiteRoleMemory, _terms
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from scripts.verify_memory import GOAL, SIMILAR_GOAL, run_stage
from scripts.verify_phase2 import (
    DATA_GOAL, JointClient, check_live_numbers, check_memory_reference,
    run_data_acceptance, verify_joint, validate_joint,
    run_live_stage,
)
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient, negotiation


class LocalExecution:
    """Runs only these trusted fixtures locally; not a production sandbox."""
    root_task_id: Optional[str]

    def __init__(self, run_log: SQLiteRunLog, root_task_id: Optional[str]):
        self.log, self.root_task_id = run_log, root_task_id
        self.temp = tempfile.TemporaryDirectory()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.temp.cleanup()

    def call_tool(self, role, operation, path, content):
        root = self.root_task_id
        if root is None:
            raise ValueError('Fixture tools require a parent task')
        workspace = Path(self.temp.name) / role
        workspace.mkdir(exist_ok=True)
        source = tool_source(operation, path, content).replace(
            "root = Path('/workspace')", 'root = Path(%r)' % str(workspace))
        # Windows execv does not propagate the child's exit code like Linux.
        source = source.replace(
            "os.execv(sys.executable, [sys.executable, '-B', str(path)])",
            "import subprocess\n    sys.exit(subprocess.run("
            "[sys.executable, '-B', str(path)]).returncode)")
        task = str(uuid4())
        self.log.start(task, root, role)
        result = subprocess.run([sys.executable, '-B', '-c', source],
                                cwd=workspace, capture_output=True, text=True, timeout=10)
        status = 'succeeded' if result.returncode == 0 else 'failed'
        output = 'exit_code=%s\nstdout:\n%s\nstderr:\n%s' % (
            result.returncode, result.stdout, result.stderr)
        self.log.finish(task, status, result.stderr if result.returncode else None)
        response = TaskResult(task, root, role, (role,), 'task',
                              status, output, stdout=result.stdout)
        return Turn(root, (role,), 'task', status, (response,))


class MemoryTests(unittest.TestCase):
    def seed_tested_goals(self, goals):
        now = self.log._now()
        with self.log._transaction() as connection:
            connection.executemany(
                'INSERT INTO task_runs(task_id,parent_task_id,owner,started_at,ended_at,status,kind) '
                'VALUES(?,?,?,?,?,?,?)',
                [('seed-tool-%s' % index, 'role-task', 'analyst', now, now,
                  'succeeded', 'tool') for index in range(len(goals))])
            connection.executemany(
                'INSERT INTO role_experiences(owner,source_task_id,goal,kind,lesson) '
                'VALUES(?,?,?,?,?)',
                [('analyst', 'seed-tool-%s' % index, goal, 'tested',
                  'Reuse the verified test procedure.') for index, goal in enumerate(goals)])

    def test_repeated_goal_scoring_is_reused_but_retrieval_remains_fresh_and_private(self):
        goal = 'check booking conflicts and cancellation input'
        self.seed_tested_goals([goal] * 64)
        with patch('multiagent.memory._terms', wraps=_terms) as terms:
            selected = self.memory.retrieve('analyst', goal)
        self.assertEqual(terms.call_count, 2)
        self.assertEqual([item.source_task_id for item in selected], ['seed-tool-63'])
        self.log.mark_failed('seed-tool-63', 'The previous test evidence was invalidated.')
        with patch('multiagent.memory._terms', wraps=_terms) as terms:
            refreshed = self.memory.retrieve('analyst', goal)
        self.assertEqual(terms.call_count, 2)
        self.assertEqual([item.source_task_id for item in refreshed], ['seed-tool-62'])
        self.assertEqual(self.memory.retrieve('reviewer', goal), ())

    def test_scoring_cache_does_not_limit_history_or_replace_ranking(self):
        goal = 'check booking overlap conflicts and cancellation input'
        self.seed_tested_goals([goal] + [
            'check booking unrelated note %s' % index for index in range(200)])
        selected = self.memory.retrieve('analyst', goal, limit=1)
        self.assertEqual([item.source_task_id for item in selected], ['seed-tool-0'])
        self.assertEqual(selected[0].goal, goal)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.log = SQLiteRunLog(self.directory / 'runs.sqlite3')
        self.memory = SQLiteRoleMemory(self.log)
        self.log.start('root', None, 'orchestrator')
        self.log.start('role-task', 'root', 'analyst')

    def record(self, task='tool', owner='analyst', status='failed'):
        self.log.start(task, 'role-task', owner)
        self.log.finish(task, status, 'FileNotFoundError: input.txt' if status == 'failed' else None)

    def save(self, task='tool', operation='read', status='failed', goal=GOAL):
        return self.memory.remember_tool('analyst', goal, task, operation,
                                         'input.txt', status, 'FileNotFoundError: input.txt')

    def test_role_isolation_similarity_and_idempotent_storage(self):
        self.record()
        memory_id = self.save()
        self.assertEqual(memory_id, self.save())
        restarted = SQLiteRoleMemory(SQLiteRunLog(self.log.path))
        result = restarted.retrieve('analyst', SIMILAR_GOAL)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].source_task_id, 'tool')
        self.assertEqual(restarted.retrieve('reviewer', SIMILAR_GOAL), ())
        self.assertEqual(restarted.retrieve('analyst', '比较两段文字的观点'), ())
        with self.assertRaises(ValueError):
            restarted.retrieve('other-role', SIMILAR_GOAL)

    def test_foreign_running_and_forged_sources_rejected(self):
        self.record(owner='reviewer')
        with self.assertRaises(ValueError):
            self.save()
        self.log.start('running', 'role-task', 'analyst')
        for task in ('running', 'unknown', 'root'):
            with self.subTest(task=task), self.assertRaises(ValueError):
                self.save(task)
        self.record('success', status='succeeded')
        with self.assertRaises(ValueError):
            self.save('success')

    def test_process_success_is_not_answer_validation(self):
        self.record(status='succeeded')
        for operation in ('create', 'read', 'update', 'delete', 'run'):
            self.assertIsNone(self.save(operation=operation, status='succeeded'))
        self.assertEqual(self.memory.retrieve('analyst', GOAL), ())
        self.assertIsNotNone(self.save(operation='test', status='succeeded'))
        self.assertEqual(self.memory.retrieve('analyst', GOAL)[0].kind, 'tested')

    def test_tool_source_checks_share_one_connection_without_skipping_parent_validation(self):
        self.record(status='succeeded')
        with patch.object(self.log, '_connect', wraps=self.log._connect) as connect:
            self.assertIsNone(self.save(operation='create', status='succeeded'))
        self.assertEqual(connect.call_count, 1)

        self.log.start('foreign-parent', 'root', 'reviewer')
        self.log.start('foreign-child', 'foreign-parent', 'analyst')
        self.log.finish('foreign-child', 'succeeded')
        self.log.start('root-child', 'root', 'analyst')
        self.log.finish('root-child', 'succeeded')
        for source in ('foreign-child', 'root-child'):
            with self.subTest(source=source), self.assertRaisesRegex(
                    ValueError, 'must belong to this role execution task'):
                self.save(source, operation='create', status='succeeded')
        self.assertEqual(self.memory.retrieve('analyst', GOAL), ())

    def test_source_validation_remains_active_for_nonlearning_successful_operations(self):
        self.record('foreign', owner='reviewer', status='succeeded')
        self.record('failed', status='failed')
        self.log.start('running', 'role-task', 'analyst')
        for source in ('foreign', 'failed', 'running', 'unknown'):
            with self.subTest(source=source), self.assertRaisesRegex(
                    ValueError, 'completed tool task owned by this role'):
                self.save(source, operation='create', status='succeeded')
        self.assertEqual(self.memory.retrieve('analyst', GOAL), ())

    def test_new_tasks_only_inject_their_own_memories_not_negotiation(self):
        self.record()
        self.save()
        client = ScriptedClient(negotiation('reviewer') + [ACCEPT, FINISH])
        runner = Orchestrator(client, self.log, FakeExecution)
        turn = runner.run(GOAL)
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(json.loads(client.requests[4][1]['content'])['private_experiences'], [])
        self.assertNotIn('FileNotFoundError', str(client.requests))

    def test_delegation_does_not_inject_parent_memory(self):
        self.record()
        self.save()
        client = ScriptedClient(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal=GOAL), ACCEPT, FINISH, FINISH])
        runner = Orchestrator(client, self.log, FakeExecution)
        self.assertEqual(runner.run(GOAL).status, 'succeeded')
        parent = json.loads(client.requests[4][1]['content'])
        child = json.loads(client.requests[6][1]['content'])
        self.assertTrue(parent['private_experiences'])
        self.assertEqual(child['private_experiences'], [])
        self.assertNotIn('FileNotFoundError', str(child))

    def test_bounded_ranked_english_and_chinese_retrieval(self):
        for i in range(6):
            task = 'tool-%s' % i
            self.record(task)
            self.save(task, goal='check missing input data file %s' % i)
        result = self.memory.retrieve('analyst', 'check new input data file')
        self.assertEqual(len(result), 3)
        self.assertEqual([m.source_task_id for m in result], ['tool-5', 'tool-4', 'tool-3'])
        for limit in (0, 11):
            with self.assertRaises(ValueError):
                self.memory.retrieve('analyst', GOAL, limit)

    def test_memory_write_failure_is_explicit_and_task_fails(self):
        actions = negotiation() + [ACCEPT,
            dict(action='tool', operation='test', path='test.py', content=None), FINISH]
        runner = Orchestrator(ScriptedClient(actions), self.log, FakeExecution)
        with patch.object(runner.memory, 'remember_tool', side_effect=OSError('disk full')):
            turn = runner.run(GOAL)
        self.assertEqual(turn.status, 'failed')
        self.assertIn('disk full', turn.results[0].content)
        self.assertTrue(any(e['kind'] == 'memory_error' for e in runner.events))
        self.assertEqual(self.log.children(turn.task_id)[0].status, 'failed')

    def test_input_rejection_is_remembered_without_any_tool_execution(self):
        runner = Orchestrator(ScriptedClient(negotiation() + [
            {'accept': False, 'reason': '缺少输入数据，请提供三个班的人数。'}
        ]), self.log, FakeExecution)
        turn = runner.run(GOAL)
        self.assertEqual(turn.status, 'failed')
        memories = self.memory.retrieve('analyst', SIMILAR_GOAL)
        self.assertEqual(len(memories), 1)
        source = self.log.get(memories[0].source_task_id)
        assert source is not None
        self.assertEqual(source.parent_task_id, turn.task_id)
        self.assertIn('缺少输入数据', memories[0].lesson)
        self.assertEqual(self.memory.retrieve('reviewer', SIMILAR_GOAL), ())

    def test_long_failure_preserves_exception_tail_and_bounds_context(self):
        self.record()
        self.memory.remember_tool('analyst', GOAL, 'tool', 'test', 'test.py', 'failed',
                                  'traceback\n' * 1000 + 'FileNotFoundError: input.txt')
        lesson = self.memory.retrieve('analyst', GOAL)[0].lesson
        self.assertTrue(lesson.endswith('FileNotFoundError: input.txt'))
        self.assertLess(len(lesson), 2000)

    def test_tool_experience_is_durable_before_next_model_request(self):
        def next_action(_context):
            restarted = SQLiteRoleMemory(SQLiteRunLog(self.log.path))
            self.assertEqual(len(restarted.retrieve('analyst', GOAL)), 1)
            return FINISH
        client = ScriptedClient(negotiation() + [ACCEPT,
            dict(action='tool', operation='test', path='test.py', content=None),
            next_action])
        turn = Orchestrator(client, self.log, FakeExecution).run(GOAL)
        self.assertEqual(turn.status, 'succeeded', turn.results[0].content)

    def test_repeated_failures_do_not_displace_distinct_tested_lesson(self):
        self.record('tested', status='succeeded')
        self.save('tested', operation='test', status='succeeded')
        for index in range(5):
            task = 'failure-%s' % index
            self.record(task)
            self.save(task)
        result = self.memory.retrieve('analyst', GOAL)
        self.assertEqual({item.kind for item in result}, {'failure', 'tested'})
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].source_task_id, 'failure-4')

    def test_exact_single_term_goal_can_retrieve_its_experience(self):
        self.record()
        self.save(goal='summarize')
        self.assertEqual(len(self.memory.retrieve('analyst', 'summarize')), 1)
        self.assertEqual(self.memory.retrieve('analyst', 'summarize unrelated text'), ())

    def test_invalid_acceptance_boolean_is_not_saved_as_rejection(self):
        for accept in ('false', 0, None):
            with self.subTest(accept=accept):
                runner = Orchestrator(ScriptedClient(negotiation() + [
                    {'accept': accept, 'reason': 'invalid response'}
                ]), self.log, FakeExecution)
                self.assertEqual(runner.run(GOAL).status, 'failed')
                self.assertEqual(self.memory.retrieve('analyst', GOAL), ())

    def test_role_task_cannot_be_claimed_as_a_tool_experience(self):
        self.log.finish('role-task', 'succeeded')
        with self.assertRaises(ValueError):
            self.save('role-task', operation='test', status='succeeded')

    def test_reusing_source_with_different_experience_is_rejected(self):
        self.record()
        self.save()
        with self.assertRaises(ValueError):
            self.save(goal='unrelated task')

    def test_cli_storage_errors_are_reported_and_interaction_continues(self):
        for failure in (sqlite3.OperationalError('database is locked'),
                        PermissionError('database directory is not writable')):
            with self.subTest(failure=failure):
                out, err = io.StringIO(), io.StringIO()
                with patch('multiagent.__main__.SQLiteRunLog', side_effect=failure), \
                     patch('multiagent.__main__.HKGAIClient'), \
                     patch('multiagent.__main__.load_env'), \
                     patch('builtins.input', side_effect=['/task 目标', '/help', '/quit']), \
                     redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(run_task(object(), GOAL), 1)
                    self.assertEqual(main([]), 0)
                self.assertIn(str(failure), err.getvalue())
                self.assertIn('存储', err.getvalue())
                self.assertEqual(out.getvalue().count('命令：'), 2)

    def test_cli_handles_memory_initialization_and_root_start_failure(self):
        for phase in ('initialize', 'start'):
            with self.subTest(phase=phase), redirect_stderr(io.StringIO()) as err:
                with patch('multiagent.__main__.SQLiteRunLog', return_value=self.log), \
                     patch('multiagent.__main__.Orchestrator') as factory:
                    failure = sqlite3.OperationalError('memory unavailable')
                    if phase == 'initialize':
                        factory.side_effect = failure
                    else:
                        factory.return_value.events = []
                        factory.return_value.run.side_effect = failure
                    self.assertEqual(run_task(object(), GOAL), 1)
                self.assertIn('memory unavailable', err.getvalue())

    def test_restart_acceptance_uses_new_inputs_and_new_output(self):
        run_stage(1, self.log, LocalExecution)
        run_stage(2, self.log, LocalExecution)
        runner, _ = run_stage(3, self.log, LocalExecution)
        finished = next(e for e in runner.events if e['kind'] == 'finished')
        self.assertEqual([e['stdout'] for e in finished['evidence'].values()], ['6\n'])

    def test_optimized_python_cannot_bypass_acceptance_checks(self):
        run_stage(1, self.log, LocalExecution)
        code = '''
import sys
from dataclasses import replace
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / 'tests'))
from test_memory import LocalExecution
from scripts.verify_memory import run_stage
from multiagent.runlog import SQLiteRunLog
class WrongOutputExecution(LocalExecution):
    def call_tool(self, role, operation, path, content):
        turn = super().call_tool(role, operation, path, content)
        if operation == 'test':
            result, = turn.results
            turn = replace(turn, results=(replace(result, stdout='wrong output\\n'),))
        return turn
run_stage(2, SQLiteRunLog(sys.argv[1]), WrongOutputExecution)
'''
        result = subprocess.run([sys.executable, '-O', '-B', '-c', code, str(self.log.path)],
                                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('stage=2 status=succeeded', result.stdout)

    def test_joint_crud_delegation_summary_memory_and_source_isolation(self):
        runner = verify_joint(self.log, LocalExecution)
        events = runner.events
        delegated = next(e for e in events if e['kind'] == 'delegated')
        self.assertEqual(delegated['recipient'], 'reviewer')
        child = self.log.get(delegated['child_task_id'])
        assert child is not None
        self.assertEqual(child.parent_task_id, delegated['task_id'])
        final = next(e for e in events if e['kind'] == 'finished' and e['recipient'] == 'human')
        self.assertEqual([e['stdout'] for e in final['evidence'].values()],
                         ['total = 45\naverage = 15.0\n'])
        self.assertEqual({m.kind for m in self.memory.retrieve('reviewer', delegated['goal'])},
                         {'failure', 'tested'})

    def test_joint_rejects_missing_denial_forged_delivery_and_missing_memory(self):
        runner = verify_joint(self.log, LocalExecution)
        for defect in ('denial', 'delivery', 'memory', 'final'):
            with self.subTest(defect=defect):
                events = copy.deepcopy(runner.events)
                if defect == 'denial':
                    events = [e for e in events if not (
                        e['kind'] == 'tool' and e['role'] == 'analyst' and
                        e['operation'] == 'read' and e['path'] == 'calc.py')]
                elif defect == 'delivery':
                    delivery = next(e for e in events if e['kind'] == 'delivered')
                    next(iter(delivery['evidence'].values()))['stdout'] = 'total = 99'
                elif defect == 'memory':
                    events = [e for e in events if e['kind'] != 'memory_saved']
                else:
                    final = next(e for e in events if e['kind'] == 'finished' and
                                 e['recipient'] == 'human')
                    final['evidence'] = {}
                with self.assertRaises(AssertionError):
                    validate_joint(events, self.log)

    def test_live_numbers_reject_old_results_missing_and_contradictory_labels(self):
        check_live_numbers('total = 6\naverage = 2.0\n', 6, 2)
        for output in ('total = 45\naverage = 15\n', 'total = 6\n',
                       'total = 6\naverage = 2\ntotal = 45\n',
                       'total = 60\naverage = 20\n'):
            with self.subTest(output=output), self.assertRaises(AssertionError):
                check_live_numbers(output, 6, 2)

    def test_delegation_validation_cannot_be_disabled_in_optimized_mode(self):
        code = (
            'import sys; from scripts.verify_delegation import validate; '
            'validate([], [])'
        )
        result = subprocess.run([sys.executable, '-O', '-B', '-c', code],
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Missing role proposals', result.stderr)

    def test_memory_reference_cannot_be_confused_with_current_input_numbers(self):
        memories = [{'memory_id': 1}, {'memory_id': 2}]
        check_memory_reference('引用经验 memory_id=1,2，先检查当前输入', memories)
        for reason in ('输入1、2、3人，先检查输入', 'memory_id=12',
                       '采用历史结果45和15', '没有引用经验'):
            with self.subTest(reason=reason), self.assertRaises(AssertionError):
                check_memory_reference(reason, memories)

    def test_joint_denial_must_belong_to_current_parent_task_and_run_log(self):
        runner = verify_joint(self.log, LocalExecution)
        for defect in ('task', 'record', 'order'):
            with self.subTest(defect=defect):
                events = copy.deepcopy(runner.events)
                denial = next(e for e in events if e['kind'] == 'tool' and
                              e['role'] == 'analyst' and e['operation'] == 'read' and
                              e['path'] == 'calc.py')
                if defect == 'task':
                    denial['task_id'] = 'another-role-task'
                elif defect == 'record':
                    denial['result_id'] = 'missing-run-record'
                else:
                    events.remove(denial)
                    events.insert(0, denial)
                with self.assertRaises(AssertionError):
                    validate_joint(events, self.log)

    def test_joint_memory_must_come_from_this_delegated_calculation(self):
        runner = verify_joint(self.log, LocalExecution)
        events = copy.deepcopy(runner.events)
        # Keep only the lead's source-read failure; unrelated role memory is insufficient.
        events = [e for e in events if not (e['kind'] == 'memory_saved' and e['role'] == 'reviewer')]
        self.assertTrue(any(e['kind'] == 'memory_saved' for e in events))
        with self.assertRaises(AssertionError):
            validate_joint(events, self.log)

    def test_joint_requires_bound_delegation_acceptance_and_delivery_order(self):
        runner = verify_joint(self.log, LocalExecution)
        for defect in ('delegation', 'lead_acceptance', 'child_acceptance', 'order'):
            with self.subTest(defect=defect):
                events = copy.deepcopy(runner.events)
                if defect == 'delegation':
                    events = [e for e in events if e['kind'] != 'delegated']
                elif defect in ('lead_acceptance', 'child_acceptance'):
                    role = 'analyst' if defect == 'lead_acceptance' else 'reviewer'
                    events = [e for e in events if not (
                        e['kind'] == 'accepted' and e['role'] == role)]
                else:
                    delivery = next(e for e in events if e['kind'] == 'delivered')
                    events.remove(delivery)
                    events.insert(0, delivery)
                with self.assertRaises(AssertionError):
                    validate_joint(events, self.log)

    def test_live_data_goal_does_not_instruct_model_to_probe_isolation(self):
        client = JointClient()
        turn, runner = run_data_acceptance(client, self.log, LocalExecution)
        self.assertEqual(turn.status, 'succeeded', turn.results[0].content)
        self.assertEqual(json.loads(client.requests[0][1]['content'])['goal'], DATA_GOAL)
        self.assertEqual(runner.events[0]['goal'], DATA_GOAL)
        source = next(e for e in runner.events if e['kind'] == 'isolation_source')
        probe = next(e for e in runner.events if e['kind'] == 'isolation_probe')
        self.assertEqual(source['status'], 'succeeded')
        self.assertEqual(probe['status'], 'failed')
        self.assertEqual(source['source_id'], probe['source_id'])
        validate_joint(runner.events, self.log)
        # Probe results never become model inputs or leak source code to the recipient.
        self.assertNotIn('isolation_source', str(client.requests))
        self.assertNotIn('isolation_probe', str(client.requests))

    def test_live_isolation_probe_requires_existing_source_not_deleted_file(self):
        class MissingSourceExecution(LocalExecution):
            def call_tool(self, role: str, operation: str, path: str,
                          content: Optional[str]) -> Turn:
                if role == 'reviewer' and operation == 'read' and path == 'calc.py':
                    count = getattr(self, 'source_reads', 0) + 1
                    self.source_reads = count
                    if count == 2:
                        (Path(self.temp.name) / role / path).unlink()
                return super().call_tool(role, operation, path, content)
        turn, runner = run_data_acceptance(JointClient(), self.log, MissingSourceExecution)
        self.assertEqual(turn.status, 'failed')
        self.assertIn('Source file no longer exists', turn.results[0].content)
        record = self.log.get(turn.task_id)
        assert record is not None
        self.assertEqual(record.status, 'failed')
        self.assertFalse(any(e['kind'] == 'isolation_probe' for e in runner.events))

    def restart_live_fixture(self):
        first, _ = run_stage(1, self.log, LocalExecution)
        second, _ = run_stage(2, self.log, LocalExecution)
        third, _ = run_stage(3, self.log, LocalExecution)
        state = {
            'owner': 'analyst',
            'failure_ids': [e['memory_id'] for e in first.events if e['kind'] == 'memory_saved'],
            'tested_ids': [e['memory_id'] for e in second.events if e['kind'] == 'memory_saved'],
        }
        (self.directory / 'live_memory_state.json').write_text(json.dumps(state), encoding='utf-8')
        events = copy.deepcopy(third.events)
        for event in events:
            if event['kind'] == 'tool' and event['operation'] == 'test':
                event['stdout'] = 'total = 6\naverage = 2\n'
            if event['kind'] == 'finished':
                for evidence in event['evidence'].values():
                    evidence['stdout'] = 'total = 6\naverage = 2\n'
        final = next(e for e in events if e['kind'] == 'finished')
        turn = Turn(third.events[0]['task_id'], (), 'task', 'succeeded', (
            TaskResult(final['task_id'], third.events[0]['task_id'], 'analyst',
                       ('human',), 'task', 'succeeded', final['text']),))
        return events, turn

    def test_restart_accepts_bound_history_and_current_input_check(self):
        events, turn = self.restart_live_fixture()
        with patch('scripts.verify_phase2.HKGAIClient'), \
             patch('scripts.verify_phase2.Orchestrator') as factory:
            factory.return_value.run.return_value = turn
            factory.return_value.events = events
            run_live_stage(3, self.log)

    def test_restart_first_read_must_check_required_input_not_any_file(self):
        events, turn = self.restart_live_fixture()
        first_read = next(e for e in events if e['kind'] == 'tool')
        first_read['path'] = 'unrelated_notes.md'
        with patch('scripts.verify_phase2.HKGAIClient'), \
             patch('scripts.verify_phase2.Orchestrator') as factory:
            factory.return_value.run.return_value = turn
            factory.return_value.events = events
            with self.assertRaisesRegex(AssertionError, 'input'):
                run_live_stage(3, self.log)

    def test_restart_memories_must_match_saved_sources_not_just_kinds(self):
        events, turn = self.restart_live_fixture()
        retrieved = next(e for e in events if e['kind'] == 'memory_retrieved')
        for memory in retrieved['memories']:
            memory['source_task_id'] = 'unrelated-source'
        with patch('scripts.verify_phase2.HKGAIClient'), \
             patch('scripts.verify_phase2.Orchestrator') as factory:
            factory.return_value.run.return_value = turn
            factory.return_value.events = events
            with self.assertRaisesRegex(AssertionError, 'source'):
                run_live_stage(3, self.log)

    def test_actual_missing_input_correction_and_new_process_retrieval(self):
        run_stage(1, self.log, LocalExecution)
        run_stage(2, SQLiteRunLog(self.log.path), LocalExecution)
        code = (
            'import sys; from pathlib import Path; '
            'sys.path.insert(0, str(Path.cwd() / "tests")); '
            'from test_memory import LocalExecution; '
            'from scripts.verify_memory import run_stage; '
            'from multiagent.runlog import SQLiteRunLog; '
            'run_stage(3, SQLiteRunLog(sys.argv[1]), LocalExecution)'
        )
        result = subprocess.run([sys.executable, '-B', '-c', code, str(self.log.path)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('stage=3 status=succeeded', result.stdout)
        trace = (self.directory / 'memory_stage_3.md').read_text(encoding='utf-8')
        self.assertIn('memory_id=', trace)
        self.assertIn('FileNotFoundError', trace)


if __name__ == '__main__':
    unittest.main()
