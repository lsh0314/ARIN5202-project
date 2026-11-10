"""Phase 2 B acceptance using actual containers and a disposable SQLite database."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.sandbox import ExecutionSession
from multiagent.runlog import SQLiteRunLog


def verify(session, log):
    def call(role, op, path, content=None, expected='succeeded', evidence=None):
        turn = session.call_tool(role, op, path, content)
        result, = turn.results
        record = log.get(result.task_id)
        if (turn.status != expected or record.status != expected or
                record.parent_task_id != turn.task_id or record.owner != role or
                (evidence is not None and evidence not in result.content)):
            raise AssertionError((op, path, expected, result))
        print(role, op, path, turn.status, result.task_id)
        return result

    role = 'analyst'
    source = 'def add(a, b):\n    return a - b\n'
    call(role, 'create', 'calc.py', source)
    call(role, 'read', 'calc.py', evidence=source)
    call(role, 'update', 'calc.py', 'def broken(:', expected='failed', evidence='SyntaxError')
    unchanged = call(role, 'read', 'calc.py')
    if unchanged.stdout != source:
        raise AssertionError('Syntax preflight changed the existing source')
    call(role, 'create', 'invalid.py', 'return 1', expected='failed', evidence='SyntaxError')
    call(role, 'read', 'invalid.py', expected='failed', evidence='FileNotFoundError')
    call(role, 'create', 'test_calc.py', 'from calc import add\nassert add(2, 3) == 5\n')
    call(role, 'test', 'test_calc.py', expected='failed', evidence='AssertionError')
    call(role, 'update', 'calc.py', source.replace('a - b', 'a + b'))
    call(role, 'test', 'test_calc.py')
    call(role, 'create', 'answer.py', 'from calc import add\nprint(add(2, 3))')
    answer = call(role, 'run', 'answer.py', evidence='stdout:\n5\n')
    call('reviewer', 'read', 'calc.py', expected='failed', evidence='FileNotFoundError')
    if answer.stdout != '5\n':
        raise AssertionError(answer.stdout)
    call('reviewer', 'create', 'received.txt', answer.stdout)
    received = call('reviewer', 'read', 'received.txt')
    if received.stdout != answer.stdout:
        raise AssertionError(received.stdout)
    call(role, 'delete', 'answer.py')
    call(role, 'read', 'answer.py', expected='failed', evidence='FileNotFoundError')


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    with TemporaryDirectory() as directory:
        log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
        with ExecutionSession(run_log=log) as session:
            verify(session, log)
    print('PASS: file CRUD, failing and passing tests, script output, isolation and task records')
