"""Controlled real-Docker regression, not a Mid_Test model result."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
from multiagent.team import Team
from multiagent.sandbox import ExecutionSession
from test_teams import ROLES, negotiation, tool, finish
from test_orchestrator import ScriptedClient, ACCEPT, FINISH


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run_phase(output, phase):
    if phase == 'start':
        team = Team.create(output / 'team', ROLES, max_steps=64)
        def delegate(context):
            item = next(x['artifact'] for x in context['history'] if 'artifact' in x)
            return dict(action='delegate', to='dev', goal='Inspect selected file', artifact_ids=[item['id']])
        def copy(context):
            return tool('import_artifact', next(iter(context['received_artifacts'])), 'received.html')
        def missing(context):
            item = context['available_artifacts'][0]
            return dict(action='delegate', to='qa', goal='Read selected artifact ' + item['id'])
        def grant(context):
            return dict(missing(context), artifact_ids=[context['available_artifacts'][0]['id']])
        def release(context):
            return dict(action='delegate', to='release', goal='Read selected file and prepare usage note',
                        artifact_ids=[context['available_artifacts'][0]['id']])
        def null_report(context):
            return dict(finish(context), report=None)
        actions = negotiation() + [ACCEPT,
            tool('create', 'app.html', '<!doctype html><button onclick="this.textContent=2">1</button>'),
            tool('create', 'records.json', '[{"id":1,"status":"booked"}]'),
            tool('create', 'private.txt', 'PRIVATE_UNDELIVERED'), tool('publish', 'app.html'), delegate, ACCEPT,
            copy, tool('read', 'received.html'), finish,
            missing, grant, ACCEPT, copy, tool('read', 'received.html'),
            tool('create', 'test_isolation.py', "from pathlib import Path\nassert not Path('private.txt').exists()\nprint('isolation checked')"),
            tool('test', 'test_isolation.py'), finish,
            release, ACCEPT, copy, tool('read', 'received.html'),
            tool('create', 'README.md', 'Open app.html in a browser.'), tool('publish', 'README.md'), finish,
            tool('publish', 'records.json'), null_report, finish]
        turn, runner = team.execute(ScriptedClient(actions), goal='Controlled team artifact regression')
        require(turn.status == 'succeeded', str(turn.results))
        require(len([e for e in runner.events if e['kind'] == 'delegated']) == 3, 'four roles not exercised')
        require(sum(e['kind'] == 'invalid_response' and 'artifact_ids' in e['error'] for e in runner.events) == 1,
                'missing handoff was not corrected before delegation')
        require(any(e['kind'] == 'model_request' and (e.get('schema') or {}).get('required') ==
                    ['action', 'text', 'evidence_ids'] for e in runner.events), 'finish correction schema missing')
        for role in ('dev', 'qa', 'release'):
            require(any(e['kind'] == 'tool' and e['role'] == role and e.get('operation') == 'read'
                        and '<button' in e.get('stdout', '') for e in runner.events), 'selected file was not read by ' + role)
        (output / 'first.json').write_text(json.dumps(dict(root=turn.task_id, steps=runner.steps, artifacts=team.artifacts()), indent=2))
    elif phase == 'next':
        team = Team(output / 'team')
        client = ScriptedClient(negotiation() + [ACCEPT, tool('read', 'records.json'),
            tool('update', 'records.json', '[{"id":1,"status":"cancelled"}]'),
            dict(action='clarify', question='What label should the fixture use?')])
        turn, runner = team.execute(client, goal='Extend the previously delivered application')
        require(turn.status == 'waiting', str(turn.results))
        require(any(e.get('stdout') == '[{"id":1,"status":"booked"}]' for e in runner.events), 'previous records not read')
        require('PRIVATE_UNDELIVERED' not in str(client.requests), 'private data leaked')
        row = runner.store.pending()[0]
        (output / 'waiting.json').write_text(json.dumps(dict(root=turn.task_id, request=row['request_id'], steps=runner.steps)))
    elif phase == 'resume':
        team = Team(output / 'team')
        saved = json.loads((output / 'waiting.json').read_text())
        turn, runner = team.execute(ScriptedClient([tool('read', 'records.json'), tool('publish', 'records.json'), finish]),
            request=saved['request'], decision='answer', answer='Controlled regression label')
        require(turn.status == 'succeeded' and turn.task_id == saved['root'], str(turn.results))
        require(runner.steps == saved['steps'] + 3, 'budget reset')
        require(any(e.get('stdout') == '[{"id":1,"status":"cancelled"}]' for e in runner.events), 'paused data lost')
        latest = {}
        for a in team.artifacts().values():
            latest[a['path']] = a['id']
        team.export(list(latest.values()), output / 'export')
        require(not (output / 'export/private.txt').exists(), 'private file exported')
        try:
            team.execute(None, request=saved['request'], decision='answer', answer='repeat')
        except ValueError:
            pass
        else:
            raise RuntimeError('replayed a completed request')
        other = Team.create(output / 'other', ROLES)
        with other.factory()(run_log=other.log, root_task_id=None) as session:
            result = session.call_tool('lead', 'read', 'records.json').results[0]
            require(result.status == 'failed' and 'FileNotFoundError' in result.content, 'cross-team file leak')
        team.close()
        ExecutionSession.restore(other.data['workspace'], other.log, None)
        other.close()
        for workspace in (team.data['workspace'], other.data['workspace']):
            for v in workspace['volumes'].values():
                require(subprocess.run(['docker', 'volume', 'inspect', v], capture_output=True).returncode != 0, 'owned volume left behind')
    else:
        raise ValueError(phase)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--phase', choices=['start', 'next', 'resume'])
    a = p.parse_args()
    if a.phase:
        run_phase(a.output, a.phase)
        return
    a.output.mkdir(parents=True, exist_ok=False)
    report = dict(status='failed', kind='controlled real Docker; no HKGAI', phases=[])
    try:
        for phase in ('start', 'next', 'resume'):
            argv = [sys.executable, __file__, '--output', str(a.output), '--phase', phase]
            result = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', timeout=300)
            (a.output / (phase + '.log')).write_text(result.stdout + result.stderr, encoding='utf-8')
            report['phases'].append(dict(phase=phase, argv=argv, exit_code=result.returncode))
            require(result.returncode == 0, 'Phase failed: ' + phase)
        report['status'] = 'passed'
    finally:
        (a.output / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))

if __name__ == '__main__':
    main()
