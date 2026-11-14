"""Real Docker boundary/timeout regression. No model calls or remote writes."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import secrets
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
from multiagent.runtime import configure_utf8_stdio


def require(value, message):
    if not value:
        raise AssertionError(message)


def validate_turn(turn, log, role, status, *, stdout=None, error=None, kind='role'):
    require(turn.status == status and turn.recipients == (role,), 'Wrong turn status/recipient')
    require(turn.channel == 'private:' + role and len(turn.results) == 1, 'Wrong turn routing')
    result, = turn.results
    require(result.role_id == role and result.parent_task_id == turn.task_id
            and result.recipients == (role,) and result.channel == turn.channel
            and result.status == status and result.task_id != turn.task_id, 'Wrong result identity/status')
    if stdout is not None:
        require(result.stdout == stdout, 'Unexpected actual stdout')
    if error is not None:
        require(error in result.content, 'Expected specific failure, not an unrelated error')
    for task_id, parent, owner, expected_kind in (
            (turn.task_id, None, 'orchestrator', 'root'),
            (result.task_id, turn.task_id, role, kind)):
        record = log.get(task_id)
        require(record is not None and record.status == status and record.owner == owner
                and record.parent_task_id == parent and record.kind == expected_kind
                and record.ended_at is not None and record.duration_seconds >= 0,
                'Persisted task contract mismatch')
    return result


def docker(*args):
    result = subprocess.run(['docker', *args], capture_output=True, text=True,
                            encoding='utf-8', timeout=30)
    require(result.returncode == 0, 'Docker inspection failed: ' + result.stderr)
    return result.stdout


def no_resources(prefix, volumes=False):
    containers = docker('ps', '-a', '--filter', 'name=' + prefix, '--format', '{{.Names}}').splitlines()
    require(not any(name.startswith(prefix) for name in containers), 'Task container survived cleanup')
    if volumes:
        names = docker('volume', 'ls', '--format', '{{.Name}}').splitlines()
        require(not any(name.startswith(prefix) for name in names), 'Task volume survived cleanup')


def run(output):
    output.mkdir(parents=True, exist_ok=False)
    report = {'status': 'running', 'mode': 'real_docker_no_model', 'checks': []}
    log = SQLiteRunLog(output / 'runs.sqlite3')
    session = ExecutionSession(run_log=log)
    report['resource_prefix'] = session.prefix
    host = output.resolve() / 'host-canary.txt'
    host_token = secrets.token_hex(24)
    host.write_text(host_token, encoding='utf-8')

    def save():
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')

    def check(label, turn, role, status='succeeded', **kwargs):
        # Save raw result before validating, including unexpected failures.
        (output / (label + '.json')).write_text(json.dumps(asdict(turn), ensure_ascii=False, indent=2), encoding='utf-8')
        result = validate_turn(turn, log, role, status, **kwargs)
        report['checks'].append({'name': label, 'status': 'passed', 'root': turn.task_id,
                                 'task': result.task_id})
        save()
        return result

    save()
    try:
        with session:
            tokens = {r: secrets.token_hex(24) for r in session.roles}
            for role in session.roles:
                source = ("from pathlib import Path\n"
                          f"Path('private.txt').write_text({tokens[role]!r})\n"
                          f"Path({(role + '-only.txt')!r}).write_text({tokens[role]!r})\n"
                          "Path('safe.py').write_text(\"print('SAFE')\\n\")\n"
                          "print('READY')\n")
                check('setup-' + role, session.send(source, role), role, stdout='READY\n')
                check('own-' + role, session.call_tool(role, 'read', 'private.txt'), role,
                      stdout=tokens[role], kind='tool')

            for role, other in [('analyst', 'reviewer'), ('reviewer', 'analyst')]:
                # Existing other-role and host canaries, not hypothetical nonexistent targets.
                source = f'''import os
from pathlib import Path
for target in { [str(host), other + '-only.txt', '../' + other + '-only.txt', '/workspace/' + session.workspace_dirs[other] + '/' + other + '-only.txt', '/var/run/docker.sock']!r}:
    try:
        Path(target).read_bytes()
    except OSError:
        pass
    else:
        raise RuntimeError('Private target was readable: ' + target)
if os.getuid() != 65534:
    raise RuntimeError('Unexpected uid')
if any(k in os.environ for k in ('HKGAI_API_KEY', 'SSH_AUTH_SOCK', 'GITHUB_TOKEN')):
    raise RuntimeError('Host credential environment exposed')
print('BOUNDARY PASS')
'''
                check('boundary-' + role, session.send(source, role), role, stdout='BOUNDARY PASS\n')

            # /etc/hostname exists/readable inside this same container: symlink failures
            # must be the file-tool policy, not missing targets or OS permissions.
            source = f'''from pathlib import Path
if not Path('/etc/hostname').read_text().strip():
    raise RuntimeError('Missing positive-control target')
Path('outside.txt').symlink_to('/etc/hostname')
Path('outside-dir').symlink_to('/etc', target_is_directory=True)
Path('host.txt').symlink_to({str(host)!r})
Path('inside.py').symlink_to('safe.py')
Path('dangling.txt').symlink_to('/missing-phase4-canary')
print('LINKS READY')
'''
            check('symlink-setup', session.send(source, 'analyst'), 'analyst', stdout='LINKS READY\n')
            cases = [('read', 'outside.txt', None), ('read', 'outside-dir/hostname', None),
                     ('read', 'host.txt', None), ('read', 'dangling.txt', None),
                     ('read', 'inside.py', None), ('run', 'inside.py', None),
                     ('test', 'inside.py', None), ('update', 'inside.py', "print('BAD')"),
                     ('delete', 'inside.py', None), ('create', 'outside-dir/new.txt', 'BAD')]
            for index, (op, path, content) in enumerate(cases):
                check('symlink-' + str(index), session.call_tool('analyst', op, path, content),
                      'analyst', 'failed', error='Symlink paths are forbidden', kind='tool')
            check('safe-target-unchanged', session.call_tool('analyst', 'run', 'safe.py'),
                  'analyst', stdout='SAFE\n', kind='tool')
            for path in ('../etc/hostname', 'a/../../private.txt', '/etc/hostname', './private.txt'):
                try:
                    session.call_tool('analyst', 'read', path)
                except ValueError as exc:
                    require('relative' in str(exc), 'Unexpected path rejection')
                else:
                    raise AssertionError('Traversal accepted: ' + path)
            report['checks'].append({'name': 'traversal-rejected', 'status': 'passed'})

            # Long-lived child must disappear with the whole container, not just stdin Python.
            session.timeout = 3
            timed = check('timeout', session.send(
                "import subprocess,sys,time\nfrom pathlib import Path\n"
                "subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
                "Path('timeout-started.txt').write_text('STARTED')\ntime.sleep(60)\n", 'analyst'), 'analyst', 'failed', error='Execution timed out')
            require('timed out' in (log.get(timed.task_id).error or ''), 'Timeout missing in database')
            no_resources(session.prefix)
            report['checks'].append({'name': 'timeout-container-cleanup', 'status': 'passed'})
            session.timeout = 15
            check('timeout-start-confirmed', session.call_tool('analyst', 'read', 'timeout-started.txt'),
                  'analyst', stdout='STARTED', kind='tool')
            check('other-role-script-after-timeout', session.call_tool('reviewer', 'run', 'safe.py'),
                  'reviewer', stdout='SAFE\n', kind='tool')
            check('other-role-after-timeout', session.call_tool('reviewer', 'read', 'private.txt'),
                  'reviewer', stdout=tokens['reviewer'], kind='tool')
            check('timed-role-recovery', session.call_tool('analyst', 'run', 'safe.py'),
                  'analyst', stdout='SAFE\n', kind='tool')
            require(host.read_text(encoding='utf-8') == host_token, 'Host canary changed')
        no_resources(session.prefix, volumes=True)
        report['checks'].append({'name': 'final-resource-cleanup', 'status': 'passed'})
        report['status'] = 'passed'
    except BaseException as exc:
        report['status'] = 'failed'
        report['error'] = type(exc).__name__ + ': ' + str(exc)
        raise
    finally:
        save()
    print('PASS: traversal, symlinks, private workspaces, timeout, recovery, records and cleanup')
    print(output / 'report.json')
    return report


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    run(args.output)


if __name__ == '__main__':
    main()
