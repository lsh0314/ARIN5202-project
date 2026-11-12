"""Persistent host-side task run records."""
import argparse
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Union


@dataclass(frozen=True)
class RunRecord:
    task_id: str
    parent_task_id: Optional[str]
    owner: str
    started_at: str
    ended_at: Optional[str]
    status: str
    error: Optional[str]
    kind: str = 'task'

    @property
    def duration_seconds(self) -> Optional[float]:
        if self.ended_at is None:
            return None
        return elapsed_seconds(self.started_at, self.ended_at)


def elapsed_seconds(started_at: Union[str, datetime],
                    ended_at: Union[str, datetime]) -> float:
    if isinstance(started_at, str):
        started_at = datetime.fromisoformat(started_at)
    if isinstance(ended_at, str):
        ended_at = datetime.fromisoformat(ended_at)
    return (ended_at - started_at).total_seconds()


class SQLiteRunLog:
    def __init__(self, path=None, clock: Optional[Callable[[], datetime]] = None):
        if path is None:
            path = os.environ.get('ARIN5202_RUN_DB')
        self.path = Path(path).expanduser() if path else Path.home() / '.arin5202' / 'runs.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with self._transaction() as connection:
            connection.execute('''
                CREATE TABLE IF NOT EXISTS task_runs (
                    task_id TEXT PRIMARY KEY,
                    parent_task_id TEXT REFERENCES task_runs(task_id),
                    owner TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    status TEXT NOT NULL CHECK (status IN ('running', 'waiting', 'succeeded', 'failed', 'rejected', 'timed_out')),
                    error TEXT
                )
            ''')
            connection.execute(
                'CREATE INDEX IF NOT EXISTS task_runs_parent_idx ON task_runs(parent_task_id)')

        self._upgrade_statuses()
        self._upgrade_kinds()

    def _upgrade_kinds(self):
        connection = self._connect()
        try:
            connection.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(task_runs)')}
            if 'kind' not in columns:
                connection.execute("""ALTER TABLE task_runs ADD COLUMN kind TEXT NOT NULL
                    DEFAULT 'task' CHECK(kind IN ('root', 'role', 'tool', 'task'))""")
            connection.commit()
        finally:
            connection.close()

    def _upgrade_statuses(self):
        # Rebuild only the legacy CHECK constraint, preserving IDs and FK targets.
        connection = self._connect()
        try:
            connection.execute('PRAGMA foreign_keys = OFF')
            with connection:
                connection.execute('BEGIN IMMEDIATE')
                sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='task_runs'").fetchone()[0]
                if "'waiting'" not in sql:
                    connection.execute("""CREATE TABLE task_runs_upgrade (
                        task_id TEXT PRIMARY KEY, parent_task_id TEXT REFERENCES task_runs(task_id),
                        owner TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
                        status TEXT NOT NULL CHECK(status IN
                        ('running','waiting','succeeded','failed','rejected','timed_out')), error TEXT)""")
                    connection.execute('INSERT INTO task_runs_upgrade SELECT * FROM task_runs')
                    connection.execute('DROP TABLE task_runs')
                    connection.execute('ALTER TABLE task_runs_upgrade RENAME TO task_runs')
                    connection.execute('CREATE INDEX task_runs_parent_idx ON task_runs(parent_task_id)')
                    if connection.execute('PRAGMA foreign_key_check').fetchone():
                        raise ValueError('Run-log migration would break task references')
        finally:
            connection.close()

    def set_waiting(self, task_ids, waiting=True):
        before, after = ('running', 'waiting') if waiting else ('waiting', 'running')
        with self._transaction() as connection:
            for task_id in task_ids:
                changed = connection.execute('UPDATE task_runs SET status=? WHERE task_id=? AND status=?',
                                             (after, task_id, before))
                if changed.rowcount != 1:
                    raise ValueError('Task is not in expected resume state: ' + task_id)

    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        return connection

    @contextmanager
    def _transaction(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _now(self):
        value = self.clock()
        if value.tzinfo is None:
            raise ValueError('Run log clock must return a timezone-aware datetime')
        return value.astimezone(timezone.utc).isoformat()

    def start(self, task_id: str, parent_task_id: Optional[str], owner: str,
              kind: str = 'task') -> None:
        if kind not in ('root', 'role', 'tool', 'task'):
            raise ValueError('Invalid task kind')
        with self._transaction() as connection:
            connection.execute(
                '''INSERT INTO task_runs
                   (task_id, parent_task_id, owner, started_at, status, kind)
                   VALUES (?, ?, ?, ?, 'running', ?)''',
                (task_id, parent_task_id, owner, self._now(), kind))

    def finish(self, task_id: str, status: str, error: Optional[str] = None) -> None:
        if status not in ('succeeded', 'failed', 'rejected', 'timed_out'):
            raise ValueError('Invalid terminal task status')
        with self._transaction() as connection:
            result = connection.execute(
                '''UPDATE task_runs SET ended_at = ?, status = ?, error = ?
                   WHERE task_id = ? AND status IN ('running', 'waiting') ''',
                (self._now(), status, error, task_id))
            if result.rowcount != 1:
                raise ValueError('No running task found for id: ' + task_id)

    def mark_failed(self, task_id: str, error: str) -> None:
        with self._transaction() as connection:
            result = connection.execute(
                '''UPDATE task_runs SET ended_at = ?, status = 'failed', error = ?
                   WHERE task_id = ? AND status IN ('running', 'waiting', 'succeeded') ''',
                (self._now(), error, task_id))
            if result.rowcount != 1:
                raise ValueError('No active task found for id: ' + task_id)

    @staticmethod
    def _record(row):
        if row is None:
            return None
        return RunRecord(
            row['task_id'], row['parent_task_id'], row['owner'],
            row['started_at'], row['ended_at'], row['status'], row['error'], row['kind'])

    def get(self, task_id: str) -> Optional[RunRecord]:
        with self._transaction() as connection:
            row = connection.execute(
                'SELECT * FROM task_runs WHERE task_id = ?', (task_id,)).fetchone()
        return self._record(row)

    def children(self, task_id: str) -> tuple:
        with self._transaction() as connection:
            rows = connection.execute(
                '''SELECT * FROM task_runs WHERE parent_task_id = ?
                   ORDER BY started_at, task_id''', (task_id,)).fetchall()
        return tuple(self._record(row) for row in rows)


def _display(record):
    duration = ('进行中' if record.duration_seconds is None else
                '%.3f 秒' % record.duration_seconds)
    print('任务编号: %s' % record.task_id)
    print('任务类型: %s' % record.kind)
    print('负责人: %s' % record.owner)
    print('父任务编号: %s' % (record.parent_task_id or '-'))
    print('开始时间: %s' % record.started_at)
    print('结束时间: %s' % (record.ended_at or '-'))
    print('耗时: %s' % duration)
    print('状态: %s' % record.status)
    if record.error:
        print('错误: %s' % record.error)


def main(argv=None):
    parser = argparse.ArgumentParser(description='按任务编号查询持久运行记录')
    parser.add_argument('task_id', help='根任务或子任务编号')
    args = parser.parse_args(argv)
    run_log = SQLiteRunLog()
    record = run_log.get(args.task_id)
    if record is None:
        parser.exit(1, '未找到任务编号: %s\n' % args.task_id)
    _display(record)
    pending = [(child, 1) for child in reversed(run_log.children(record.task_id))]
    visited = {record.task_id}
    while pending:
        child, depth = pending.pop()
        if child.task_id in visited:
            parser.exit(1, '任务记录存在循环父子关系: %s\n' % child.task_id)
        visited.add(child.task_id)
        print('\n子任务（层级 %s）' % depth)
        _display(child)
        pending.extend((item, depth + 1)
                       for item in reversed(run_log.children(child.task_id)))
    return 0


if __name__ == '__main__':
    from .runtime import configure_utf8_stdio
    configure_utf8_stdio()
    raise SystemExit(main())
