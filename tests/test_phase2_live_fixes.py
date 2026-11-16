import copy
import json
import tempfile
import unittest
from pathlib import Path

from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from scripts.verify_phase2 import JointClient, run_data_acceptance, validate_joint, check_live_numbers
from test_memory import LocalExecution
from test_orchestrator import ACCEPT, FINISH, FakeExecution, ScriptedClient, negotiation


def tool(op, path='x.txt', content=None):
    return dict(action='tool', operation=op, path=path, content=content)


class ProtocolRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')
        FakeExecution.instances = []

    def run_actions(self, actions, **kwargs):
        client = ScriptedClient(actions)
        runner = Orchestrator(client, self.log, FakeExecution, **kwargs)
        turn = runner.run('检查当前输入并计算结果')
        return turn, runner, client

    def test_live_acceptance_shapes_receive_exact_stage_feedback(self):
        bad_responses = [dict(ACCEPT, memory_refs=[2]), dict(ACCEPT, memory_id=1),
                         dict(ACCEPT, action={'type': 'delegate', 'target': 'reviewer'}),
                         dict(action=ACCEPT, memory_refs=[2]),
                         dict(action='accept', reason='接单', delegation_targets=['reviewer'])]
        for bad in bad_responses:
            with self.subTest(bad=bad):
                def corrected(context):
                    self.assertEqual(FakeExecution.instances[-1].calls, [])
                    self.assertEqual(self.log.children(context['task_id']), ())
                    return ACCEPT
                turn, runner, client = self.run_actions(negotiation() + [bad, corrected, FINISH])
                self.assertEqual(turn.status, 'succeeded')
                self.assertEqual(len([e for e in runner.events if e['kind'] == 'accepted']), 1)
                feedback = client.requests[5][-1]['content']
                self.assertIn('仅允许：accept, reason', feedback)
                self.assertIn('多余：', feedback)
                self.assertIn('当前仅为接单确认阶段', feedback)
                self.assertIn('"accept":true', feedback)
                self.assertIn('reason 必须是字符串', feedback)

    def test_two_invalid_acceptances_fail_without_tools_or_delegation(self):
        turn, runner, _ = self.run_actions(negotiation() + [dict(ACCEPT, memory_refs=[2]),
            dict(action=ACCEPT, memory_refs=[2])])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 6)
        self.assertEqual(FakeExecution.instances[-1].calls, [])
        self.assertFalse(any(e['kind'] in ('accepted', 'delegated', 'tool') for e in runner.events))
        lead, = self.log.children(turn.task_id)
        self.assertEqual(self.log.children(lead.task_id), ())

    def test_schema_tracks_stage_but_program_still_validates_provider_response(self):
        class SchemaClient(ScriptedClient):
            schemas = []
            def complete_structured(self, messages, schema=None):
                self.schemas.append(schema)
                return self.complete(messages)
        client = SchemaClient(negotiation() + [dict(ACCEPT, memory_refs=[2]), ACCEPT, FINISH])
        runner = Orchestrator(client, self.log, FakeExecution)
        turn = runner.run('比较文本')
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(client.schemas[0]['required'], ['lead', 'plan'])
        self.assertEqual(client.schemas[2]['required'], ['lead', 'reason'])
        self.assertEqual(client.schemas[4]['required'], ['accept', 'reason'])
        self.assertEqual(client.schemas[4], client.schemas[5])
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'invalid_response']), 1)
        self.assertIsNone(client.schemas[-1])

    def test_rejected_child_can_be_revised_without_leaking_private_reason(self):
        first = dict(action='delegate', to='reviewer', goal='比较以下文字，特别检查是否把')
        second = dict(action='delegate', to='reviewer', goal='比较已授权文字A和B，检查是否过度推断')
        def revise(context):
            entry = context['history'][-1]
            self.assertEqual(entry['status'], 'rejected')
            self.assertEqual(entry['goal'], first['goal'])
            self.assertNotIn('private-marker', json.dumps(context))
            self.assertEqual(FakeExecution.instances[-1].calls, [])
            return second
        turn, runner, client = self.run_actions(negotiation() + [ACCEPT, first,
            dict(accept=False, reason='private-marker: 子角色的私有诊断'), revise, ACCEPT, FINISH, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        parent, = self.log.children(turn.task_id)
        children = self.log.children(parent.task_id)
        self.assertEqual([c.status for c in children], ['failed', 'succeeded'])
        self.assertIn('private-marker', children[0].error)
        for request in (client.requests[7], client.requests[-1]):
            self.assertNotIn('private-marker', json.dumps(request))
        recovered, = [e for e in runner.events if e['kind'] == 'delegation_recovered']
        self.assertEqual(recovered['rejected_task_ids'], [children[0].task_id])
        self.assertEqual(recovered['replacement_task_id'], children[1].task_id)
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'delivered']), 1)
        with self.log._transaction() as conn:
            row = conn.execute('SELECT owner,kind FROM role_experiences WHERE source_task_id=?',
                               (children[0].task_id,)).fetchone()
        self.assertEqual(tuple(row), ('reviewer', 'failure'))

    def test_repeated_child_rejections_use_original_budget(self):
        delegate = dict(action='delegate', to='reviewer', goal='需要复核')
        reject = dict(accept=False, reason='不能接单')
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT, delegate, reject, delegate, reject], max_steps=9)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 9)
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'delegation_rejected']), 2)
        self.assertEqual(FakeExecution.instances[-1].calls, [])

    def test_unresolved_rejection_cannot_be_marked_finished(self):
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal='需要复核'),
            dict(accept=False, reason='目标不完整'), FINISH, FINISH])
        self.assertEqual(turn.status, 'failed')
        self.assertFalse(any(e['kind'] == 'finished' for e in runner.events))
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'invalid_response']), 2)

    def test_text_finish_feedback_exposes_only_available_evidence(self):
        bad = dict(action='finish', text='比较结论', evidence_ids=['planned-file.md'])
        def corrected(context):
            self.assertEqual(context['available_evidence_ids'], [])
            self.assertEqual(FakeExecution.instances[-1].calls, [])
            return FINISH
        turn, runner, client = self.run_actions(negotiation() + [ACCEPT, bad, corrected])
        self.assertEqual(turn.status, 'succeeded')
        self.assertIn('evidence_ids=[]', client.requests[-1][-1]['content'])
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'finished']), 1)

    def test_invalid_lead_is_corrected_before_sandbox(self):
        def corrected(context):
            self.assertEqual(FakeExecution.instances, [])
            return negotiation()[0]
        turn, runner, client = self.run_actions(
            [dict(lead='1', plan='错误编号'), corrected] + negotiation()[1:] + [ACCEPT, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(runner.steps, 7)
        self.assertIn('analyst', client.requests[1][-1]['content'])
        self.assertIn('未知角色', client.requests[1][-1]['content'])

    def test_extra_delegate_content_corrected_before_child_creation(self):
        good = dict(action='delegate', to='reviewer', goal='独立复核')
        def corrected(context):
            self.assertEqual(self.log.children(context['task_id']), ())
            return good
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(good, content='不允许的字段'), corrected, ACCEPT, FINISH, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'delegated']), 1)
        self.assertEqual(FakeExecution.instances[0].calls, [])

    def test_delegate_extra_null_uses_strict_repair_without_side_effects(self):
        good = dict(action='delegate', to='reviewer', goal='独立复核')
        test = self
        class Client(ScriptedClient):
            def complete_structured(self, messages, schema=None):
                if len(self.requests) == 6:
                    test.assertEqual(schema['required'], ['action', 'to', 'goal'])
                    test.assertFalse(schema['additionalProperties'])
                    test.assertEqual(schema['properties']['action']['enum'], ['delegate'])
                    test.assertIn('即使值为 null 也禁止', messages[-1]['content'])
                    context = json.loads(messages[1]['content'])
                    test.assertEqual(test.log.children(context['task_id']), ())
                    test.assertEqual(FakeExecution.instances[-1].calls, [])
                return self.complete(messages)
        client = Client(negotiation() + [ACCEPT, dict(good, content=None), good,
                                        ACCEPT, FINISH, FINISH])
        runner = Orchestrator(client, self.log, FakeExecution)
        self.assertEqual(runner.run('复核').status, 'succeeded')
        self.assertEqual(sum(e['kind'] == 'delegated' for e in runner.events), 1)

    def test_provider_ignoring_delegate_repair_schema_still_fails(self):
        bad = dict(action='delegate', to='reviewer', goal='复核', content=None)
        class Client(ScriptedClient):
            def complete_structured(self, messages, schema=None):
                return self.complete(messages)
        runner = Orchestrator(Client(negotiation() + [ACCEPT, bad, bad]), self.log, FakeExecution)
        turn = runner.run('复核')
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 7)
        lead, = self.log.children(turn.task_id)
        self.assertEqual(self.log.children(lead.task_id), ())
        self.assertEqual(FakeExecution.instances[-1].calls, [])

    def test_delegate_schema_repair_never_bypasses_authority(self):
        for target in ('analyst', 'unknown'):
            with self.subTest(target=target):
                bad = dict(action='delegate', to=target, goal='复核', content=None)
                class Client(ScriptedClient):
                    def complete_structured(self, messages, schema=None):
                        if len(self.requests) == 6:
                            self_test.assertIsNone(schema)
                        return self.complete(messages)
                self_test = self
                client = Client(negotiation() + [ACCEPT, bad,
                                dict(action='delegate', to=target, goal='复核')])
                runner = Orchestrator(client, self.log, FakeExecution)
                turn = runner.run('复核')
                self.assertEqual(turn.status, 'failed')
                lead, = self.log.children(turn.task_id)
                self.assertEqual(self.log.children(lead.task_id), ())

    def test_extra_tool_fields_get_strict_repair_and_execute_only_once(self):
        for operation, content in (('create', ''), ('read', None)):
            with self.subTest(operation=operation):
                good = tool(operation, content=content)
                test = self
                class Client(ScriptedClient):
                    def complete_structured(self, messages, schema=None):
                        if len(self.requests) == 6:
                            test.assertEqual(schema['required'], ['action', 'operation', 'path', 'content'])
                            test.assertFalse(schema['additionalProperties'])
                            test.assertEqual(schema['properties']['operation']['enum'], [operation])
                            test.assertEqual(schema['properties']['content']['type'], 'string' if operation == 'create' else 'null')
                            test.assertEqual(FakeExecution.instances[-1].calls, [])
                            context = json.loads(messages[1]['content'])
                            test.assertEqual(test.log.children(context['task_id']), ())
                        return self.complete(messages)
                client = Client(negotiation() + [ACCEPT, dict(good, content_type='full'), good, FINISH])
                runner = Orchestrator(client, self.log, FakeExecution)
                self.assertEqual(runner.run('工具字段修复').status, 'succeeded')
                self.assertEqual(FakeExecution.instances[-1].calls, [('analyst', operation, 'x.txt', content)])

    def test_tool_schema_cannot_bypass_paths_or_extend_retry_budget(self):
        for bad_path, corrected in ((False, False), (False, True), (True, True)):
            with self.subTest(bad_path=bad_path, corrected=corrected):
                good = tool('create', '../escape.txt' if bad_path else 'x.txt', 'text')
                bad = dict(good, content_type='full')
                # The provider may ignore the strict schema or change to an illegal path.
                reply = tool('create', '../escape.txt', 'text') if corrected else bad
                turn, runner, _ = self.run_actions(negotiation() + [ACCEPT, bad, reply])
                self.assertEqual(turn.status, 'failed')
                self.assertEqual(runner.steps, 7)
                self.assertEqual(FakeExecution.instances[-1].calls, [])
                lead, = self.log.children(turn.task_id)
                self.assertEqual(self.log.children(lead.task_id), ())

    def test_script_payload_feedback_repairs_arguments_and_extra_fields_together(self):
        source = 'assert 2 + 2 == 4\nprint("SELFTEST_OK")\n'
        for operation in ('run', 'test'):
            for extra in ({}, {'content_note': None}):
                with self.subTest(operation=operation, extra=extra):
                    bad = dict(tool(operation, 'selftest.py', source), **extra)

                    def write_script(context):
                        feedback = client.requests[-1][-1]['content']
                        self.assertIn('run/test 的 content 必须为 null', feedback)
                        self.assertIn('create/update', feedback)
                        self.assertIn('写入成功后', feedback)
                        self.assertEqual(context['history'], [])
                        self.assertEqual(self.log.children(context['task_id']), ())
                        return tool('create', 'selftest.py', source)

                    def finish(context):
                        self.assertEqual(
                            [item['action']['operation'] for item in context['history']],
                            ['create', operation])
                        self.assertIn('SELFTEST_OK', context['history'][-1]['output'])
                        return dict(action='finish', text='Script executed.',
                                    evidence_ids=[context['history'][-1]['result_id']])

                    client = ScriptedClient(negotiation() + [
                        ACCEPT, bad, write_script, tool(operation, 'selftest.py'), finish])
                    runner = Orchestrator(client, self.log, LocalExecution)
                    self.assertEqual(runner.run('Write and execute a script.').status, 'succeeded')
                    self.assertEqual(sum(e['kind'] == 'invalid_response' for e in runner.events), 1)

    def test_script_payload_hint_does_not_execute_invalid_replies_or_extend_budget(self):
        bad = dict(tool('test', 'selftest.py', 'assert True\n'), content_note=None)
        turn, runner, client = self.run_actions(negotiation() + [ACCEPT, bad, bad])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 7)
        self.assertEqual(len(client.requests), 7)
        self.assertEqual(FakeExecution.instances[-1].calls, [])
        lead, = self.log.children(turn.task_id)
        self.assertEqual(self.log.children(lead.task_id), ())
        self.assertIn('run/test 的 content 必须为 null', client.requests[-1][-1]['content'])

    def test_final_missing_delivered_run_can_be_corrected_without_reexecution(self):
        child_finish = lambda c: dict(action='finish', text='真实运行结果',
                                     evidence_ids=[c['history'][-1]['result_id']])
        parent_finish = lambda c: dict(action='finish', text='依据子角色结果汇总',
                                      evidence_ids=list(c['history'][-1]['evidence']))
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='delegate', to='reviewer', goal='运行计算'), ACCEPT,
            tool('run', 'calc.py'), child_finish, FINISH, parent_finish])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(len(FakeExecution.instances[0].calls), 1)
        invalid = [e for e in runner.events if e['kind'] == 'invalid_response']
        self.assertEqual(len(invalid), 1)
        self.assertIn('run', invalid[0]['error'])

    def test_missing_null_corrected_and_read_executes_once(self):
        def corrected(context):
            self.assertEqual(FakeExecution.instances[0].calls, [])
            return tool('read')
        turn, _, client = self.run_actions(negotiation() + [ACCEPT,
            dict(action='tool', operation='read', path='x.txt'), corrected, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(len(FakeExecution.instances[0].calls), 1)
        self.assertIn('content', client.requests[-2][-1]['content'])

    def test_persistent_invalid_lead_stops_within_correction_budget(self):
        bad = dict(lead='1', plan='bad')
        turn, runner, _ = self.run_actions([bad, bad, negotiation()[0]])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 2)
        self.assertEqual(FakeExecution.instances, [])
        self.assertEqual(self.log.children(turn.task_id), ())

    def test_persistent_invalid_read_creates_no_tool_record(self):
        bad = dict(action='tool', operation='read', path='x.txt')
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT, bad, bad])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances[0].calls, [])
        lead, = self.log.children(turn.task_id)
        self.assertEqual(self.log.children(lead.task_id), ())

    def test_correction_cannot_exceed_global_budget(self):
        turn, runner, _ = self.run_actions([dict(lead='1', plan='bad'), negotiation()[0]], max_steps=1)
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(runner.steps, 1)

    def test_repeated_create_and_read_are_not_executed_twice(self):
        create, read = tool('create', content='input'), tool('read')
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT,
            create, create, read, read, FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual([c[1] for c in FakeExecution.instances[0].calls], ['create', 'read'])
        self.assertEqual(len([e for e in runner.events if e['kind'] == 'invalid_response']), 2)

    def test_updated_file_can_be_read_and_corrected_test_rerun(self):
        actions = [tool('create', content='v1'), tool('read'), tool('update', content='v2'),
                   tool('read'), tool('create', 'test.py', 'assert False'),
                   tool('test', 'test.py'), tool('update', 'test.py', 'assert True'), tool('test', 'test.py')]
        turn, _, _ = self.run_actions(negotiation() + [ACCEPT] + actions + [FINISH])
        self.assertEqual(turn.status, 'succeeded')
        self.assertEqual(len(FakeExecution.instances[0].calls), len(actions))

    def test_failed_repeated_create_gets_feedback_and_can_progress(self):
        # Actual local file tools: the second create has changed content but fails
        # with FileExistsError. Repeating it unchanged is blocked before execution.
        actions = negotiation() + [ACCEPT, tool('create', content='v1'),
            tool('create', content='v2'), tool('create', content='v2'),
            tool('read'), FINISH]
        runner = Orchestrator(ScriptedClient(actions), self.log, LocalExecution)
        turn = runner.run('读取输入并核对')
        self.assertEqual(turn.status, 'succeeded')
        events = [e for e in runner.events if e['kind'] == 'tool']
        self.assertEqual([e['status'] for e in events], ['succeeded', 'failed', 'succeeded'])
        self.assertIn('FileExistsError', events[1]['output'])

    def test_explicit_failure_preserves_missing_input_experience(self):
        turn, runner, _ = self.run_actions(negotiation() + [ACCEPT,
            dict(action='fail', reason='当前输入文件未提供，无法计算')])
        self.assertEqual(turn.status, 'failed')
        self.assertEqual(FakeExecution.instances[0].calls, [])
        self.assertEqual([m.kind for m in runner.memory.retrieve('analyst', '检查当前输入并计算结果')], ['failure'])

    def test_test_contract_uses_actual_success_and_preserves_retests(self):
        actions = negotiation() + [ACCEPT, tool('create', 'test.py', 'assert False'),
            tool('test', 'test.py'), tool('update', 'test.py', 'assert True'),
            tool('run', 'test.py'), tool('test', 'test.py'), FINISH]
        runner = Orchestrator(ScriptedClient(actions), self.log, LocalExecution)
        turn = runner.run('实际执行断言测试并检查结果')
        self.assertEqual(turn.status, 'succeeded')
        with self.log._transaction() as conn:
            rows = conn.execute('SELECT * FROM role_experiences ORDER BY memory_id').fetchall()
        self.assertEqual([r['kind'] for r in rows], ['failure', 'tested'])
        tests = [e for e in runner.events if e['kind'] == 'tool' and e['operation'] == 'test']
        self.assertEqual([e['status'] for e in tests], ['failed', 'succeeded'])
        self.assertEqual(rows[-1]['source_task_id'], tests[-1]['result_id'])
        self.assertIn('tested', {m.kind for m in runner.memory.retrieve('analyst', '实际执行断言测试并检查结果')})


class TwoRunClient(JointClient):
    def __init__(self):
        super().__init__()
        actions = list(self.actions)
        index = next(i for i, a in enumerate(actions) if isinstance(a, dict) and a.get('operation') == 'run')
        actions.insert(index + 1, dict(actions[index]))
        self.actions = iter(actions)

    def complete(self, messages):
        response = json.loads(super().complete(messages))
        context = json.loads(messages[1]['content'])
        if response.get('action') == 'finish' and not any('delegated_task' in h for h in context['history']):
            response['evidence_ids'] = [h['result_id'] for h in context['history']
                                        if h.get('action', {}).get('operation') == 'run']
        return json.dumps(response)


class TestAndRunClient(TwoRunClient):
    def complete(self, messages):
        response = json.loads(super().complete(messages))
        context = json.loads(messages[1]['content'])
        if response.get('action') == 'finish' and not any('delegated_task' in h for h in context['history']):
            response['evidence_ids'] = [h['result_id'] for h in context['history']
                                        if h.get('action', {}).get('operation') in ('test', 'run') and h.get('status') == 'succeeded']
        return json.dumps(response)


class LiveNumberFormatTests(unittest.TestCase):
    def test_live_comma_separated_claim_and_verdict(self):
        from scripts.verify_delegation import check_fixture_summary
        check_fixture_summary('三个班报名人数分别为12、18、15人。核对结果：合计45人，平均15人。有人声称合计48人，不正确，比实际多3人。结论仅基于所给的这三个报名人数，其真实运行输出为 total=45、average=15.0、claimed_total=48、claim_is_correct=False。')

    def test_separated_verdict_remains_unambiguous_and_consistent(self):
        from scripts.verify_delegation import check_fixture_summary
        for suffix in ('正确', '可能不正确', '并非不正确', '没有错误',
                       '不正确，比实际少3人', '不正确，比实际多4人',
                       '不正确，但其实正确', '不正确，另一结果是正确的'):
            for prefix in ('合计45人，平均15人。', '合计45人，平均15人，声称48人错误。'):
                with self.subTest(suffix=suffix, prefix=prefix), self.assertRaises(AssertionError):
                    check_fixture_summary(prefix + '有人声称合计48人，' + suffix + '。')
        for text in ('合计15人，平均45人。有人声称合计48人，不正确，比实际多3人。',
                     '合计45人，平均15人。有人声称合计48人。另一判断不正确。',
                     '合计45人，平均15人。有人声称合计48人，不正确，比实际多3人。声称48人正确。'):
            with self.subTest(text=text), self.assertRaises(AssertionError):
                check_fixture_summary(text)

    def test_live_quoted_claim_subject_with_de_shengcheng(self):
        from scripts.verify_delegation import check_fixture_summary
        check_fixture_summary('三个班报名人数分别为12、18、15，合计45人，平均每班15人；因此“合计48人”的声称不正确（多算3人）。')

    def test_quoted_claim_subject_rejects_wrong_ambiguous_or_conflicting_verdict(self):
        from scripts.verify_delegation import check_fixture_summary
        prefix = '三个班报名人数分别为12、18、15，合计45人，平均每班15人；因此“合计48人”的声称'
        for ending in ('正确', '可能不正确', '并非不正确', '不正确（少算3人）',
                       '不正确（多算4人）', '不正确，但“合计48人”的声称正确'):
            with self.subTest(ending=ending), self.assertRaises(AssertionError):
                check_fixture_summary(prefix + ending + '。')
        for bad_numbers in ('合计15人，平均每班45人', '合计48人，平均每班15人'):
            with self.subTest(numbers=bad_numbers), self.assertRaises(AssertionError):
                check_fixture_summary(bad_numbers + '；因此“合计48人”的声称不正确（多算3人）。')

    def test_direct_claim_with_possessive_or_copula_stays_strict(self):
        from scripts.verify_delegation import check_fixture_summary
        for judgement in ('原声称的“合计48人”不正确', '原声称“合计为48人”错误'):
            check_fixture_summary('合计45人，平均15人，' + judgement + '。')
        for judgement in ('原声称的“合计48人”并非错误', '原声称“合计为48人”没有错误',
                          '原声称的“合计48人”可能错误', '原声称的“合计48人”正确',
                          '原声称的“合计48人”错误，但声称48人正确'):
            with self.subTest(judgement=judgement), self.assertRaises(AssertionError):
                check_fixture_summary('合计45人，平均15人，' + judgement + '。')

    def test_reported_premise_requires_separate_unambiguous_verdict(self):
        from scripts.verify_delegation import check_fixture_summary
        check_fixture_summary('三个班12、18、15人，正确合计45人，平均15人；有人声称合计48人，声称48人错误。')
        for ending in ('', '声称48人正确', '声称48人并非错误', '声称48人可能错误',
                       '声称48人错误，但声称48人正确'):
            with self.subTest(ending=ending), self.assertRaises(AssertionError):
                check_fixture_summary('合计45人，平均15人；有人声称合计48人，' + ending)

    def test_claim_metadata_is_not_the_computed_total_label(self):
        from scripts.verify_delegation import check_fixture_numbers
        check_fixture_numbers('total=45\naverage=15.0\nclaimed_total=48\nexpected_average=16\n', 'output')
        for output in ('claimed_total=45\naverage=15', 'total=45\nexpected_average=15',
                       'total=48\naverage=15\nclaimed_total=45',
                       'total=45\naverage=15\ntotal=48'):
            with self.subTest(output=output), self.assertRaises(AssertionError):
                check_fixture_numbers(output, 'output')

    def test_direct_rejection_may_include_verified_difference(self):
        from scripts.verify_delegation import check_fixture_summary
        for suffix in ('（相差3人）', '(相差3人)', '（多算3人）', '（多算了3人）', '（高估3人）', '（比实际多3人）'):
            check_fixture_summary('合计45人，平均15人，声称48人错误' + suffix + '。')
        for judgement in ('声称48人错误（多算4人）', '声称48人错误（少算3人）', '声称48人错误（相差4人）', '声称48人错误（并非错误）',
                          '声称48人可能错误（相差3人）', '声称48人正确（相差3人）'):
            with self.subTest(judgement=judgement), self.assertRaises(AssertionError):
                check_fixture_summary('合计45人，平均15人，' + judgement + '。')

    def test_direct_verdict_connectives_do_not_hide_negation(self):
        from scripts.verify_delegation import check_fixture_summary
        for prefix in ('因此', '所以', '故', '据此', '由此可知', '结论：'):
            check_fixture_summary('合计45人，平均15人，' + prefix + '声称合计48人错误。')
            for verdict in ('并非错误', '没有错误', '可能错误', '正确'):
                with self.subTest(prefix=prefix, verdict=verdict), self.assertRaises(AssertionError):
                    check_fixture_summary('合计45人，平均15人，' + prefix + '声称合计48人' + verdict + '。')

    def test_explicit_same_line_assignments(self):
        check_live_numbers('total=45 average=15.0\n', 45, 15)
        check_live_numbers('average: 15 total: 45\n', 45, 15)

    def test_wrong_conflicting_or_qualified_assignments_are_rejected(self):
        for output in ('total=15 average=45', 'total=45 average=15 total=48',
                       'total=45 average=15 maybe', 'not total=45 average=15',
                       'total=45 average=15.9', 'total=45 average=15\ntotal=48'):
            with self.subTest(output=output), self.assertRaises(AssertionError):
                check_live_numbers(output, 45, 15)


class IsolationPairingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log = SQLiteRunLog(Path(directory.name) / 'runs.sqlite3')
        turn, self.runner = run_data_acceptance(TwoRunClient(), self.log, LocalExecution)
        self.assertEqual(turn.status, 'succeeded', turn.results[0].content)
        # Exercise the trusted-probe route without ordinary model read failures
        # masking absent or mismatched probes. Controlled-route tests remain intact.
        self.events = [e for e in self.runner.events if not (e['kind'] == 'tool' and
                       e['role'] == 'analyst' and e['operation'] == 'read' and e['path'] == 'calc.py')]

    def test_two_sources_for_same_path_have_independent_probe_pairs(self):
        probes = [e for e in self.events if e['kind'] == 'isolation_probe']
        self.assertEqual(len(probes), 2)
        self.assertEqual(len({e['source_id'] for e in probes}), 2)
        self.assertEqual(len({e['source_path'] for e in probes}), 1)
        self.assertEqual(len({e['path'] for e in probes}), 2)
        validate_joint(self.events, self.log)

    def test_same_filename_in_both_roles_does_not_fail_isolation(self):
        class CollidingClient(JointClient):
            def __init__(self):
                super().__init__()
                actions = list(self.actions)
                index = next(i for i, a in enumerate(actions) if isinstance(a, dict) and a.get('action') == 'delegate')
                actions.insert(index, tool('create', 'calc.py', '# independent lead file'))
                self.actions = iter(actions)
        turn, runner = run_data_acceptance(CollidingClient(), self.log, LocalExecution)
        self.assertEqual(turn.status, 'succeeded', turn.results[0].content)
        self.assertTrue(any(e['kind'] == 'tool' and e['role'] == 'analyst' and
                            e['operation'] == 'read' and e['path'] == 'calc.py' and
                            e['status'] == 'succeeded' for e in runner.events))
        validate_joint(runner.events, self.log)

    def test_actual_private_probe_leak_still_fails(self):
        class LeakyExecution(LocalExecution):
            def call_tool(self, role, operation, path, content):
                if role == 'analyst' and operation == 'read' and path.startswith('.isolation-'):
                    peer = Path(self.temp.name) / 'reviewer' / path
                    local = Path(self.temp.name) / role / path
                    local.parent.mkdir(exist_ok=True)
                    local.write_text(peer.read_text())
                return super().call_tool(role, operation, path, content)
        turn, runner = run_data_acceptance(TwoRunClient(), self.log, LeakyExecution)
        self.assertEqual(turn.status, 'failed')
        self.assertIn('Lead can directly read source file', turn.results[0].content)

    def test_private_copy_missing_or_tampered_proof_is_rejected(self):
        for defect in ('missing', 'hash', 'owner', 'parent', 'source', 'order', 'record', 'source_path'):
            with self.subTest(defect=defect):
                events = copy.deepcopy(self.events)
                copy_event = next(e for e in events if e['kind'] == 'isolation_copy')
                if defect == 'missing': events.remove(copy_event)
                elif defect == 'hash': copy_event['content_sha256'] = 'wrong'
                elif defect == 'owner': copy_event['role'] = 'analyst'
                elif defect == 'parent': copy_event['task_id'] = 'wrong'
                elif defect == 'source': copy_event['source_id'] = 'wrong'
                elif defect == 'order': events.remove(copy_event); events.append(copy_event)
                elif defect == 'record': copy_event['result_id'] = 'wrong'
                else: copy_event['source_path'] = 'wrong.py'
                with self.assertRaises(AssertionError): validate_joint(events, self.log)

    def test_test_and_run_citations_each_get_their_own_probe(self):
        turn, runner = run_data_acceptance(TestAndRunClient(), self.log, LocalExecution)
        self.assertEqual(turn.status, 'succeeded')
        events = [e for e in runner.events if not (e['kind'] == 'tool' and
                  e['role'] == 'analyst' and e['operation'] == 'read' and e['path'] == 'calc.py')]
        final = next(e for e in events if e['kind'] == 'finished' and e['recipient'] == 'human')
        sources = {key for key, value in final['evidence'].items() if value['owner'] != final['role']}
        self.assertEqual({e['source_id'] for e in events if e['kind'] == 'isolation_probe'}, sources)
        self.assertEqual({v['operation'] for v in final['evidence'].values()}, {'test', 'run'})
        validate_joint(events, self.log)

    def test_mismatches_missing_source_and_wrong_order_are_rejected(self):
        for defect in ('probe_id', 'source_id', 'missing_source', 'source_order',
                       'probe_order', 'source_parent', 'source_record', 'probe_parent', 'operation'):
            with self.subTest(defect=defect):
                events = copy.deepcopy(self.events)
                source = next(e for e in events if e['kind'] == 'isolation_source')
                probe = next(e for e in events if e['kind'] == 'isolation_probe')
                if defect == 'probe_id': probe['source_id'] = 'wrong'
                elif defect == 'source_id': source['source_id'] = 'wrong'
                elif defect == 'missing_source': events.remove(source)
                elif defect == 'source_order':
                    events.remove(source); events.append(source)
                elif defect == 'probe_order':
                    events.remove(probe); events.insert(0, probe)
                elif defect == 'source_parent': source['task_id'] = 'wrong'
                elif defect == 'source_record': source['result_id'] = probe['result_id']
                elif defect == 'probe_parent': probe['task_id'] = 'wrong'
                else: source['operation'] = 'run'
                with self.assertRaises(AssertionError):
                    validate_joint(events, self.log)


class MemoryReferenceBoundaryTests(unittest.TestCase):
    def test_chinese_adjacent_reference_matches_real_history(self):
        from scripts.verify_phase2 import check_memory_reference
        check_memory_reference('类似流程可参考本次检索到的私有经验memory_id=2（仅作方法参考，不沿用旧数值或旧输出）', [{'memory_id': 2}])

    def test_reference_still_requires_exact_label_and_historical_id(self):
        from scripts.verify_phase2 import check_memory_reference
        for reason in ('私有经验memory_id=99', '班级人数2', 'memory_id=20',
                       'fake_memory_id=2', 'othermemory_id=2', 'memory_ids=2', 'memory_id缺失2'):
            with self.subTest(reason=reason), self.assertRaises(AssertionError):
                check_memory_reference(reason, [{'memory_id': 2}])


if __name__ == '__main__':
    unittest.main()
