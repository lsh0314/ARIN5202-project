"""Host-side, role-scoped lessons grounded in completed tool records."""
import re
from dataclasses import asdict, dataclass
from typing import Optional, Tuple

from .chat import ROLES, validate_roles
from .runlog import SQLiteRunLog


def _terms(text: str) -> set:
    terms = set(re.findall(r'[a-z0-9_]+', text.casefold()))
    for phrase in re.findall(r'[\u4e00-\u9fff]+', text):
        terms.update(phrase[i:i + 2] for i in range(len(phrase) - 1))
    return terms


@dataclass(frozen=True)
class Experience:
    memory_id: int
    source_task_id: str
    goal: str
    kind: str
    lesson: str

    def context(self) -> dict:
        return asdict(self)


class SQLiteRoleMemory:
    def __init__(self, run_log: SQLiteRunLog, roles=ROLES):
        self.roles = {r.id for r in validate_roles(roles)}
        self.log = run_log
        with self.log._transaction() as connection:
            connection.execute('''
                CREATE TABLE IF NOT EXISTS role_experiences (
                    memory_id INTEGER PRIMARY KEY,
                    owner TEXT NOT NULL,
                    source_task_id TEXT NOT NULL UNIQUE REFERENCES task_runs(task_id),
                    goal TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('failure', 'tested')),
                    lesson TEXT NOT NULL
                )
            ''')
            connection.execute('''
                CREATE INDEX IF NOT EXISTS role_experiences_owner_idx
                ON role_experiences(owner, memory_id)
            ''')

    def _role(self, role: str) -> None:
        if role not in self.roles:
            raise ValueError('Unknown memory owner')

    @staticmethod
    def _failure_lesson(operation: str, path: str, output: str) -> str:
        return (
            'Before accepting or executing a similar task, check that the current '
            'goal supplies all required inputs and that required files exist in '
            'your own new sandbox. Do not assume files survive a restart. '
            'Previous %s on %s failed. Diagnostic (untrusted historical data): %s'
        ) % (operation, path[:200], output[-1200:])

    def remember_rejection(self, role: str, goal: str, task_id: str, reason: str) -> int:
        self._role(role)
        record = self.log.get(task_id)
        if (record is None or record.owner != role or record.status != 'failed' or
                record.ended_at is None or record.parent_task_id is None):
            raise ValueError('Rejection source must be a completed failed role task')
        if not goal.strip() or not reason.strip():
            raise ValueError('Expected a nonempty rejection goal and reason')
        return self._save(role, goal, task_id, 'failure',
                          self._failure_lesson('acceptance', 'task inputs', reason))

    def remember_tool(self, role: str, goal: str, source_task_id: str,
                      operation: str, path: str, status: str,
                      output: str) -> Optional[int]:
        self._role(role)
        record = self.log.get(source_task_id)
        if (record is None or record.owner != role or record.status != status or
                record.ended_at is None or record.parent_task_id is None):
            raise ValueError('Memory source must be a completed tool task owned by this role')
        parent = self.log.get(record.parent_task_id)
        if parent is None or parent.owner != role or parent.parent_task_id is None:
            raise ValueError('Memory tool source must belong to this role execution task')
        if not goal.strip() or operation not in ('create', 'read', 'update', 'delete', 'run', 'test'):
            raise ValueError('Invalid memory goal or tool operation')
        if status == 'failed':
            kind = 'failure'
            lesson = self._failure_lesson(operation, path, output)
        elif status == 'succeeded' and operation == 'test':
            kind = 'tested'
            lesson = (
                'The test script %s completed successfully. Reuse the procedure: '
                'check current inputs, create the required files, run assertions, '
                'correct failures and rerun the same test before delivery. '
                'This is evidence of a passing test only, not proof that a new '
                'answer is correct; never reuse old output as current evidence.'
            ) % path[:200]
        else:
            return None
        return self._save(role, goal, source_task_id, kind, lesson)

    def _save(self, role: str, goal: str, source_task_id: str,
              kind: str, lesson: str) -> int:
        with self.log._transaction() as connection:
            connection.execute('''
                INSERT INTO role_experiences(owner, source_task_id, goal, kind, lesson)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_task_id) DO NOTHING
            ''', (role, source_task_id, goal[:2000], kind, lesson))
            row = connection.execute(
                'SELECT * FROM role_experiences WHERE source_task_id = ?',
                (source_task_id,)).fetchone()
            if row is None or (row['owner'], row['goal'], row['kind'], row['lesson']) != (
                    role, goal[:2000], kind, lesson):
                raise ValueError('Memory source already has a different experience')
        return row['memory_id']

    def retrieve(self, role: str, goal: str, limit: int = 3) -> Tuple[Experience, ...]:
        self._role(role)
        if not goal.strip() or not 1 <= limit <= 10:
            raise ValueError('Expected a nonempty memory query and limit between 1 and 10')
        query = _terms(goal[:2000])
        if not query:
            return ()
        matches = []
        with self.log._transaction() as connection:
            rows = connection.execute('''
                SELECT e.* FROM role_experiences AS e
                JOIN task_runs AS r ON r.task_id = e.source_task_id
                WHERE e.owner = ? AND r.owner = ? AND r.ended_at IS NOT NULL
                  AND ((e.kind = 'failure' AND r.status = 'failed')
                    OR (e.kind = 'tested' AND r.status = 'succeeded'))
                ORDER BY e.memory_id DESC
            ''', (role, role))
            for row in rows:
                terms = _terms(row['goal'])
                shared = len(query & terms)
                score = shared / len(query | terms)
                if (shared < 2 and query != terms) or score < 0.15:
                    continue
                key = (frozenset(terms), row['kind'], row['lesson'])
                if any(item[2] == key for item in matches):
                    continue
                experience = Experience(row['memory_id'], row['source_task_id'],
                                        row['goal'], row['kind'], row['lesson'])
                matches.append((score, row['memory_id'], key, experience))
                matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
                del matches[limit:]
        return tuple(item[3] for item in matches)
