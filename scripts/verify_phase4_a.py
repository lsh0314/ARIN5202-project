"""Reproducible A CLI regression: controlled model, real CLI and SQLite.

--docker uses real Docker workspaces and also runs the existing workspace
recovery acceptance. External writes are confined to newly created test files;
this is not live HKGAI or GitHub publication evidence.
"""
import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.verify_delegation import read_trace

DRIVER = ROOT / 'tests' / 'fixtures' / 'phase4_cli_driver.py'
GOAL = 'Original input marker: green. Delegate a review, clarify the label, then request approval to write protected.txt.'
EXPECTED = 'Reviewed marker: green; label: demo'
DELIVERY = 'Marker green independently reviewed.'
QUESTION = 'Which label should the reviewed artifact use?'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def retained_evidence(prefix='arin-phase4-'):
    """Only successful test-owned temporary evidence is removed."""
    directory = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield directory
    except BaseException:
        print('Failure evidence retained: ' + str(directory), file=sys.stderr)
        raise
    else:
        shutil.rmtree(directory)


def run_command(directory, label, command, *, stdin=None, timeout=180):
    (directory / (label + '.command.json')).write_text(json.dumps(
        {'argv': command, 'cwd': str(ROOT), 'timeout_seconds': timeout}, indent=2), encoding='utf-8')
    def save(stdout, stderr, status, code):
        def decoded(value):
            return value.decode('utf-8', errors='replace') if isinstance(value, bytes) else (value or '')
        (directory / (label + '.log')).write_text(decoded(stdout) + decoded(stderr), encoding='utf-8')
        (directory / (label + '.exit')).write_text(str(code) if code is not None else status.upper(), encoding='utf-8')
        (directory / (label + '.result.json')).write_text(json.dumps(
            {'status': status, 'returncode': code}, indent=2), encoding='utf-8')
    try:
        result = subprocess.run(command, input=stdin, encoding='utf-8', errors='replace',
                                capture_output=True, cwd=ROOT, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as exc:
        try:
            save(getattr(exc, 'stdout', ''), getattr(exc, 'stderr', '') or str(exc),
                 'timeout' if isinstance(exc, subprocess.TimeoutExpired) else 'launch_error', None)
        except OSError as save_error:
            exc.add_note('Could not save subprocess evidence: ' + str(save_error))
        raise
    save(result.stdout, result.stderr, 'exited', result.returncode)
    return result


def invoke(directory, label, phase, arguments=(), *, docker=False, stdin=None, expected=0):
    command = [sys.executable, *(['-O'] if sys.flags.optimize else []),
               str(DRIVER), '--output', str(directory), '--phase', phase]
    if docker:
        command.append('--docker')
    command += ['--', *arguments]
    result = run_command(directory, label, command, stdin=stdin)
    require(result.returncode == expected, '%s: expected exit %s, got %s; inspect %s' % (
        label, expected, result.returncode, directory))
    profiles = read_jsonl(directory / 'processes.jsonl')
    require(profiles[-1]['optimization'] == sys.flags.optimize, 'CLI child optimization differs')
    return result.stdout


def waiting(directory, kind):
    with closing(sqlite3.connect(directory / 'runs.sqlite3')) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT * FROM human_requests WHERE status='waiting'").fetchall()
    require(len(rows) == 1 and rows[0]['kind'] == kind, 'Unexpected pending request')
    return dict(rows[0])


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def validate_chat(directory):
    requests = read_jsonl(directory / 'chat-requests.jsonl')
    routes = [('analyst', 'private:analyst', 'PRIVATE_ALPHA'),
              ('analyst', 'group', 'GROUP_ONE'), ('reviewer', 'group', 'GROUP_ONE'),
              ('analyst', 'group', 'GROUP_TWO'), ('reviewer', 'group', 'GROUP_TWO'),
              ('reviewer', 'private:reviewer', 'PRIVATE_BETA')]
    require(len(requests) == len(routes), 'Private/group routing count changed')
    history = [{'role': 'user', 'content': 'GROUP_ONE'}] + [
        {'role': 'user', 'content': '[Group reply from %s]\nControlled reply to: GROUP_ONE' % role}
        for role in ('analyst', 'reviewer')]
    for index, (request, (role, room, message)) in enumerate(zip(requests, routes)):
        require(request[0]['role'] == 'system' and
                'Your role ID is %s.' % role in request[0]['content'] and
                'Your channel is %s.' % room in request[0]['content'], 'Chat role/channel mismatch')
        expected = (history if index in (3, 4) else []) + [{'role': 'user', 'content': message}]
        require(request[1:] == expected, 'Chat current message/history/isolation mismatch')
    output = (directory / 'chat.log').read_text(encoding='utf-8')
    actual_roles = re.findall(r'^\[(analyst|reviewer) \| succeeded \| subtask [^\]]+\]', output, re.M)
    require(actual_roles == [role for role, _, _ in routes], 'CLI displayed wrong chat recipient')
    rooms = re.findall(r'^Task \S+ \| (\S+) \| succeeded$', output, re.M)
    require(rooms == ['private:analyst', 'group', 'group', 'private:reviewer'], 'CLI displayed wrong channel')


def chat_case(directory):
    directory.mkdir()
    invoke(directory, 'chat', 'chat', stdin='/dm analyst PRIVATE_ALPHA\n/group GROUP_ONE\n/group GROUP_TWO\n/dm reviewer PRIVATE_BETA\n/quit\n')
    validate_chat(directory)
    return {'status': 'passed', 'model_calls': 6}


def snapshot(directory, root):
    with closing(sqlite3.connect(directory / 'runs.sqlite3')) as connection:
        connection.row_factory = sqlite3.Row
        tasks = [dict(r) for r in connection.execute('SELECT * FROM task_runs ORDER BY task_id')]
        requests = [dict(r) for r in connection.execute('SELECT * FROM human_requests ORDER BY created_at')]
    return {'tasks': tasks, 'requests': requests,
            'events': read_trace(directory / 'traces' / (root + '.md')),
            'artifact': (directory / 'protected.txt').read_text(encoding='utf-8'),
            'writes': ((directory / 'protected.writes').read_text(encoding='utf-8')
                       if (directory / 'protected.writes').exists() else '')}


def validate_task(directory, root, decision=None):
    """Independent oracle for this fixed CLI scenario, not a semantic grader."""
    from multiagent.human import digest
    state = snapshot(directory, root)
    events, requests = state['events'], state['requests']
    tasks = {row['task_id']: row for row in state['tasks']}
    def event(kind, task=None, **fields):
        found = [(i, e) for i, e in enumerate(events) if e['kind'] == kind
                 and (task is None or e['task_id'] == task)]
        require(len(found) == 1, 'Expected one %s for %s' % (kind, task))
        index, item = found[0]
        require(all(item.get(k) == v for k, v in fields.items()), 'Event binding mismatch: ' + kind)
        return index, item
    _, delegated = event('delegated', role='analyst', recipient='reviewer')
    parent, child = delegated['task_id'], delegated['child_task_id']
    require(len({root, parent, child}) == 3, 'Task IDs are not distinct')
    status = ('succeeded' if decision == 'approve' else 'rejected') if decision else 'waiting'
    expected_tasks = [(root, 'root', 'orchestrator', None, status),
                      (parent, 'role', 'analyst', root, status),
                      (child, 'role', 'reviewer', parent, 'succeeded')]
    for task, kind, owner, ancestor, terminal in expected_tasks:
        row = tasks.get(task, {})
        require((row.get('kind'), row.get('owner'), row.get('parent_task_id'), row.get('status')) ==
                (kind, owner, ancestor, terminal), 'Task tree/type/owner/status mismatch: ' + task)
        require(bool(row.get('ended_at')) == (terminal != 'waiting'), 'Task terminal timestamp mismatch')
    event('started', root, role='orchestrator', goal=GOAL)
    indices = [event('accepted', parent, role='analyst', parent_task_id=root, recipient='human')[0],
               event('delegated', parent)[0],
               event('accepted', child, role='reviewer', parent_task_id=parent, recipient='analyst')[0],
               event('finished', child, role='reviewer', recipient='analyst', text=DELIVERY, evidence={})[0],
               event('delivered', child, role='reviewer', recipient='analyst', text=DELIVERY, evidence={})[0]]
    require(indices == sorted(set(indices)), 'Accept/delegate/finish/deliver order mismatch')
    require(len([e for e in events if e['kind'] == 'accepted']) == 2, 'Unexpected acceptance events')
    expected_delivery = {'delegated_task': child, 'sender': 'reviewer', 'text': DELIVERY, 'evidence': {}}
    # Both the parent's next action and the fresh answer process must actually
    # receive the same child delivery; a final artifact alone cannot prove this.
    contexts = [json.loads(messages[1]['content']) for messages in read_jsonl(directory / 'start-requests.jsonl')]
    parent_after = contexts[-1]
    check_contexts = [parent_after]
    if (directory / 'answer-requests.jsonl').exists():
        check_contexts += [json.loads(m[1]['content']) for m in read_jsonl(directory / 'answer-requests.jsonl')]
    for context in check_contexts:
        require(context['task_id'] == parent and context['deliver_to'] == 'human', 'Parent request misrouted')
        deliveries = [h for h in context['history'] if 'delegated_task' in h]
        require(deliveries == [expected_delivery], 'Parent did not receive exact child delivery')
    require(len(requests) in (1, 2) and [r['kind'] for r in requests] == ['clarify', 'approve'][:len(requests)],
            'Unexpected human request chain')
    if decision:
        require(len(requests) == 2, 'Missing approval request')
    for n, row in enumerate(requests):
        require((row['root_id'], row['task_id'], row['role']) == (root, parent, 'analyst'),
                'Human request task/role mismatch')
        payload = json.loads(row['payload'])
        binding = {k: row[k] for k in ('root_id', 'task_id', 'role', 'kind')}
        binding['payload'] = payload
        require(digest(binding) == row['binding'] and digest(json.loads(row['checkpoint'])) == row['checkpoint_digest'],
                'Invalid request/checkpoint binding')
        if n == 1:
            require(payload['action'] == dict(action='critical', operation='fixture_overwrite',
                    target='protected.txt', content=EXPECTED), 'Wrong approval operation/target/content')
        else:
            require(payload == {'question': QUESTION}, 'Clarification question differs from fixture')
            checkpoint = json.loads(row['checkpoint'])
            frame = checkpoint['frames'][-1]
            require(checkpoint['root_id'] == root and frame['task_id'] == parent and
                    frame['role'] == 'analyst' and frame['pending'] == payload and
                    checkpoint['waiting'] == dict(kind='clarify', payload=payload, request_id=row['request_id']),
                    'Clarification question/checkpoint mismatch')
            require(parent_after['human_answers'] == [], 'Clarification answered before pause')
            for context in check_contexts[1:]:
                require(context['human_answers'] == [{'question': QUESTION, 'answer': 'demo'}] and
                        [x for x in context['history'] if 'human_clarification' in x] ==
                        [{'human_clarification': 'demo', 'request_id': row['request_id']}],
                        'Clarification question/answer in resumed model request mismatch')
        wait_index, _ = event_by_request(events, 'human_waiting', row['request_id'], parent,
                                        kind_requested=row['kind'])
        require(wait_index > indices[-1], 'Human wait preceded delivery')
        completed = n == 0 and len(requests) == 2 or decision is not None
        expected_status = ('rejected' if n == 1 and decision == 'reject' else 'completed') if completed else 'waiting'
        require(row['status'] == expected_status, 'Human request status mismatch')
        if completed:
            answer = 'answer' if n == 0 else decision
            require(json.loads(row['response']) == {'decision': answer, 'answer': 'demo' if n == 0 else None},
                    'Human response mismatch')
            response_index, _ = event_by_request(events, 'human_response', row['request_id'], parent, decision=answer)
            require(wait_index < response_index, 'Response preceded wait')
            if n == 0 and len(requests) == 2:
                next_wait, _ = event_by_request(events, 'human_waiting', requests[1]['request_id'], parent)
                require(response_index < next_wait, 'Approval preceded clarification answer')
        else:
            require(row['response'] is None, 'Waiting request already has a response')
    critical = [e for e in events if e['kind'] == 'critical_executed']
    expected_ids = {root, parent, child}
    if decision == 'approve':
        require(len(critical) == 1, 'Expected one critical execution')
        execution = critical[0]
        require(execution['task_id'] == parent and execution['role'] == 'analyst'
                and execution['request_id'] == requests[1]['request_id']
                and execution['payload'] == json.loads(requests[1]['payload'])
                and execution['result'] == {'written': EXPECTED}, 'Critical receipt binding mismatch')
        tool_id = execution['result_id']; expected_ids.add(tool_id)
        tool = tasks.get(tool_id, {})
        require((tool.get('kind'), tool.get('owner'), tool.get('parent_task_id'), tool.get('status')) ==
                ('tool', 'analyst', parent, 'succeeded') and tool.get('ended_at'), 'Critical tool record mismatch')
        response_index, _ = event_by_request(events, 'human_response', requests[1]['request_id'], parent)
        finish_index, _ = event('finished', parent, role='analyst', recipient='human', text=EXPECTED)
        require(response_index < events.index(execution) < finish_index, 'Critical execution/final delivery order mismatch')
    else:
        require(not critical and not any(e['kind'] == 'finished' and e['task_id'] == parent for e in events),
                'Unapproved task executed or finished')
    # The protocol emits role finished events on success, not a synthetic root
    # succeeded event. Compare the complete terminal sequence, including events
    # with wrong IDs/identities, so missing and contradictory evidence cannot hide.
    terminal_kinds = {'finished', 'failed', 'rejected', 'timed_out', 'succeeded'}
    terminals = [(i, e) for i, e in enumerate(events) if e['kind'] in terminal_kinds]
    expected_terminals = [('finished', child, 'reviewer')]
    if decision == 'approve':
        expected_terminals.append(('finished', parent, 'analyst'))
    elif decision == 'reject':
        expected_terminals.append(('rejected', root, 'orchestrator'))
    require([(e['kind'], e['task_id'], e['role']) for _, e in terminals] == expected_terminals,
            'Terminal trace missing, duplicate, contradictory or misbound')
    if decision:
        response_index, _ = event_by_request(events, 'human_response', requests[1]['request_id'], parent)
        require(terminals[-1][0] > response_index and terminals[-1][0] == len(events) - 1,
                'Terminal trace order mismatch')
    require(set(tasks) == expected_ids, 'Unexpected/orphan task records')
    if decision:
        require(all(t['status'] not in ('running', 'waiting') for t in tasks.values()), 'Nonterminal tasks left behind')
    require(state['artifact'] == (EXPECTED if decision == 'approve' else 'original') and
            state['writes'] == ('executed\n' if decision == 'approve' else ''), 'Artifact or write count mismatch')
    return state


def event_by_request(events, kind, request, task, **fields):
    matches = [(i, e) for i, e in enumerate(events) if e['kind'] == kind and e.get('request_id') == request]
    require(len(matches) == 1, 'Missing/duplicate request event: ' + kind)
    index, item = matches[0]
    require(item['task_id'] == task and item['role'] == 'analyst' and
            all(item.get(k) == v for k, v in fields.items()), 'Request event binding mismatch')
    return index, item


def task_case(directory, decision, docker):
    directory.mkdir()
    artifact = directory / 'protected.txt'
    artifact.write_text('original', encoding='utf-8')
    invoke(directory, 'start', 'start', ['--task', GOAL], docker=docker, expected=2)
    clarification = waiting(directory, 'clarify')
    root = clarification['root_id']
    validate_task(directory, root)
    pending = invoke(directory, 'pending', 'none', ['--pending'], docker=docker)
    require(clarification['request_id'] in pending, 'Restart cannot list pending request')
    invoke(directory, 'answer', 'answer', ['--answer', clarification['request_id'], '--response', 'demo'],
           docker=docker, expected=2)
    approval = waiting(directory, 'approve')
    validate_task(directory, root)
    require(approval['root_id'] == root, 'Root changed across restart')
    payload = json.loads(approval['payload'])
    require(payload['action']['target'] == 'protected.txt' and payload['action']['content'] == EXPECTED,
            'Preview does not bind the intended target and full content')
    require(artifact.read_text(encoding='utf-8') == 'original' and not artifact.with_suffix('.writes').exists(),
            'Write occurred before approval')
    invoke(directory, decision, 'finish' if decision == 'approve' else 'none',
           ['--' + decision, approval['request_id']], docker=docker, expected=0 if decision == 'approve' else 1)
    expected_status = 'succeeded' if decision == 'approve' else 'rejected'
    before = validate_task(directory, root, decision)
    # Both terminal decisions must prevent replay, including approve after reject.
    invoke(directory, 'replay', 'none', ['--approve', approval['request_id']], docker=docker, expected=1)
    after = validate_task(directory, root, decision)
    require(before == after, 'Replay changed database, requests, trace or artifact')
    (directory / 'replay-check.json').write_text(json.dumps({'unchanged': True,
        'checked': ['tasks', 'requests', 'events', 'artifact', 'writes']}, indent=2), encoding='utf-8')
    require(not (directory / 'none-requests.jsonl').exists(), 'Reject/list/replay invoked model')
    return {'status': 'passed', 'root': root, 'terminal': expected_status, 'writes': int(decision == 'approve')}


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
            result = run_command(output, 'docker-recovery', [sys.executable, *(['-O'] if sys.flags.optimize else []),
                    str(ROOT / 'scripts/verify_human.py'),
                    '--output', str(output / 'docker-recovery')], timeout=300)
            require(result.returncode == 0, 'Existing real Docker recovery acceptance failed')
            profiles = [row for path in (output / 'docker-recovery').rglob('processes.jsonl') for row in read_jsonl(path)]
            require(len(profiles) == 14 and all(row['optimization'] == sys.flags.optimize for row in profiles),
                    'Docker recovery host subprocess optimization coverage differs')
            report['cases']['docker_recovery'] = {'status': 'passed'}
        report['status'] = 'passed'
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        try:
            (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        except OSError as save_error:
            exc.add_note('Could not save failure report: ' + str(save_error))
        raise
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
