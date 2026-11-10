"""Real Docker acceptance, without API keys. Run from any directory."""
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.sandbox import ExecutionSession
from multiagent.__main__ import display


def check(turn):
    display(turn)
    if turn.status != 'succeeded':
        raise AssertionError('Real execution failed')
    if not turn.recipients or tuple(r.role_id for r in turn.results) != turn.recipients:
        raise AssertionError('Missing or mismatched role execution results')
    if any(r.parent_task_id != turn.task_id or r.status != 'succeeded'
           or r.recipients != turn.recipients or r.channel != turn.channel
           for r in turn.results):
        raise AssertionError('Execution result status or routing does not match')
    ids = {turn.task_id, *(r.task_id for r in turn.results)}
    if len(ids) != len(turn.results) + 1:
        raise AssertionError('Execution task IDs are not unique')


def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.NamedTemporaryFile(dir=root, prefix='.sandbox-probe-', mode='w') as host:
        host.write('HOST_PRIVATE_PROBE')
        host.flush()
        with ExecutionSession() as session:
            check(session.send("import os\nfrom pathlib import Path\nr=os.environ['ROLE_ID']\nPath('same.txt').write_text(r)\nPath(r+'.txt').write_text(r)\nprint(r)"))
            for role, other in [('analyst', 'reviewer'), ('reviewer', 'analyst')]:
                check(session.send("from pathlib import Path\nassert Path('same.txt').read_text()==%r\nfor p in %r:\n try:\n  Path(p).read_text()\n except OSError:\n  pass\n else:\n  raise AssertionError('Isolation breach: '+p)\nprint('PASS private files and host boundary')" % (role, [other+'.txt', host.name, str(root/'README.md'), '/var/run/docker.sock']), role))
            failed = session.send("raise RuntimeError('expected failure')", 'analyst')
            if failed.status != 'failed':
                raise AssertionError('Expected script failure was not reported')
            display(failed)
            session.timeout = 2
            timed = session.send('import time; time.sleep(60)', 'analyst')
            if (timed.status != 'failed' or len(timed.results) != 1 or
                    'timed out' not in timed.results[0].content):
                raise AssertionError('Expected execution timeout was not reported')
            check(session.send("print('other role still works')", 'reviewer'))
    print('PASS: real Docker isolation, task IDs, failure, timeout, recovery and cleanup')


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    main()
