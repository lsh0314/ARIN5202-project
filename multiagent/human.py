"""Durable human requests and a fail-closed, at-most-once critical-action gate.

Only trusted CLI code may answer requests. Model messages are never approval.
Adapters must enforce their target/precondition atomically at the external boundary.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


class HumanStateError(ValueError):
    pass


class ApprovalPreviewChanged(HumanStateError):
    """Gateway-only signal: preview changed BEFORE approval consumption/execution."""
    def __init__(self, payload):
        super().__init__('Target or content changed; a new approval is required')
        self.payload = payload


class HumanStore:
    def __init__(self, log, timeout=300):
        if not isinstance(timeout, int) or not 1 <= timeout <= 86400:
            raise ValueError('Human timeout must be 1..86400 seconds')
        self.log, self.timeout = log, timeout
        with log._transaction() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS human_requests (
                request_id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES task_runs(task_id),
                task_id TEXT NOT NULL REFERENCES task_runs(task_id), role TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('clarify','approve')),
                payload TEXT NOT NULL, binding TEXT NOT NULL,
                checkpoint TEXT NOT NULL, checkpoint_digest TEXT NOT NULL,
                created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                status TEXT NOT NULL, response TEXT
            )''')
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS human_one_wait ON human_requests(root_id) WHERE status='waiting'")

    def pause(self, state, frame, kind, payload, request_id=None):
        if kind not in ('clarify', 'approve'):
            raise HumanStateError('Unknown human request type')
        request_id = request_id or str(uuid4())
        now = self.log._now()
        expires = (datetime.fromisoformat(now) + timedelta(seconds=self.timeout)).isoformat()
        binding = {'root_id': state['root_id'], 'task_id': frame['task_id'],
                   'role': frame['role'], 'kind': kind, 'payload': payload}
        snapshot = canonical(state)
        active = [state['root_id']] + [f['task_id'] for f in state['frames']]
        with self.log._transaction() as c:
            c.execute('''INSERT INTO human_requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                      (request_id, state['root_id'], frame['task_id'], frame['role'], kind,
                       canonical(payload), digest(binding), snapshot, digest(state), now, expires, 'waiting', None))
            for task in active:
                changed = c.execute("UPDATE task_runs SET status='waiting' WHERE task_id=? AND status='running'", (task,))
                if changed.rowcount != 1:
                    raise HumanStateError('Cannot pause a non-running task')
        # Do not read after commit: a later read failure must not destroy a
        # successfully checkpointed workspace.
        return dict(request_id=request_id, root_id=state['root_id'], task_id=frame['task_id'],
                    role=frame['role'], kind=kind, payload=canonical(payload), binding=digest(binding),
                    checkpoint=snapshot, checkpoint_digest=digest(state), created_at=now,
                    expires_at=expires, status='waiting', response=None)

    def get(self, request_id):
        with self.log._transaction() as c:
            row = c.execute('SELECT * FROM human_requests WHERE request_id=?', (request_id,)).fetchone()
        if row is None:
            raise HumanStateError('Unknown human request')
        return dict(row)

    def pending(self):
        with self.log._transaction() as c:
            return [dict(r) for r in c.execute("SELECT * FROM human_requests WHERE status='waiting' ORDER BY created_at")]

    def claim(self, request_id, decision, answer=None):
        """Claim once before loading volumes or executing any tool, in one transaction."""
        with self.log._transaction() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM human_requests WHERE request_id=?', (request_id,)).fetchone()
            if row is None or row['status'] != 'waiting':
                raise HumanStateError('Request is absent or already resumed; nothing executed')
            row = dict(row)
            state = json.loads(row['checkpoint'])
            if digest(state) != row['checkpoint_digest']:
                raise HumanStateError('Checkpoint changed; nothing executed')
            payload = json.loads(row['payload'])
            binding = {'root_id': row['root_id'], 'task_id': row['task_id'],
                       'role': row['role'], 'kind': row['kind'], 'payload': payload}
            if digest(binding) != row['binding'] or state['root_id'] != row['root_id']:
                raise HumanStateError('Approval target/content binding changed; nothing executed')
            if datetime.fromisoformat(self.log._now()) >= datetime.fromisoformat(row['expires_at']):
                decision = 'timeout'
            elif decision == 'answer':
                if row['kind'] != 'clarify' or not isinstance(answer, str) or not answer.strip() or len(answer) > 24000:
                    raise HumanStateError('Expected a nonempty clarification answer (up to 24000 characters)')
            elif decision == 'approve':
                if row['kind'] != 'approve':
                    raise HumanStateError('Cannot approve a clarification request')
            elif decision not in ('reject', 'timeout'):
                raise HumanStateError('Unknown human decision')
            elif decision == 'timeout':
                raise HumanStateError('Request has not expired')
            c.execute("UPDATE human_requests SET status='claimed', response=? WHERE request_id=?",
                      (canonical({'decision': decision, 'answer': answer}), request_id))
            for task in [state['root_id']] + [f['task_id'] for f in state['frames']]:
                changed = c.execute("UPDATE task_runs SET status='running' WHERE task_id=? AND status='waiting'", (task,))
                if changed.rowcount != 1:
                    raise HumanStateError('Waiting task no longer matches checkpoint')
        return row, state, decision

    def consume(self, request_id, root_id, task_id, role, payload):
        # Commit the consume before crossing the side-effect boundary. A crash
        # after this point is not automatically retried: the outcome may be unknown.
        with self.log._transaction() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM human_requests WHERE request_id=?', (request_id,)).fetchone()
            binding = {'root_id': root_id, 'task_id': task_id, 'role': role, 'kind': 'approve', 'payload': payload}
            if (row is None or row['status'] != 'claimed' or row['kind'] != 'approve' or
                    json.loads(row['response'])['decision'] != 'approve' or digest(binding) != row['binding'] or
                    datetime.fromisoformat(self.log._now()) >= datetime.fromisoformat(row['expires_at'])):
                raise HumanStateError('Approval absent, changed, expired or already used; nothing executed')
            task = c.execute('SELECT status,owner FROM task_runs WHERE task_id=?', (task_id,)).fetchone()
            root = c.execute('SELECT status FROM task_runs WHERE task_id=?', (root_id,)).fetchone()
            if task is None or task['status'] != 'running' or task['owner'] != role or root is None or root['status'] != 'running':
                raise HumanStateError('Approval does not belong to this active task')
            c.execute("UPDATE human_requests SET status='consumed' WHERE request_id=?", (request_id,))

    def complete(self, request_id, status='completed'):
        with self.log._transaction() as c:
            c.execute("UPDATE human_requests SET status=? WHERE request_id=? AND status IN ('claimed','consumed')", (status, request_id))


class CriticalGateway:
    """B registers trusted adapters; no arbitrary callback or approval from the model.

    adapter.prepare(role,target,content,execution) -> JSON precondition/preview
    adapter.execute(role,target,content,prepared,execution) -> JSON result
    execute must recheck the expected precondition atomically with its real write/push.
    Existing user artifacts must stay outside freely writable role workspaces.
    """
    def __init__(self, store, adapters=None):
        self.store, self.adapters = store, dict(adapters or {})

    def prepare(self, role, action, execution):
        adapter = self.adapters.get(action['operation'])
        if adapter is None:
            raise HumanStateError('Critical tool is not connected; no external action is available')
        prepared = adapter.prepare(role, action['target'], action['content'], execution)
        payload = {'action': dict(action), 'prepared': prepared}
        canonical(payload)  # Validate serializability before showing it to a human.
        return payload

    def execute(self, request_id, root_id, task_id, role, payload, execution):
        action = payload['action']
        current = self.prepare(role, action, execution)
        if canonical(current) != canonical(payload):
            raise ApprovalPreviewChanged(current)
        self.store.consume(request_id, root_id, task_id, role, payload)
        adapter = self.adapters[action['operation']]
        return adapter.execute(role, action['target'], action['content'], payload['prepared'], execution)
