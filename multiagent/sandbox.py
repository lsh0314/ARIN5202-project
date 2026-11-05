"""Docker execution boundary. Only trusted orchestration may call this module."""
import subprocess
import sys
from dataclasses import replace
from typing import Optional
from uuid import uuid4
from .chat import ROLES, TaskResult, Turn
from .runlog import SQLiteRunLog


class ExecutionSession:
    """One private volume per role; volumes live until close(). No host mounts."""
    def __init__(self, image='python:3.12-slim', timeout=15,
                 run_log: Optional[SQLiteRunLog] = None):
        if timeout <= 0:
            raise ValueError('timeout must be positive')
        self.image, self.timeout = image, timeout
        self.run_log = run_log
        self.roles = tuple(r.id for r in ROLES)
        self.prefix = 'arin-b-' + uuid4().hex
        self.volumes = {}
        self.closed = False
        self._last_root_task_id = None

    def _docker(self, args, **kwargs):
        return subprocess.run(['docker'] + args, capture_output=True, text=True,
                              timeout=kwargs.pop('timeout', 30), **kwargs)

    def __enter__(self):
        try:
            for role in self.roles:
                volume = self.prefix + '-' + role
                result = self._docker(['volume', 'create', volume])
                if result.returncode:
                    raise RuntimeError('Cannot create Docker volume: ' + result.stderr)
                self.volumes[role] = volume
                result = self._docker(['run', '--rm', '--network=none', '--cap-drop=ALL',
                    '--cap-add=CHOWN', '--security-opt=no-new-privileges',
                    '--mount', 'type=volume,src=' + volume + ',dst=/workspace,volume-nocopy',
                    self.image, 'chown', '65534:65534', '/workspace'], timeout=120)
                if result.returncode:
                    raise RuntimeError('Cannot initialize workspace: ' + result.stderr)
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        errors = []
        for role, volume in list(self.volumes.items()):
            result = self._docker(['volume', 'rm', volume])
            if result.returncode:
                errors.append(result.stderr)
            else:
                del self.volumes[role]
        self.closed = True
        if errors:
            if self.run_log and self._last_root_task_id:
                try:
                    self.run_log.mark_failed(
                        self._last_root_task_id,
                        'Sandbox cleanup failed: ' + '; '.join(errors))
                except Exception as exc:
                    errors.append('Run log update failed: %s: %s' %
                                  (type(exc).__name__, exc))
            raise RuntimeError('Sandbox cleanup failed: ' + '; '.join(errors))

    def __exit__(self, *args):
        self.close()

    def send(self, text, target=None):
        """Execute explicit Python source, not natural-language/model responses."""
        if not text.strip() or (target is not None and target not in self.roles):
            raise ValueError('Nonempty Python source and known role required')
        if self.closed or len(self.volumes) != len(self.roles):
            raise RuntimeError('Use ExecutionSession as a context manager')
        recipients = (target,) if target else self.roles
        channel = 'private:' + target if target else 'group'
        root = str(uuid4())
        results = []
        if self.run_log:
            self._last_root_task_id = root
            self.run_log.start(root, None, 'orchestrator')
        try:
            for role in recipients:
                task = str(uuid4())
                name = self.prefix + '-' + task
                args = ['run', '--rm', '-i', '--name', name, '--network=none',
                        '--read-only', '--user=65534:65534', '--cap-drop=ALL',
                        '--security-opt=no-new-privileges', '--pids-limit=64',
                        '--memory=128m', '--memory-swap=128m', '--cpus=1',
                        '--ulimit', 'fsize=1048576:1048576',
                        '--tmpfs', '/tmp:rw,noexec,nosuid,size=16m',
                        '--mount', 'type=volume,src=' + self.volumes[role] + ',dst=/workspace,volume-nocopy',
                        '--workdir=/workspace', '--env', 'ROLE_ID=' + role,
                        self.image, 'python', '-B', '-']
                if self.run_log:
                    self.run_log.start(task, root, role)
                status = 'failed'
                error = None
                try:
                    try:
                        result = self._docker(args, input=text, timeout=self.timeout)
                        status = 'succeeded' if result.returncode == 0 else 'failed'
                        content = 'exit_code=%s\nstdout:\n%s\nstderr:\n%s' % (
                            result.returncode, result.stdout, result.stderr)
                        if status == 'failed':
                            error = 'Execution exited with code %s' % result.returncode
                    except subprocess.TimeoutExpired:
                        status, error = 'failed', 'Execution timed out after %s seconds' % self.timeout
                        content = error
                except BaseException as exc:
                    error = '%s: %s' % (type(exc).__name__, exc)
                    raise
                finally:
                    try:
                        cleanup = self._docker(['rm', '-f', name])
                        if cleanup.returncode and 'No such container' not in cleanup.stderr:
                            raise RuntimeError('Container cleanup failed: ' + cleanup.stderr)
                    except BaseException as exc:
                        status = 'failed'
                        error = '%s: %s' % (type(exc).__name__, exc)
                        raise
                    finally:
                        if self.run_log:
                            self.run_log.finish(task, status, error)
                results.append(TaskResult(task, root, role, recipients, channel, status, content))
            turn = Turn(root, recipients, channel,
                        'succeeded' if all(r.status == 'succeeded' for r in results) else 'failed',
                        tuple(results))
        except BaseException as exc:
            if self.run_log:
                self.run_log.finish(root, 'failed', '%s: %s' % (type(exc).__name__, exc))
            raise
        if self.run_log:
            self.run_log.finish(root, turn.status)
        return turn


def main(argv=None):
    import argparse
    from pathlib import Path
    from .__main__ import display
    parser = argparse.ArgumentParser(description='Execute an explicit Python script in role sandboxes (no LLM)')
    parser.add_argument('--script', required=True, help='Trusted local Python source file')
    parser.add_argument('--to', choices=[r.id for r in ROLES])
    args = parser.parse_args(argv)
    run_log = SQLiteRunLog()
    try:
        source = Path(args.script).read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        root = str(uuid4())
        run_log.start(root, None, 'orchestrator')
        run_log.finish(root, 'failed', '%s: %s' % (type(exc).__name__, exc))
        print('任务 %s | failed | %s' % (root, exc), file=sys.stderr)
        return 1
    turn = None
    try:
        with ExecutionSession(run_log=run_log) as session:
            turn = session.send(source, args.to)
    except RuntimeError as exc:
        if turn is None:
            raise
        record = run_log.get(turn.task_id)
        if record is None or record.status != 'failed':
            raise
        print(str(exc), file=sys.stderr)
        display(replace(turn, status='failed'))
        return 1
    if turn is None:
        raise RuntimeError('Sandbox entry completed without a task result')
    record = run_log.get(turn.task_id)
    if record is None:
        raise RuntimeError('Run log is missing task id: ' + turn.task_id)
    display(replace(turn, status=record.status))
    return 0 if record.status == 'succeeded' else 1


if __name__ == '__main__':
    raise SystemExit(main())
