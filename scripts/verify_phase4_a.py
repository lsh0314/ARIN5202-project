"""Reproducible A CLI regression: controlled model, real CLI and SQLite.

--docker uses real Docker workspaces and also runs the existing workspace
recovery acceptance. External writes are confined to newly created test files;
this is not live HKGAI or GitHub publication evidence.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.verify_delegation import read_trace

DRIVER = ROOT / 'tests' / 'fixtures' / 'phase4_cli_driver.py'
GOAL = 'Original input marker: green. Delegate a review, clarify the label, then request approval to write protected.txt.'
EXPECTED = 'Reviewed marker: green; label: demo'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def invoke(directory, label, phase, arguments=(), *, docker=False, stdin=None, expected=0):
    command = [sys.executable, *(['-O'] if sys.flags.optimize else []),
               str(DRIVER), '--output', str(directory), '--phase', phase]
    if docker:
        command.append('--docker')
    command += ['--', *arguments]
    result = subprocess.run(command, input=stdin, encoding='utf-8', errors='replace',
                            capture_output=True, cwd=ROOT, timeout=180)
    (directory / (label + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
    (directory / (label + '.exit')).write_text(str(result.returncode) + '\n', encoding='utf-8')
    require(result.returncode == expected, '%s: expected exit %s, got %s; inspect %s' % (
        label, expected, result.returncode, directory))
    return result.stdout


def waiting(directory, kind):
    with sqlite3.connect(directory / 'runs.sqlite3') as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT * FROM human_requests WHERE status='waiting'").fetchall()
    require(len(rows) == 1 and rows[0]['kind'] == kind, 'Unexpected pending request')
    return dict(rows[0])


def chat_case(directory):
    directory.mkdir()
    invoke(directory, 'chat', 'chat', stdin='/dm analyst PRIVATE_ALPHA\n/group GROUP_ONE\n/group GROUP_TWO\n/dm reviewer PRIVATE_BETA\n/quit\n')
    requests = [json.loads(line) for line in (directory / 'chat-requests.jsonl').read_text(encoding='utf-8').splitlines()]
    require(len(requests) == 6, 'Private/group routing count changed')
    for request in requests[1:]:
        require('PRIVATE_ALPHA' not in json.dumps(request), 'Private analyst input leaked')
    require('GROUP_ONE' not in json.dumps(requests[-1]), 'Group history leaked to private room')
    require(requests[1][1:] == requests[2][1:], 'Same-turn group context differs')
    for request in requests[3:5]:
        require('GROUP_ONE' in json.dumps(request) and 'GROUP_TWO' in json.dumps(request),
                'Group history was not retained')
    return {'status': 'passed', 'model_calls': len(requests)}


def task_case(directory, decision, docker):
    directory.mkdir()
    artifact = directory / 'protected.txt'
    artifact.write_text('original', encoding='utf-8')
    invoke(directory, 'start', 'start', ['--task', GOAL], docker=docker, expected=2)
    clarification = waiting(directory, 'clarify')
    root = clarification['root_id']
    pending = invoke(directory, 'pending', 'none', ['--pending'], docker=docker)
    require(clarification['request_id'] in pending, 'Restart cannot list pending request')
    invoke(directory, 'answer', 'answer', ['--answer', clarification['request_id'], '--response', 'demo'],
           docker=docker, expected=2)
    approval = waiting(directory, 'approve')
    require(approval['root_id'] == root, 'Root changed across restart')
    payload = json.loads(approval['payload'])
    require(payload['action']['target'] == 'protected.txt' and payload['action']['content'] == EXPECTED,
            'Preview does not bind the intended target and full content')
    require(artifact.read_text(encoding='utf-8') == 'original' and not artifact.with_suffix('.writes').exists(),
            'Write occurred before approval')
    invoke(directory, decision, 'finish' if decision == 'approve' else 'none',
           ['--' + decision, approval['request_id']], docker=docker, expected=0 if decision == 'approve' else 1)
    with sqlite3.connect(directory / 'runs.sqlite3') as connection:
        status = connection.execute('SELECT status FROM task_runs WHERE task_id=?', (root,)).fetchone()[0]
        pending_count = connection.execute("SELECT count(*) FROM human_requests WHERE status='waiting'").fetchone()[0]
    expected_status = 'succeeded' if decision == 'approve' else 'rejected'
    require(status == expected_status and pending_count == 0, 'Terminal status/request state differs')
    writes = artifact.with_suffix('.writes')
    require(artifact.read_text(encoding='utf-8') == (EXPECTED if decision == 'approve' else 'original'),
            'Incorrect external artifact')
    require((writes.read_text(encoding='utf-8') if writes.exists() else '') ==
            ('executed\n' if decision == 'approve' else ''), 'Critical write count differs')
    events = read_trace(directory / 'traces' / (root + '.md'))
    kinds = [event['kind'] for event in events]
    require(all(k in kinds for k in ('delegated', 'delivered', 'human_waiting', 'human_response')),
            'Trace lost delegation or human events')
    require(kinds.index('delegated') < kinds.index('delivered') < kinds.index('human_waiting'),
            'Delegation/wait order differs')
    require(kinds.count('critical_executed') == (1 if decision == 'approve' else 0),
            'Trace does not match actual writes')
    # Both terminal decisions must prevent replay, including approve after reject.
    invoke(directory, 'replay', 'none', ['--approve', approval['request_id']], docker=docker, expected=1)
    require((writes.read_text(encoding='utf-8') if writes.exists() else '') ==
            ('executed\n' if decision == 'approve' else ''), 'Replay changed external artifact')
    require(not (directory / 'none-requests.jsonl').exists(), 'Reject/list/replay invoked model')
    return {'status': 'passed', 'root': root, 'terminal': status, 'writes': int(decision == 'approve')}


def run_suite(output, docker=False):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = {'mode': 'controlled_model_real_cli', 'docker': docker, 'live_hkgai': False,
              'python': sys.version.split()[0], 'optimization': sys.flags.optimize,
              'github_write': False, 'cases': {}}
    try:
        report['cases']['chat'] = chat_case(output / 'chat')
        for decision in ('approve', 'reject'):
            report['cases'][decision] = task_case(output / decision, decision, docker)
        if docker:
            with (output / 'docker-recovery.log').open('w', encoding='utf-8') as log:
                result = subprocess.run([sys.executable, *(['-O'] if sys.flags.optimize else []),
                    str(ROOT / 'scripts/verify_human.py'),
                    '--output', str(output / 'docker-recovery')], stdout=log, stderr=subprocess.STDOUT,
                    cwd=ROOT, timeout=300)
            require(result.returncode == 0, 'Existing real Docker recovery acceptance failed')
            report['cases']['docker_recovery'] = {'status': 'passed'}
        report['status'] = 'passed'
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        raise
    finally:
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--docker', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = run_suite(args.output, args.docker)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print('FAIL:', exc, file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
