"""Deterministic phase 2 C acceptance with real Docker; no HKGAI calls."""
import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, List, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.hkgai import ModelError
from multiagent.memory import SQLiteRoleMemory
from multiagent.orchestrator import ExecutionFactory, Orchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession


GOAL = '检查输入文件并计算数据合计'
SIMILAR_GOAL = '检查输入文件并计算新的数据合计'
TEST = (
    'from pathlib import Path\n'
    'values = [int(v) for v in Path("input.txt").read_text().split()]\n'
    'if sum(values) != 45:\n'
    '    raise AssertionError("Incorrect total")\n'
    'print(sum(values))\n'
)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class AcceptanceClient:
    def __init__(self, stage):
        if stage not in (1, 2, 3):
            raise ValueError('Expected memory acceptance stage 1, 2 or 3')
        expected_total = 6 if stage == 3 else 45
        self.requests = []
        negotiation = ([{'lead': 'analyst', 'plan': '分析员检查输入并计算'}] * 2 +
                       [{'lead': 'analyst', 'reason': '按本次目标分工'}] * 2)
        def accept(context):
            memories = context['private_experiences']
            if stage > 1:
                require(memories, 'No experience retrieved after restart')
                require(any(m['kind'] == 'failure' for m in memories),
                        'Missing failure experience')
            if stage == 3:
                require(any(m['kind'] == 'tested' for m in memories),
                        'Missing tested experience')
            references = ','.join(str(m['memory_id']) for m in memories)
            return {'accept': True, 'reason': '先检查本次输入；引用经验 memory_id=' + references}

        def tool(operation, path, content=None):
            return dict(action='tool', operation=operation, path=path, content=content)

        def finish(context):
            result = context['history'][-1]
            require(result['status'] == 'succeeded', 'Test did not succeed')
            return dict(action='finish', text='断言核对合计%s' % expected_total,
                        evidence_ids=[result['result_id']])

        actions: List[Union[dict, Callable[[dict], dict], Exception]] = [*negotiation, accept]
        if stage == 3:
            actions.append(tool('read', 'input.txt'))
        actions.append(tool('create', 'test_input.py', TEST.replace('45', str(expected_total))))
        if stage == 1:
            actions.append(tool('test', 'test_input.py'))
            actions.append(ModelError('输入文件 input.txt 缺失，补充后重试。'))
        else:
            actions += [tool('create', 'input.txt', '1 2 3' if stage == 3 else '12 18 15'),
                        tool('test', 'test_input.py'), finish]
        self.actions = iter(actions)

    def complete(self, messages):
        self.requests.append(messages)
        action = next(self.actions)
        if isinstance(action, Exception):
            raise action
        context = json.loads(messages[1]['content'])
        return json.dumps(action(context) if callable(action) else action, ensure_ascii=False)


def run_stage(stage, log, execution_factory: ExecutionFactory = ExecutionSession):
    client = AcceptanceClient(stage)
    runner = Orchestrator(client, log, execution_factory)
    turn = runner.run(SIMILAR_GOAL if stage == 3 else GOAL)
    expected = 'failed' if stage == 1 else 'succeeded'
    require(turn.status == expected, 'Unexpected task result: %r' % (turn,))
    root = log.get(turn.task_id)
    require(root is not None and root.status == expected, 'Root run status does not match')
    memories = SQLiteRoleMemory(log).retrieve('analyst', SIMILAR_GOAL)
    require(memories, 'No persistent role experience')
    require(SQLiteRoleMemory(log).retrieve('reviewer', SIMILAR_GOAL) == (),
            'Private experience leaked to reviewer retrieval')
    for item in memories:
        record = log.get(item.source_task_id)
        require(record is not None and record.owner == 'analyst' and record.ended_at is not None,
                'Experience source is not a completed analyst task')
    if stage == 1:
        failed_test = next(e for e in runner.events
                           if e['kind'] == 'tool' and e['operation'] == 'test')
        require(failed_test['status'] == 'failed', 'Missing input test did not fail')
        require(any('FileNotFoundError' in item.lesson for item in memories),
                'Missing FileNotFoundError experience')
    else:
        finished = next(e for e in runner.events if e['kind'] == 'finished')
        expected_output = '6\n' if stage == 3 else '45\n'
        require(any(e['stdout'] == expected_output for e in finished['evidence'].values()),
                'Current test output does not match expected total')
    if stage == 3:
        tool = next(e for e in runner.events if e['kind'] == 'tool')
        require(tool['operation'] == 'read' and tool['path'] == 'input.txt',
                'First action did not check current input')
        require(tool['status'] == 'failed', 'Temporary sandbox files must not survive restart')
        acceptance = json.loads(client.requests[4][1]['content'])
        require(acceptance['private_experiences'], 'Acceptance did not receive role experiences')
        for request in client.requests[:4]:
            require('private_experiences' not in json.loads(request[1]['content']),
                    'Private experience leaked to negotiation')
    runner.save_trace(log.path.parent / ('memory_stage_%s.md' % stage))
    print('stage=%s status=%s task=%s memories=%s' %
          (stage, turn.status, turn.task_id, [item.memory_id for item in memories]))
    return runner, client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', type=int, choices=(1, 2, 3))
    parser.add_argument('--db', type=Path)
    args = parser.parse_args()
    if args.stage is None and args.db is not None:
        parser.error('--db requires --stage')
    if args.stage is not None:
        if args.db is None:
            parser.error('--stage requires --db')
        run_stage(args.stage, SQLiteRunLog(args.db))
        return
    with TemporaryDirectory() as directory:
        db = Path(directory) / 'runs.sqlite3'
        for stage in (1, 2, 3):
            subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()),
                            '--stage', str(stage), '--db', str(db)], check=True)
    print('PASS: missing input, correction, process restart, input check and private experience')


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    main()
