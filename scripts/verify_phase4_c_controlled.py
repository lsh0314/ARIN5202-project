"""Reproduce the phase-four C comparison with scripted responses and real Docker."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.evaluation import load_batch
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runtime import configure_utf8_stdio
from scripts.verify_phase4_c import compare


CALC = (
    'from pathlib import Path\nimport json\n'
    'values = [int(x) for x in Path("input.txt").read_text().split()]\n'
    'print(json.dumps({"total": sum(values), "average": sum(values) / len(values)}))\n'
)
TEST = (
    'from pathlib import Path\nimport json\nimport subprocess\nimport sys\n'
    'path = Path("input.txt")\n'
    'original = path.read_text()\n'
    'def check(total, average):\n'
    '    output = subprocess.run([sys.executable, "-B", "calc.py"], '
    'check=True, capture_output=True, text=True).stdout\n'
    '    result = json.loads(output)\n'
    '    if result.get("total") != total or result.get("average") != average:\n'
    '        raise AssertionError("incorrect calculation output")\n'
    'try:\n'
    '    check(15, 5)\n'
    '    path.write_text("1 2 3")\n'
    '    check(6, 2)\n'
    'finally:\n'
    '    path.write_text(original)\n'
)


class ControlledClient:
    def __init__(self):
        def tool(operation, path, content=None):
            return dict(action='tool', operation=operation, path=path, content=content)

        self.actions = iter(
            [{'lead': 'analyst', 'plan': '检查输入并计算'}] * 2 +
            [{'lead': 'analyst', 'reason': '按目标完成'}] * 2 +
            [{'accept': True, 'reason': '检查当前输入'},
             tool('read', 'input.txt'), tool('create', 'input.txt', '4 5 6'),
             tool('create', 'calc.py', CALC), tool('create', 'test_calc.py', TEST),
             tool('test', 'test_calc.py'), tool('run', 'calc.py'), None])

    def complete(self, messages):
        action = next(self.actions)
        if action is None:
            context = json.loads(messages[1]['content'])
            action = dict(action='finish', text='total=15; average=5',
                          evidence_ids=context['available_evidence_ids'])
        return json.dumps(action, ensure_ascii=False)


def main(argv=None):
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    cases = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'phase4_c_memory_case.json'

    def runner(_label, case, log):
        return HumanOrchestrator(ControlledClient(), log,
                                 verification_policy=case.verification_policy)

    reports, code = compare(load_batch(cases), args.snapshot, args.output, object,
                            runner_factory=runner)
    if code != 0:
        print('Controlled comparison failed; evidence retained in %s' % args.output, file=sys.stderr)
        return code
    expected_tools = [('read', 'failed'), ('create', 'succeeded'), ('create', 'succeeded'),
                      ('create', 'succeeded'), ('test', 'succeeded'), ('run', 'succeeded')]
    for label, report in reports.items():
        actions = json.loads((args.output / label / 'new_input_comparison.actions.json')
                             .read_text(encoding='utf-8'))
        memories = [item['memory_ids'] for item in actions if item['kind'] == 'memory_retrieved']
        tools = [(item['operation'], item['status']) for item in actions if item['kind'] == 'tool']
        if (len(memories) != 1 or bool(memories[0]) != (label == 'retained')
                or tools != expected_tools or not report['cases'][0]['succeeded']):
            raise ValueError('Controlled comparison evidence did not match: ' + label)
        print(label, json.dumps(report['summary'], ensure_ascii=False))
    print('PASS: real Docker and controlled responses; NOT HKGAI performance evidence')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print('%s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        raise SystemExit(1) from None
