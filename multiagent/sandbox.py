"""Docker execution boundary. Only trusted orchestration may call this module."""
import subprocess
import secrets
import re
import sqlite3
import sys
from dataclasses import replace
from typing import Optional
from uuid import uuid4
from .filetools import tool_source
from .chat import ROLES, Role, TaskResult, Turn, validate_roles, role_snapshot
from .runlog import SQLiteRunLog


class ExecutionSession:
    """One private volume per role; volumes live until close(). No host mounts."""
    def __init__(self, image='python:3.12-slim', timeout=15,
                 run_log: Optional[SQLiteRunLog] = None,
                 root_task_id: Optional[str] = None, roles=ROLES):
        if timeout <= 0:
            raise ValueError('timeout must be positive')
        self.image, self.timeout = image, timeout
        self.run_log = run_log
        self.root_task_id = root_task_id
        self.role_config = validate_roles(roles)
        self.roles = tuple(r.id for r in self.role_config)
        self.prefix = 'arin-b-' + uuid4().hex
        self.volumes = {}
        self.workspace_dirs = {role: secrets.token_hex(16) for role in self.roles}
        self.closed = False
        self._last_root_task_id = None

    def _docker(self, args, **kwargs):
        return subprocess.run(['docker'] + args, capture_output=True, text=True,
                              encoding='utf-8', timeout=kwargs.pop('timeout', 30), **kwargs)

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
                    self.image, 'python', '-B', '-c',
                    'import os,sys; os.mkdir(sys.argv[1]); os.chown(sys.argv[1],65534,65534)',
                    '/workspace/' + self.workspace_dirs[role]], timeout=120)
                if result.returncode:
                    raise RuntimeError('Cannot initialize workspace: ' + result.stderr)
            return self
        except BaseException as exc:
            try:
                self.close()
            except Exception as cleanup_exc:
                raise RuntimeError(
                    'Sandbox initialization failed: %s; cleanup failed: %s' %
                    (exc, cleanup_exc)) from exc
            raise

    def checkpoint(self):
        if self.closed or set(self.volumes) != set(self.roles):
            raise ValueError('Only active role workspaces can be checkpointed')
        return {'prefix': self.prefix, 'volumes': dict(self.volumes),
                'workspace_dirs': dict(self.workspace_dirs),
                'image': self.image, 'timeout': self.timeout, 'roles': role_snapshot(self.role_config)}

    @classmethod
    def _from_checkpoint(cls, snapshot, run_log, root_task_id):
        session = cls(image=snapshot['image'], timeout=snapshot['timeout'],
                      run_log=run_log, root_task_id=root_task_id,
                      roles=tuple(Role(**r) for r in snapshot['roles']) if 'roles' in snapshot else ROLES)
        prefix = snapshot['prefix']
        if (not re.fullmatch(r'arin-b-[0-9a-f]{32}', prefix) or
                snapshot['volumes'] != {role: prefix + '-' + role for role in session.roles}):
            raise ValueError('Invalid private workspace checkpoint')
        saved_dirs = snapshot.get('workspace_dirs', {})
        if saved_dirs and (set(saved_dirs) != set(session.roles) or
                           any(not isinstance(v, str) or not re.fullmatch(r'[0-9a-f]{32}', v)
                               for v in saved_dirs.values())):
            raise ValueError('Invalid workspace mount identity')
        session.workspace_dirs = dict(saved_dirs)
        session.prefix, session.volumes = prefix, dict(snapshot['volumes'])
        return session

    @classmethod
    def restore(cls, snapshot, run_log, root_task_id):
        session = cls._from_checkpoint(snapshot, run_log, root_task_id)
        for volume in session.volumes.values():
            result = session._docker(['volume', 'inspect', volume])
            if result.returncode:
                raise RuntimeError('Saved workspace is missing; refusing to recreate it silently')
        if not session.workspace_dirs:
            raise RuntimeError('Legacy checkpoint has no mount identity; refusing unsafe resume')
        return session

    @classmethod
    def discard(cls, snapshot, run_log, root_task_id):
        """Terminal-only cleanup, tolerating absent volumes without recreating them.

        Validate checkpoint ownership before deletion; never change task status.
        --force makes an absent volume idempotent, not an in-use volume removable.
        """
        session = cls._from_checkpoint(snapshot, run_log, root_task_id)
        errors = []
        for volume in session.volumes.values():
            try:
                result = session._docker(['volume', 'rm', '--force', volume])
                if result.returncode:
                    errors.append(result.stderr)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            raise RuntimeError('Saved workspace cleanup failed: ' + '; '.join(errors))

    def close(self):
        errors = []
        for role, volume in list(self.volumes.items()):
            try:
                result = self._docker(['volume', 'rm', volume])
                if result.returncode:
                    errors.append(result.stderr)
                    continue
                del self.volumes[role]
            except Exception as exc:
                errors.append('%s: %s' % (type(exc).__name__, exc))
        self.closed = True
        if errors:
            task_id = self._last_root_task_id or self.root_task_id
            if self.run_log and task_id:
                try:
                    self.run_log.mark_failed(
                        task_id,
                        'Sandbox cleanup failed: ' + '; '.join(errors))
                except Exception as exc:
                    errors.append('Run log update failed: %s: %s' %
                                  (type(exc).__name__, exc))
            raise RuntimeError('Sandbox cleanup failed: ' + '; '.join(errors))

    def __exit__(self, *args):
        self.close()

    def call_tool(self, role, operation, path, content=None):
        """Dispatch a single-role workspace action and return its logged Turn."""
        if role not in self.roles:
            raise ValueError('Workspace tools require one known role')
        return self.send(tool_source(operation, path, content), target=role, _task_kind='tool')

    def send(self, text, target=None, _task_kind='role'):
        """Execute explicit Python source, not natural-language/model responses."""
        if not text.strip() or (target is not None and target not in self.roles):
            raise ValueError('Nonempty Python source and known role required')
        if self.closed or len(self.volumes) != len(self.roles):
            raise RuntimeError('Use ExecutionSession as a context manager')
        recipients = (target,) if target else self.roles
        channel = 'private:' + target if target else 'group'
        root = self.root_task_id or str(uuid4())
        owns_root = self.root_task_id is None
        results = []
        if self.run_log:
            self._last_root_task_id = root
            if owns_root:
                self.run_log.start(root, None, 'orchestrator', kind='root')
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
                        '--mount', 'type=volume,src=' + self.volumes[role] + ',dst=/workspace,volume-nocopy,volume-subpath=' + self.workspace_dirs[role],
                        '--workdir=/workspace', '--env', 'ROLE_ID=' + role,
                        '--env', 'PYTHONIOENCODING=utf-8',
                        self.image, 'python', '-B', '-']
                if self.run_log:
                    self.run_log.start(task, root, role, kind=_task_kind)
                status = 'failed'
                stdout = None
                error = None
                try:
                    try:
                        result = self._docker(args, input=text, timeout=self.timeout)
                        # The Engine resolves the saved random subdirectory during
                        # mounting, before Python starts. A replacement empty volume
                        # cannot satisfy it; do not return this as a repairable tool error.
                        if result.returncode in (125, 126, 127):
                            raise RuntimeError('Workspace infrastructure failure: ' + result.stderr)
                        stdout = result.stdout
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
                results.append(TaskResult(task, root, role, recipients, channel, status, content, stdout=stdout))
            turn = Turn(root, recipients, channel,
                        'succeeded' if all(r.status == 'succeeded' for r in results) else 'failed',
                        tuple(results))
        except BaseException as exc:
            if self.run_log and owns_root:
                self.run_log.finish(root, 'failed', '%s: %s' % (type(exc).__name__, exc))
            raise
        if self.run_log and owns_root:
            self.run_log.finish(root, turn.status)
        return turn


def main(argv=None):
    import argparse
    from pathlib import Path
    from .__main__ import display
    parser = argparse.ArgumentParser(description='Execute an explicit Python script in role sandboxes (no LLM)')
    parser.add_argument('--script', required=True, help='Trusted local Python source file')
    parser.add_argument('--roles', type=Path)
    parser.add_argument('--to')
    args = parser.parse_args(argv)
    from .chat import load_roles
    roles = load_roles(args.roles) if args.roles else ROLES
    if args.to is not None and args.to not in {r.id for r in roles}:
        parser.error('Unknown role')
    root = str(uuid4())
    try:
        run_log = SQLiteRunLog()
        run_log.start(root, None, 'orchestrator', kind='root')
    except (OSError, sqlite3.Error) as exc:
        print('Task storage initialization failed: %s. Task did not start.' % exc, file=sys.stderr)
        return 1
    turn = None
    try:
        source = Path(args.script).read_text(encoding='utf-8')
        with ExecutionSession(run_log=run_log, root_task_id=root, roles=roles) as session:
            turn = session.send(source, args.to)
        if turn is None:
            raise RuntimeError('Sandbox entry completed without a task result')
        display(turn)
        run_log.finish(root, turn.status)
    except (Exception, KeyboardInterrupt) as exc:
        record = run_log.get(root)
        if record is not None and record.status in ('running', 'succeeded'):
            run_log.mark_failed(root, '%s: %s' % (type(exc).__name__, exc))
        detail = 'The user interrupted the task.' if isinstance(exc, KeyboardInterrupt) else str(exc)
        print(detail, file=sys.stderr)
        if turn is not None:
            display(replace(turn, status='failed'))
        else:
            print('Task %s | failed' % root)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    return 0 if turn.status == 'succeeded' else 1


if __name__ == '__main__':
    from .runtime import configure_utf8_stdio
    configure_utf8_stdio()
    raise SystemExit(main())
