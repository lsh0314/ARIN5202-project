"""Reproduce phase-three C metrics with real Docker or explicit HKGAI calls."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from multiagent.evaluation import evaluate_batch, evaluate_file
from multiagent.hkgai import HKGAIClient, ModelError, load_env
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.runtime import configure_utf8_stdio
from scripts.verify_phase2 import JOINT_GOAL, JointClient


class WrongFinalClient(JointClient):
    def complete(self, messages):
        response = json.loads(super().complete(messages))
        context = json.loads(messages[1]['content'])
        if response.get('action') == 'finish' and context.get('deliver_to') == 'human':
            response['text'] = 'This deliberately wrong final answer must fail independent scoring.'
        return json.dumps(response, ensure_ascii=False)


def controlled_docker(output):
    log = SQLiteRunLog(output / 'runs.sqlite3')
    expected = {
        'expected_answer_contains': ['合计45人', '平均15人', '声称48人错误'],
        'role_expectations': {
            'reviewer': {'expected_answer_contains': ['合计45', '平均15']},
        },
    }
    batch = {'version': 1, 'cases': [
        {'id': 'correct', 'goal': JOINT_GOAL, **expected},
        {'id': 'wrong_final', 'goal': JOINT_GOAL, **expected},
    ]}
    (output / 'cases.json').write_text(
        json.dumps(batch, ensure_ascii=False, indent=2), encoding='utf-8')
    metadata = {'run_db': str(log.path.resolve()), 'engine': 'langgraph-human',
                'validation_mode': 'real_docker_controlled_model_not_live_api'}

    def factory(case):
        client = JointClient() if case.id == 'correct' else WrongFinalClient()
        return HumanOrchestrator(client, log)

    def save_case(result, runner, partial):
        (output / 'report.json').write_text(
            json.dumps({**partial, **metadata}, ensure_ascii=False, indent=2), encoding='utf-8')
        runner.save_trace(output / (result['id'] + '.md'))

    report = {**evaluate_batch(batch, log, factory, save_case), **metadata}
    (output / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    if report['summary']['root_tasks'] != {
            'succeeded': 1, 'total': 2, 'completion_rate': 0.5}:
        raise AssertionError('Expected independent root scoring of 1/2 = 50%')
    roles = report['summary']['role_tasks']
    if (roles['succeeded'], roles['total'], roles['completion_rate']) != (3, 4, 0.75):
        raise AssertionError('Expected independent role scoring of 3/4 = 75%')
    if report['summary']['role_process_succeeded'] != 4:
        raise AssertionError('The wrong answer must fail despite succeeded process status')
    if report['summary']['tool_tasks_excluded'] != 26:
        raise AssertionError('Expected 26 actual Docker tool calls outside the role denominator')
    for result in report['cases']:
        record = log.get(result['task_id'])
        if record.duration_seconds != result['duration_seconds'] or not result['duration_final']:
            raise AssertionError('Report must match persisted terminal duration')
    print('PASS: real Docker, roots 50%, roles 75%, wrong final rejected, timings persisted')
    print('Controlled model responses are not HKGAI autonomy evidence.')


def main(argv=None):
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True,
                        help='New evidence directory; existing directories are never overwritten')
    parser.add_argument('--live', action='store_true', help='Use real HKGAI, consumes course quota')
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error('Choose an unused output directory; keep previous failures')
    if args.live:
        load_env()
        client = HKGAIClient()
        args.output.mkdir(parents=True)
        os.environ['ARIN5202_RUN_DB'] = str(args.output / 'runs.sqlite3')
        cases = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'evaluation_live.json'
        return evaluate_file(cases, args.output / 'report.json', client, timeout=3600)
    args.output.mkdir(parents=True)
    controlled_docker(args.output)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except ModelError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
