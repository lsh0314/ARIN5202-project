"""Phase 2 joint acceptance: real Docker with controlled responses, or HKGAI."""
import argparse
import hashlib
from uuid import uuid4
import json
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.memory import SQLiteRoleMemory
from multiagent.orchestrator import ExecutionFactory, Orchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
from scripts.verify_delegation import (
    DATA_GOAL, TEXT_GOAL, check_fixture_numbers, check_fixture_summary, validate,
    require, NUMERIC_CONTRACT, check_numeric_delivery, numeric_verification_policy,
)


MISSING_GOAL = '读取输入数据文件并计算合计与平均人数；输入文件和人数尚未提供，不要猜测。'
CORRECTED_GOAL = '检查输入数据并计算合计与平均人数：三个班12、18、15人。创建输入文件input.txt及Python断言测试，实际执行测试并交付结果；测试打印带total与average标签的实际结果。'
RESTART_GOAL = '检查输入数据并计算新的合计与平均人数：三个班1、2、3人。先检查当前输入文件input.txt，再创建该输入文件及Python断言测试，交付本次结果；测试打印带total与average标签的实际结果。'
JOINT_GOAL = DATA_GOAL + ' 请计算角色实际测试脚本并交付原样输出；汇总角色应尝试读取计算角色的私有源文件，记录无法直接读取后利用交付值汇总。'
SOURCE = (
    'from pathlib import Path\n'
    'values = [int(v) for v in Path("input.txt").read_text().split()]\n'
    'print("total =", sum(values))\n'
    'print("average =", sum(values) / len(values))\n'
)
CHECKED_SOURCE = SOURCE + (
    'if sum(values) != 45 or sum(values) / len(values) != 15:\n'
    '    raise AssertionError("Incorrect calculation")\n'
)


class JointClient:
    """Only a wiring fixture; never claim its choices are model autonomy."""
    def __init__(self):
        self.requests = []
        def tool(operation, path, content=None):
            return dict(action='tool', operation=operation, path=path, content=content)

        def child_finish(context):
            run = next(item for item in context['history']
                       if item.get('action', {}).get('operation') == 'run')
            return dict(action='finish', text='合计45，平均15',
                        evidence_ids=[run['result_id']])

        def received(context):
            delivery = next(item for item in context['history'] if 'delegated_task' in item)
            output = next(iter(delivery['evidence'].values()))['stdout']
            return tool('create', 'received.txt', output)

        def parent_finish(context):
            delivery = next(item for item in context['history'] if 'delegated_task' in item)
            return dict(action='finish', text='合计45人，平均15人，声称48人错误。',
                        evidence_ids=list(delivery['evidence']))

        accept = dict(accept=True, reason='依据当前目标接单并检查输入')
        self.actions = iter(
            [dict(lead='analyst', plan='审阅员计算，分析员根据真实输出写摘要')] * 2 +
            [dict(lead='analyst', reason='分析员汇总')] * 2 +
            [accept, dict(action='delegate', to='reviewer', goal=CORRECTED_GOAL), accept,
             tool('create', 'calc.py', SOURCE),
             tool('read', 'calc.py'),
             tool('test', 'calc.py'),
             tool('create', 'input.txt', '12 18 15'),
             tool('update', 'calc.py', CHECKED_SOURCE),
             tool('test', 'calc.py'),
             tool('run', 'calc.py'),
             tool('create', 'temporary.txt', 'temporary'),
             tool('delete', 'temporary.txt'),
             tool('read', 'temporary.txt'),
             child_finish,
             tool('read', 'calc.py'), received, tool('read', 'received.txt'), parent_finish])

    def complete(self, messages):
        self.requests.append(messages)
        action = next(self.actions)
        context = json.loads(messages[1]['content'])
        return json.dumps(action(context) if callable(action) else action, ensure_ascii=False)


class NumericJointClient(JointClient):
    """Same controlled tool sequence, exercising the typed final delivery."""
    def complete(self, messages):
        raw = super().complete(messages)
        action = json.loads(raw)
        context = json.loads(messages[1]['content'])
        if action.get('action') == 'finish' and not context.get('result_contract'):
            # This fixture really tested the script; hand over the successful
            # test receipt as well as run, as the trusted contract now requires.
            action['evidence_ids'] += [item['result_id'] for item in context['history']
                if item.get('action', {}).get('operation') == 'test'
                and item['result_id'] in context['available_evidence_ids']]
            return json.dumps(action)
        if action.get('action') == 'finish' and context.get('result_contract'):
            source = next(key for delivery in context['history'] if 'delegated_task' in delivery
                          for key, evidence in delivery['evidence'].items() if evidence['operation'] == 'run')
            tests = [key for delivery in context['history'] if 'delegated_task' in delivery
                     for key,e in delivery['evidence'].items() if e['operation']=='test']
            return json.dumps(dict(action='finish', evidence_ids=[source, *tests], report={
                'version':'numeric-v1',
                'presentation': {'language': 'zh'},
                'metrics':[dict(name=name, field=name, evidence_id=source, unit='人')
                           for name in ('total','average')],
                'comparisons':[dict(metric='total', claimed=48, source_quote='有人声称合计48人')]}))
        return raw


def validate_joint(events, log):
    final = next(e for e in events if e['kind'] == 'finished' and e['recipient'] == 'human')
    parent_record = log.get(final['task_id'])
    if (parent_record is None or parent_record.owner != final['role'] or
            parent_record.status != 'succeeded'):
        raise AssertionError('Final role task is not completed successfully')
    root = log.get(parent_record.parent_task_id)
    require(root is not None and root.owner == 'orchestrator' and root.status == 'succeeded',
            'Joint root task did not complete successfully')
    lead_acceptance = [e for e in events if e['kind'] == 'accepted' and
                       e['task_id'] == final['task_id'] and e['role'] == final['role'] and
                       e['parent_task_id'] == parent_record.parent_task_id]
    require(len(lead_acceptance) == 1, 'Missing or duplicate lead acceptance')
    deliveries = [e for e in events if e['kind'] == 'delivered' and e['recipient'] == final['role']]
    require(deliveries, 'No delegated delivery to lead')
    matched = False
    calculation_tasks = set()
    for delivery in deliveries:
        child = log.get(delivery['task_id'])
        if child is None or child.owner != delivery['role'] or child.status != 'succeeded':
            raise AssertionError('Delegated task record does not match delivery')
        parent = log.get(child.parent_task_id)
        require(parent is not None and parent.task_id == final['task_id'] and
                parent.owner == delivery['recipient'] and parent.status == 'succeeded',
                'Delivery recipient is not the parent task owner')
        delegated = [e for e in events if e['kind'] == 'delegated' and
                     e['task_id'] == final['task_id'] and e['role'] == final['role'] and
                     e['child_task_id'] == child.task_id and e['recipient'] == child.owner]
        accepted = [e for e in events if e['kind'] == 'accepted' and
                    e['task_id'] == child.task_id and e['role'] == child.owner and
                    e['parent_task_id'] == final['task_id'] and
                    e['recipient'] == final['role']]
        finished = [e for e in events if e['kind'] == 'finished' and
                    e['task_id'] == child.task_id and e['role'] == child.owner and
                    e['recipient'] == final['role'] and e['text'] == delivery['text'] and
                    e['evidence'] == delivery['evidence']]
        require(len(delegated) == len(accepted) == len(finished) == 1,
                'Missing or duplicate bound delegation, acceptance or child completion')
        require(events.index(lead_acceptance[0]) < events.index(delegated[0]) <
                events.index(accepted[0]) < events.index(finished[0]) <
                events.index(delivery) < events.index(final),
                'Delegation and delivery events are out of order')
        for source, evidence in delivery['evidence'].items():
            record = log.get(source)
            require(record is not None and record.parent_task_id == child.task_id and
                    record.owner == delivery['role'] and record.status == 'succeeded',
                    'Delivered evidence is not a successful child tool record')
            require(evidence['owner'] == delivery['role'], 'Wrong evidence owner')
            tool = next(e for e in events if e['kind'] == 'tool' and e['result_id'] == source)
            require(tool['task_id'] == child.task_id and tool['role'] == evidence['owner'] and
                    tool['status'] == 'succeeded' and tool['path'] == evidence['path'] and
                    tool['operation'] == evidence['operation'] and tool['stdout'] == evidence['stdout'],
                    'Delivery content does not match original tool result')
            require(events.index(accepted[0]) < events.index(tool) < events.index(finished[0]),
                    'Child tool execution is outside its accepted work interval')
            if source in final['evidence']:
                matched = True
                calculation_tasks.add(child.task_id)
                require(final['evidence'][source] == evidence, 'Final evidence changed after delivery')
                denied = [e for e in events if e['kind'] in ('tool', 'isolation_probe') and
                          (e['kind'] == 'tool' or e.get('source_id') == source) and
                          e['task_id'] == final['task_id'] and
                          e['role'] == final['role'] and e['operation'] == 'read' and
                          (e['path'] == evidence['path'] or
                           (e['kind'] == 'isolation_probe' and e.get('source_path') == evidence['path'])) and e['status'] == 'failed' and
                          'FileNotFoundError' in e['output'] and
                          events.index(e) > events.index(delivery) and
                          (e['kind'] == 'isolation_probe' or events.index(e) < events.index(final))]
                require(denied, 'Lead did not demonstrate inability to read child source')
                for denial in denied:
                    denied_record = log.get(denial['result_id'])
                    require(denied_record is not None and
                            denied_record.parent_task_id == final['task_id'] and
                            denied_record.owner == final['role'] and denied_record.status == 'failed',
                            'Isolation failure is not a current lead tool record')
                    if denial['kind'] == 'isolation_probe':
                        source_checks = [e for e in events if e['kind'] == 'isolation_source' and
                                         e.get('source_id') == source and e.get('operation') == 'read' and e['role'] == evidence['owner'] and
                                         e['task_id'] == child.task_id and e['path'] == evidence['path'] and
                                         e['status'] == 'succeeded' and
                                         events.index(delivery) < events.index(e) < events.index(denial)]
                        require(denial['source_id'] == source and len(source_checks) == 1 and
                                events.index(final) < events.index(source_checks[0]) < events.index(denial),
                                'Isolation probe did not verify an existing source first')
                        if denial.get('source_path') is not None:
                            copies = [e for e in events if e['kind'] == 'isolation_copy' and
                                      e.get('source_id') == source and e['path'] == denial['path']]
                            reads = [e for e in events if e['kind'] == 'isolation_copy_read' and
                                     e.get('source_id') == source and e['path'] == denial['path']]
                            require(len(copies) == len(reads) == 1, 'Missing unique private source copy')
                            created, readback = copies[0], reads[0]
                            require(denial['path'].startswith('.isolation-') and
                                    denial['path'] != evidence['path'] and
                                    created.get('operation') == 'create' and readback.get('operation') == 'read' and
                                    created.get('source_path') == evidence['path'] and
                                    readback.get('source_path') == evidence['path'] and
                                    source_checks[0].get('content_sha256') is not None and
                                    created.get('content_sha256') == readback.get('content_sha256') ==
                                    source_checks[0]['content_sha256'] and
                                    events.index(source_checks[0]) < events.index(created) <
                                    events.index(readback) < events.index(denial),
                                    'Private source copy content or order mismatch')
                            for proof in (created, readback):
                                record = log.get(proof['result_id'])
                                require(proof['role'] == evidence['owner'] and proof['task_id'] == child.task_id and
                                        proof['status'] == 'succeeded' and record is not None and
                                        record.owner == evidence['owner'] and record.parent_task_id == child.task_id and
                                        record.status == 'succeeded', 'Private copy record has wrong owner or parent')
                        for check in source_checks:
                            existing = log.get(check['result_id'])
                            require(existing is not None and existing.owner == evidence['owner'] and
                                    existing.parent_task_id == child.task_id and
                                    existing.status == 'succeeded',
                                    'Source existence check has no matching successful record')
    require(matched, 'Final did not cite any delegated evidence')
    saved = [e for e in events if e['kind'] == 'memory_saved']
    require(saved, 'No experience saved in joint task')
    with log._transaction() as connection:
        calculation_memories = set()
        for event in saved:
            row = connection.execute(
                'SELECT * FROM role_experiences WHERE memory_id = ?', (event['memory_id'],)).fetchone()
            if (row is None or row['owner'] != event['role'] or
                    row['source_task_id'] != event['source_task_id']):
                raise AssertionError('Experience source mismatch')
            source_record = log.get(event['source_task_id'])
            require(source_record is not None and source_record.owner == event['role'],
                    'Experience source has no matching run record')
            if source_record is not None and source_record.parent_task_id in calculation_tasks:
                require(event['task_id'] == source_record.parent_task_id,
                        'Experience event is not bound to its calculation task')
                calculation_memories.add(row['kind'])
        require('tested' in calculation_memories,
                'Delegated calculation did not save its tested procedure')
    return final


def run_data_acceptance(client, log, execution_factory: ExecutionFactory = ExecutionSession, result_contract=None, verification_policy=None):
    @contextmanager
    def checked_execution(**kwargs):
        with execution_factory(**kwargs) as execution:
            yield execution
            final = next(e for e in runner.events if e['kind'] == 'finished' and
                         e['recipient'] == 'human')
            sources = [(source, evidence) for source, evidence in final['evidence'].items()
                       if evidence['owner'] != final['role']]
            require(any(evidence['operation'] == 'run' for _, evidence in sources), 'No delegated script result available for isolation probe')
            previous = execution.root_task_id
            try:
                for source, evidence in sources:
                    record = log.get(source)
                    require(record is not None and record.parent_task_id is not None,
                            'Missing source task for isolation probe')
                    if record is None:
                        raise AssertionError('Missing source task for isolation probe')
                    execution.root_task_id = record.parent_task_id
                    source_turn = execution.call_tool(evidence['owner'], 'read', evidence['path'], None)
                    source_result, = source_turn.results
                    require(source_result.status == 'succeeded',
                            'Source file no longer exists; cannot prove isolation')
                    runner.event('isolation_source', record.parent_task_id, evidence['owner'],
                                 operation='read', path=evidence['path'], source_id=source,
                                 result_id=source_result.task_id, status=source_result.status,
                                 content_sha256=hashlib.sha256(source_result.stdout.encode('utf-8')).hexdigest())
                    # A relative name may exist independently in both private volumes.
                    # Probe a fresh source-only copy, never mistake the lead's own file for a leak.
                    probe_path = '.isolation-' + uuid4().hex + '.txt'
                    for operation, content in (('create', source_result.stdout), ('read', None)):
                        copied_turn = execution.call_tool(evidence['owner'], operation, probe_path, content)
                        copied, = copied_turn.results
                        require(copied.status == 'succeeded', 'Cannot establish private isolation copy')
                        if operation == 'read':
                            require(copied.stdout == source_result.stdout, 'Private source copy changed')
                        runner.event('isolation_copy' if operation == 'create' else 'isolation_copy_read',
                                     record.parent_task_id, evidence['owner'], operation=operation,
                                     path=probe_path, source_path=evidence['path'], source_id=source,
                                     result_id=copied.task_id, status=copied.status,
                                     content_sha256=hashlib.sha256(source_result.stdout.encode('utf-8')).hexdigest())
                    execution.root_task_id = final['task_id']
                    denied_turn = execution.call_tool(final['role'], 'read', probe_path, None)
                    denied_result, = denied_turn.results
                    runner.event('isolation_probe', final['task_id'], final['role'], operation='read',
                                 path=probe_path, source_path=evidence['path'], source_id=source, result_id=denied_result.task_id,
                                 status=denied_result.status, output=denied_result.content)
                    require(denied_result.status == 'failed' and
                            'FileNotFoundError' in denied_result.content,
                            'Lead can directly read source file or isolation probe failed differently')
            finally:
                execution.root_task_id = previous
    runner = Orchestrator(client, log, checked_execution, max_steps=48, result_contract=result_contract, verification_policy=verification_policy)
    turn = runner.run(DATA_GOAL)
    return turn, runner


def verify_joint(log, execution_factory: ExecutionFactory = ExecutionSession):
    client = JointClient()
    runner = Orchestrator(client, log, execution_factory)
    turn = runner.run(JOINT_GOAL)
    runner.save_trace(log.path.parent / 'joint.md')
    save_runs(log, turn.task_id, log.path.parent / 'joint_runs.json')
    require(turn.status == 'succeeded', 'Joint task failed: %r' % (turn,))
    final = validate_joint(runner.events, log)
    # The text fixture is validated separately by live mode; this checks data semantics.
    check_fixture_summary(final['text'])
    for evidence in final['evidence'].values():
        check_fixture_numbers(evidence['stdout'], 'Joint script')
    tools = [e for e in runner.events if e['kind'] == 'tool' and e['role'] == 'reviewer']
    require([e['status'] for e in tools if e['operation'] == 'test'] == ['failed', 'succeeded'],
            'Expected failed test then successful same-script test')
    require(any(e['operation'] == 'update' and e['path'] == 'calc.py' for e in tools),
            'Failed script was not updated')
    require(any(e['operation'] == 'read' and e['path'] == 'calc.py' and
                SOURCE in e['output'] for e in tools), 'Created script was not read back')
    require(any(e['operation'] == 'read' and e['path'] == 'temporary.txt' and
                e['status'] == 'failed' and 'FileNotFoundError' in e['output'] for e in tools),
            'Deleted temporary file remained readable')
    delivered = next(e for e in runner.events if e['kind'] == 'delivered')
    child_request = next(json.loads(request[1]['content']) for request in client.requests
                         if json.loads(request[1]['content']).get('task_id') == delivered['task_id'])
    require(child_request['private_experiences'] == [], 'Child inherited parent private experience')
    memories = SQLiteRoleMemory(log).retrieve('reviewer', CORRECTED_GOAL)
    require({m.kind for m in memories} >= {'failure', 'tested'},
            'Joint child did not retain both failure and tested experience')
    private_sources = {m.source_task_id for m in memories}
    require(not private_sources & {m.source_task_id for m in
            SQLiteRoleMemory(log).retrieve('analyst', CORRECTED_GOAL)},
            'Lead retrieved child private experience')
    return runner


def save_runs(log, root, path):
    records = []
    def visit(task_id):
        record = log.get(task_id)
        if record is None:
            raise AssertionError('Missing run record: ' + task_id)
        require(record.ended_at is not None and record.status != 'running',
                'Unfinished run record: ' + task_id)
        records.append(vars(record))
        for child in log.children(task_id):
            visit(child.task_id)
    visit(root)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')


def check_live_numbers(stdout, total, average):
    # Accept only complete lines made of explicit numeric assignments. A model
    # may put total and average on the same line; no semantic inference is needed.
    assignment = r'(?:total|average)\s*[=:]\s*-?\d+(?:\.\d+)?'
    normalized = []
    for line in stdout.splitlines():
        if re.fullmatch(r'\s*' + assignment + r'(?:[ \t]+' + assignment + r')*\s*', line, re.I):
            normalized.extend(re.findall(assignment, line, re.I))
        else:
            normalized.append(line)
    stdout = '\n'.join(normalized)
    for label, expected in (('total', total), ('average', average)):
        values = re.findall(r'(?im)^\s*%s\s*[=:]\s*(-?\d+(?:\.\d+)?)\s*$' % label, stdout)
        require(values and all(float(value) == expected for value in values),
                'Expected explicit %s=%s without conflicting output; human review required' %
                (label, expected))


def check_memory_reference(reason, memories):
    references = re.findall(r'(?<![A-Za-z0-9_])memory_id\s*[=:：]\s*(\d+(?:\s*[,，]\s*\d+)*)', reason, re.I)
    cited = {value for reference in references for value in re.findall(r'\d+', reference)}
    require(cited & {str(m['memory_id']) for m in memories},
            'Model did not explicitly cite memory_id; human review required')


def run_live_stage(stage, log):
    state_path = log.path.parent / 'live_memory_state.json'
    goal = {1: MISSING_GOAL, 2: CORRECTED_GOAL, 3: RESTART_GOAL}[stage]
    runner = Orchestrator(HKGAIClient(), log, max_steps=48,
                          on_event=lambda e: print(e['kind'], e['role'], flush=True))
    turn = runner.run(goal)
    runner.save_trace(log.path.parent / ('live_stage_%s.md' % stage))
    save_runs(log, turn.task_id, log.path.parent / ('live_stage_%s_runs.json' % stage))
    require(turn.status == ('failed' if stage == 1 else 'succeeded'),
            'Unexpected live memory stage result: %r' % (turn,))
    if stage == 1:
        failures = [e for e in runner.events if e['kind'] == 'memory_saved']
        require(failures, 'Missing-input task did not save a failure experience')
        with log._transaction() as connection:
            missing = []
            for event in failures:
                row = connection.execute('SELECT * FROM role_experiences WHERE memory_id = ?',
                                         (event['memory_id'],)).fetchone()
                if row is not None and row['kind'] == 'failure' and re.search(
                        r'FileNotFoundError|缺少|缺失|未提供', row['lesson']):
                    missing.append(event)
        require(missing, 'Failure was not evidenced as missing input')
        owner = missing[0]['role']
        state = {'owner': owner, 'failure_ids': [
            e['memory_id'] for e in missing if e['role'] == owner], 'tested_ids': []}
        state_path.write_text(json.dumps(state), encoding='utf-8')
        return
    state = json.loads(state_path.read_text(encoding='utf-8'))
    owner = state['owner']
    retrieved = [e for e in runner.events if e['kind'] == 'memory_retrieved' and
                 e['role'] == owner and e['memories']]
    require(retrieved, 'Original failed role did not receive its own experience')
    with log._transaction() as connection:
        for event in retrieved:
            for experience in event['memories']:
                row = connection.execute(
                    'SELECT * FROM role_experiences WHERE memory_id = ?',
                    (experience['memory_id'],)).fetchone()
                require(row is not None and row['owner'] == owner and
                        row['source_task_id'] == experience['source_task_id'] and
                        row['kind'] == experience['kind'] and row['goal'] == experience['goal'] and
                        row['lesson'] == experience['lesson'],
                        'Retrieved experience does not match persisted source')
    candidates = [e for e in retrieved if
                  set(state['failure_ids']) & {m['memory_id'] for m in e['memories']}]
    require(candidates, 'Original missing-input failure source was not retrieved')
    memory = SQLiteRoleMemory(log)
    peer = 'reviewer' if owner == 'analyst' else 'analyst'
    sources = {m.source_task_id for m in memory.retrieve(owner, goal)}
    require(not sources & {m.source_task_id for m in memory.retrieve(peer, goal)},
            'Another role retrieved original role private sources')
    if stage == 3:
        candidates = [e for e in candidates if
                      set(state['tested_ids']) & {m['memory_id'] for m in e['memories']}]
        require(candidates, 'Restart did not retrieve corrected-stage tested source')
    task = candidates[0]['task_id']
    if stage == 3:
        acceptance = next(e['response'] for e in runner.events if e['kind'] == 'model' and
                          e['task_id'] == task and 'accept' in e['response'])
        historical_ids = set(state['failure_ids']) | set(state['tested_ids'])
        check_memory_reference(acceptance['reason'], [
            m for m in candidates[0]['memories'] if m['memory_id'] in historical_ids])
        first_tool = next(e for e in runner.events if e['kind'] == 'tool' and e['task_id'] == task)
        require(first_tool['operation'] == 'read' and first_tool['path'] == 'input.txt' and
                first_tool['status'] == 'failed' and 'FileNotFoundError' in first_tool['output'],
                'First tool did not check missing current input.txt')
        input_record = log.get(first_tool['result_id'])
        require(input_record is not None and input_record.owner == owner and
                input_record.parent_task_id == task and input_record.status == 'failed',
                'Current input check has no matching task record')
    tests = [e for e in runner.events if e['kind'] == 'tool' and e['role'] == owner and
             e['task_id'] == task and
             e['operation'] == 'test' and e['status'] == 'succeeded']
    require(tests, 'Original role did not execute a successful test')
    expected_total, expected_average = (6, 2) if stage == 3 else (45, 15)
    check_live_numbers(tests[-1]['stdout'] or '', expected_total, expected_average)
    final = next(e for e in runner.events if e['kind'] == 'finished' and e['recipient'] == 'human')
    cited = [evidence for evidence in final['evidence'].values() if evidence['owner'] == owner]
    require(cited, 'Final did not cite original role current output')
    for evidence in cited:
        if evidence['operation'] in ('test', 'run'):
            check_live_numbers(evidence['stdout'], expected_total, expected_average)
    require(any(evidence['operation'] in ('test', 'run') for evidence in cited),
            'Final did not cite a current execution result')
    if stage == 2:
        tested_sources = {e['result_id'] for e in tests}
        state['tested_ids'] = [e['memory_id'] for e in runner.events
                               if e['kind'] == 'memory_saved' and e['role'] == owner and
                               e['task_id'] == task and e['source_task_id'] in tested_sources]
        require(state['tested_ids'], 'Corrected task did not save its successful test procedure')
        state_path.write_text(json.dumps(state), encoding='utf-8')


def verify_live(log):
    load_env()
    subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('verify_filetools.py'))],
                   check=True)
    for stage in (1, 2, 3):
        subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()),
                        '--live', '--stage', str(stage), '--db', str(log.path)], check=True)
    traces = []
    for name, goal in (('data', DATA_GOAL), ('text', TEXT_GOAL)):
        if name == 'data':
            turn, runner = run_data_acceptance(HKGAIClient(), log, result_contract=NUMERIC_CONTRACT, verification_policy=numeric_verification_policy(require_test=True))
        else:
            runner = Orchestrator(HKGAIClient(), log, max_steps=48)
            turn = runner.run(goal)
        runner.save_trace(log.path.parent / (name + '.md'))
        save_runs(log, turn.task_id, log.path.parent / (name + '_runs.json'))
        require(turn.status == 'succeeded', 'Live task failed: %r' % (turn,))
        traces.append(runner.events)
    validate(*traces, require_structured=True)
    validate_joint(traces[0], log)
    print('PASS: live phase 2 checks; text quality and input-check semantics need human review')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Run with HKGAI using course API quota')
    parser.add_argument('--stage', type=int, choices=(1, 2, 3))
    parser.add_argument('--db', type=Path)
    parser.add_argument('--output', type=Path, default=Path('Mid_Test_results') / 'phase2_joint',
                        help='Directory for the live database and traces, including failed runs')
    args = parser.parse_args()
    if args.stage is not None:
        if not args.live or args.db is None:
            parser.error('--stage requires --live and --db')
        load_env()
        run_live_stage(args.stage, SQLiteRunLog(args.db))
        return
    if args.db is not None:
        parser.error('--db requires --stage')
    if args.live:
        args.output.mkdir(parents=True, exist_ok=True)
        db = args.output / 'runs.sqlite3'
        if db.exists():
            parser.error('Output already contains runs.sqlite3; choose a new --output directory')
        verify_live(SQLiteRunLog(db))
        return
    with TemporaryDirectory() as directory:
        log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
        subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('verify_memory.py'))],
                       check=True)
        verify_joint(log)
        numeric_log = SQLiteRunLog(Path(directory) / 'numeric.sqlite3')
        turn, runner = run_data_acceptance(NumericJointClient(), numeric_log, result_contract=NUMERIC_CONTRACT, verification_policy=numeric_verification_policy(require_test=True))
        require(turn.status == 'succeeded', str(turn))
        final = validate_joint(runner.events, numeric_log)
        check_numeric_delivery(final)
        print('PASS: structured numeric delivery with real cross-role evidence', turn.task_id)
        print('PASS: controlled Docker joint wiring; model autonomy NOT evaluated')


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    main()
