"""Real Docker, separate-process clarification checkpoint acceptance."""
import argparse
from filelock import FileLock
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.human import HumanStateError, canonical


class FixtureArtifact:
    """Acceptance only: host fixture is never mounted into model workspaces.

    All fixture writers use this lock. B must supply its own atomic external
    precondition (e.g. expected Git ref); this is not a production file adapter.
    """
    def __init__(self, directory):
        self.path = directory / 'protected.txt'

    def prepare(self, role, target, content, execution):
        if target != 'protected.txt' or not isinstance(content, str):
            raise ValueError('Fixture target/content invalid')
        return {'sha256': hashlib.sha256(self.path.read_bytes()).hexdigest()}

    def execute(self, role, target, content, prepared, execution):
        with FileLock(self.path.with_suffix('.lock'), timeout=30):
            require(canonical(prepared) == canonical(self.prepare(role, target, content, execution)), 'Precondition changed')
            self.path.write_text(content, encoding='utf-8')
            with self.path.with_suffix('.writes').open('a', encoding='utf-8') as counts:
                counts.write('executed\n')
        return {'written': content}


class Client:
    def __init__(self, phase):
        tool = lambda op, content=None: dict(action='tool', operation=op, path='kept.txt', content=content)
        finish = lambda ctx: dict(action='finish', text='恢复后读取原有文件成功', evidence_ids=ctx['available_evidence_ids'])
        self.actions = iter(([dict(lead='analyst', plan='验证恢复')] * 2 +
                             [dict(lead='analyst', reason='验证恢复')] * 2 +
                             [dict(accept=True, reason='接单'), tool('create', 'preserved'),
                              dict(action='clarify', question='是否继续读取已保存文件？')])
                            if phase == 'start' else [tool('read'), finish])
        if phase == 'approve-start':
            self.actions = iter([dict(lead='analyst', plan='请求批准')] * 2 +
                                [dict(lead='analyst', reason='负责写入')] * 2 +
                                [dict(accept=True, reason='接单'),
                                 dict(action='critical', operation='fixture_overwrite', target='protected.txt', content='approved content')])
        elif phase in ('approve', 'reject', 'repeat'):
            self.actions = iter([finish])

    def complete(self, messages):
        action = next(self.actions)
        return json.dumps(action(json.loads(messages[1]['content'])) if callable(action) else action)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def verify_restore_race(directory, replace=False):
    """Delete only a fixture volume AFTER restore inspect, BEFORE first tool."""
    from multiagent.sandbox import ExecutionSession
    from unittest.mock import patch
    directory.mkdir()
    log = SQLiteRunLog(directory / 'runs.sqlite3')
    first = HumanOrchestrator(Client('start'), log)
    paused = first.run('保存文件，询问人类后读取同一个文件')
    require(paused.status == 'waiting', str(paused))
    request = first.store.pending()[0]['request_id']
    snapshot = json.loads(first.store.get(request)['checkpoint'])['workspace']
    original_restore = ExecutionSession.restore
    def race(snapshot, run_log, root_task_id):
        session = original_restore(snapshot, run_log, root_task_id)
        volume = session.volumes['analyst']
        removed = session._docker(['volume', 'rm', volume])
        require(removed.returncode == 0, removed.stderr)
        if replace:
            created = session._docker(['volume', 'create', volume])
            require(created.returncode == 0, created.stderr)
        return session
    resumed = HumanOrchestrator(Client('resume'), log)
    try:
        with patch.object(ExecutionSession, 'restore', side_effect=race):
            result = resumed.resume(request, 'answer', '继续')
        resumed.save_trace(directory / 'trace.md')
        (directory / 'result.json').write_text(json.dumps({'root': paused.task_id, 'status': result.status,
                                                          'same_root': result.task_id == paused.task_id}, indent=2), encoding='utf-8')
        require(result.status == 'failed', 'Lost workspace incorrectly completed: ' + str(result))
        require(not any(e['kind'] == 'finished' for e in resumed.events), 'Model continued after infrastructure loss')
        require(not any(e['kind'] == 'tool' and e['operation'] == 'read' for e in resumed.events),
                'Role code ran on replacement workspace')
        for volume in snapshot['volumes'].values():
            check = subprocess.run(['docker', 'volume', 'inspect', volume], capture_output=True)
            require(check.returncode != 0, 'Fixture volume not cleaned')
    finally:
        # Test-owned disposable volumes only, including failed baseline leftovers.
        ExecutionSession.discard(snapshot, log, paused.task_id)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--race-only', action='store_true')
    parser.add_argument('--phase', choices=['start', 'resume', 'approve-start', 'approve', 'reject', 'repeat', 'missing-reject', 'missing-timeout', 'missing-approve'])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / 'processes.jsonl').open('a', encoding='utf-8') as profile:
        profile.write(json.dumps({'pid': os.getpid(), 'phase': args.phase,
                                  'optimization': sys.flags.optimize, 'argv': sys.argv}) + '\n')
    if args.race_only:
        for replace in (False, True):
            verify_restore_race(args.output / ('replaced' if replace else 'deleted'), replace)
        print('PASS: restore-to-tool mount races')
        return 0
    if args.phase:
        log = SQLiteRunLog(args.output / 'runs.sqlite3')
        runner = HumanOrchestrator(Client(args.phase), log,
                                   adapters={'fixture_overwrite': FixtureArtifact(args.output)})
        if args.phase.startswith('missing-'):
            saved = json.loads((args.output / 'request.json').read_text(encoding='utf-8'))
            decision = args.phase[len('missing-'):]
            if decision == 'timeout':
                log.clock = lambda: datetime.now(timezone.utc) + timedelta(seconds=301)
            request = runner.store.get(saved['request'])
            volumes = json.loads(request['checkpoint'])['workspace']['volumes']
            turn = runner.resume(saved['request'], decision)
            expected = {'reject': 'rejected', 'timeout': 'timed_out', 'approve': 'failed'}[decision]
            require(turn.status == expected, str(turn))
            require(log.get(saved['root']).status == expected, 'Wrong root status')
            require(turn.task_id == saved['root'], 'Changed root')
            require(not runner.store.pending(), 'Still waiting')
            require((args.output / 'protected.txt').read_text(encoding='utf-8') == 'original', 'Unexpected write')
            require(not (args.output / 'protected.writes').exists(), 'Critical operation executed')
            for volume in volumes.values():
                result = subprocess.run(['docker', 'volume', 'inspect', volume], capture_output=True)
                require(result.returncode != 0, 'Owned volume leaked: ' + volume)
            require(not any(e['kind'] == 'cleanup_error' for e in runner.events), 'Cleanup error')
        elif args.phase in ('start', 'approve-start'):
            turn = runner.run('保存文件，询问人类后读取同一个文件')
            require(turn.status == 'waiting', str(turn))
            request = runner.store.pending()[0]['request_id']
            (args.output / 'request.json').write_text(json.dumps({'request': request, 'root': turn.task_id}), encoding='utf-8')
        elif args.phase in ('approve', 'reject', 'repeat'):
            saved = json.loads((args.output / 'request.json').read_text(encoding='utf-8'))
            artifact = args.output / 'protected.txt'
            if args.phase == 'repeat':
                try:
                    runner.resume(saved['request'], 'approve')
                except HumanStateError:
                    require(artifact.with_suffix('.writes').read_text(encoding='utf-8') == 'executed\n', 'Repeated execution')
                    print('PASS duplicate resume rejected')
                    return 0
                raise RuntimeError('Duplicate resume accepted')
            turn = runner.resume(saved['request'], args.phase)
            require(turn.status == ('succeeded' if args.phase == 'approve' else 'rejected'), str(turn))
            require(artifact.read_text(encoding='utf-8') == ('approved content' if args.phase == 'approve' else 'original'), 'Wrong artifact result')
        else:
            saved = json.loads((args.output / 'request.json').read_text(encoding='utf-8'))
            turn = runner.resume(saved['request'], 'answer', '继续')
            require(turn.status == 'succeeded', str(turn))
            require(turn.task_id == saved['root'], 'Changed root')
            tools = [e for e in runner.events if e['kind'] == 'tool']
            require([e['operation'] for e in tools] == ['create', 'read'], 'Replayed or missing tools')
            require(tools[-1]['stdout'] == 'preserved', 'Workspace contents lost')
            require(not runner.store.pending(), 'Request remains waiting')
        runner.save_trace(args.output / (args.phase + '.md'))
        print(args.phase, turn.status, turn.task_id)
    else:
        require(not (args.output / 'runs.sqlite3').exists(), 'Use a new output directory')
        for phase in ('start', 'resume'):
            result = subprocess.run([sys.executable, *(['-O'] if sys.flags.optimize else []), '-B', __file__, '--output', str(args.output), '--phase', phase],
                                    text=True, capture_output=True, encoding='utf-8')
            (args.output / (phase + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
            require(result.returncode == 0, result.stdout + result.stderr)
        for decision in ('approve', 'reject'):
            directory = args.output / decision
            directory.mkdir()
            artifact = directory / 'protected.txt'
            artifact.write_text('original', encoding='utf-8')
            for phase in ('approve-start', decision) + (('repeat',) if decision == 'approve' else ()):
                result = subprocess.run([sys.executable, *(['-O'] if sys.flags.optimize else []), '-B', __file__, '--output', str(directory), '--phase', phase],
                                        text=True, capture_output=True, encoding='utf-8')
                (directory / (phase + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
                require(result.returncode == 0, result.stdout + result.stderr)
                if phase == 'approve-start':
                    require(artifact.read_text(encoding='utf-8') == 'original', 'Executed before approval')
        for decision in ('reject', 'timeout', 'approve'):
            directory = args.output / ('missing-' + decision)
            directory.mkdir()
            (directory / 'protected.txt').write_text('original', encoding='utf-8')
            for phase in ('approve-start', 'missing-' + decision):
                result = subprocess.run([sys.executable, *(['-O'] if sys.flags.optimize else []), '-B', __file__, '--output', str(directory), '--phase', phase],
                                        text=True, capture_output=True, encoding='utf-8')
                (directory / (phase + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
                require(result.returncode == 0, result.stdout + result.stderr)
                if phase == 'approve-start':
                    saved = json.loads((directory / 'request.json').read_text(encoding='utf-8'))
                    store = HumanOrchestrator(None, SQLiteRunLog(directory / 'runs.sqlite3')).store
                    checkpoint = json.loads(store.get(saved['request'])['checkpoint'])
                    volume = next(iter(checkpoint['workspace']['volumes'].values()))
                    removed = subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True, text=True, encoding='utf-8')
                    require(removed.returncode == 0, removed.stderr)
                    (directory / 'removed_volume.txt').write_text(volume, encoding='utf-8')
        for replace in (False, True):
            verify_restore_race(args.output / ('race-replaced' if replace else 'race-deleted'), replace)
        print('PASS: process restart, Docker, approvals, partial loss and restore-to-tool races', args.output)
    return 0


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    raise SystemExit(main())
