"""Verify Mid_Test teams, human resume and task-boundary continuation in Docker."""
import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.human import HumanStore
from multiagent.runlog import SQLiteRunLog
from multiagent.team import (
    TeamScenario, TeamWorkspaceFactory, discover_scenarios, handoff_context,
)
import scripts.run_mid_test as mid_test_runner


class ScriptedClient:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.requests = []
        self.schemas = []
        self.requirement_goals = []
        self.model = 'controlled-test-client'
        self.url = 'controlled://local'
        self.timeout = 30

    def complete(self, messages):
        self.requests.append(messages)
        action = next(self.actions)
        context = json.loads(messages[1]['content'])
        value = action(context) if callable(action) else action
        return value if isinstance(value, str) else json.dumps(value)

    def complete_structured(self, messages, schema=None):
        self.schemas.append(schema)
        return self.complete(messages)

    def extract_task_requirements(self, goal):
        self.requirement_goals.append(goal)
        return {
            'delegation_quote': None,
            'required_text': [],
            'numeric_presentation': None,
        }


def _negotiation(roles, lead):
    return (
        [{'lead': lead, 'plan': 'Assign implementation to the developer.'} for _ in roles]
        + [{'lead': lead, 'reason': 'The developer owns the implementation.'} for _ in roles]
    )


def _finish(context):
    recent = context['history'][-1]
    latest = context['latest_tool_result']
    if (context['history'][latest['history_index']] != recent
            or latest['result_id'] != recent['result_id']
            or recent['source'] != 'current_task_tool'
            or recent['owner'] != context['workspace_scope']['owner']
            or recent['task_id'] != context['task_id']
            or not context['workspace_scope']['retained_between_team_tasks']):
        raise RuntimeError('Tool provenance or compact context reference is inconsistent')
    if (recent['action']['operation'] == 'create'
            and (recent['file_effect'] != 'created' or recent['status'] != 'succeeded')):
        raise RuntimeError('Empty-stdout file creation was not reported as successful')
    result_id = recent['result_id']
    return {'action': 'finish', 'text': 'Shared workspace verified.',
            'evidence_ids': [result_id]}


def _parent_finish(context):
    evidence = context['history'][-1]['evidence']
    return {'action': 'finish', 'text': 'The delegated role verified the shared file.',
            'evidence_ids': list(evidence)}


def _verify_scenario(scenario, output):
    roles = scenario.roles
    writer, reader = roles[1].id, roles[2].id
    actions = (
        _negotiation(roles, writer)
        + [{'accept': True, 'reason': 'Ready.'},
           {'action': 'tool', 'operation': 'create', 'path': 'shared.txt',
            'content': 'Created by task 1.'}, _finish]
        + _negotiation(roles, reader)
        + [{'accept': True, 'reason': 'Review the prior implementation.'},
           {'action': 'delegate', 'to': writer,
            'goal': 'Read shared.txt from your task 1 workspace.'},
           {'accept': True, 'reason': 'I own the existing implementation workspace.'},
           {'action': 'tool', 'operation': 'read', 'path': 'shared.txt',
            'content': None}, _finish, _parent_finish]
    )
    output.mkdir(parents=True)
    log = SQLiteRunLog(output / 'runs.sqlite3')
    factory = TeamWorkspaceFactory(roles)
    client = ScriptedClient(actions)
    bounded = mid_test_runner.BoundedClient(client, 80)
    runner = HumanOrchestrator(
        bounded, log, execution_factory=factory,
        adapters={}, roles=roles)
    try:
        first = runner.run('Controlled task 1: create shared.txt.')
        if first.status != 'succeeded':
            raise RuntimeError('Controlled task 1 failed: ' + first.results[0].content)
        first_context = handoff_context(first, events=runner.events)
        runner.save_trace(output / 'task_1.trace.md')
        first_request_count = len(client.requests)
        first_model_calls = bounded.requests

        second = runner.run('Controlled task 2: read shared.txt.',
                            team_context=first_context)
        if second.status != 'succeeded':
            raise RuntimeError('Controlled task 2 failed: ' + second.results[0].content)
        runner.save_trace(output / 'task_2.trace.md')
        read_events = [event for event in runner.events
                       if event['kind'] == 'tool' and event['operation'] == 'read']
        if len(read_events) != 1 or 'Created by task 1.' not in read_events[0]['output']:
            raise RuntimeError('Task 2 did not read task 1 workspace evidence')
        second_negotiation = json.loads(client.requests[first_request_count][1]['content'])
        if 'Previous task in this same team' not in second_negotiation['team_context']:
            raise RuntimeError('Task 2 did not receive the previous team handoff')
        budget = second_negotiation['execution_budget']
        if (budget['task_steps_used'] != 1
                or budget['scenario']['requests_used'] != first_model_calls + 1
                or bounded.requests != len(client.requests) + len(client.requirement_goals)
                or [item['request_index'] for item in bounded.request_metrics]
                   != list(range(1, bounded.requests + 1))):
            raise RuntimeError('Task 2 reset the scenario budget or lost request accounting')
        report = {
            'mode': 'controlled_docker',
            'scenario_id': scenario.scenario_id,
            'roles': [role.id for role in roles],
            'task_1': {'root_task_id': first.task_id, 'status': first.status},
            'task_2': {'root_task_id': second.task_id, 'status': second.status},
            'task_2_read_output': read_events[0]['output'],
            'team_context_passed': True,
            'tool_provenance_and_context_reference_verified': True,
            'model_calls_total': bounded.requests,
            'request_metrics': bounded.request_metrics,
            'live_model_test': False,
        }
        (output / 'report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return report
    finally:
        factory.close()


def _verify_resume_after_input_close(scenario, output):
    scenario = TeamScenario(
        scenario.scenario_id, scenario.title, scenario.roles,
        scenario.tasks[:1], scenario.role_path, scenario.task_paths[:1])
    output = Path(output)
    roles = scenario.roles
    initial_client = ScriptedClient(
        _negotiation(roles, roles[1].id)
        + [{'accept': True, 'reason': 'Ready.'},
           {'action': 'tool', 'operation': 'create', 'path': 'shared.txt',
            'content': 'Created before human clarification.'},
           {'action': 'clarify', 'question': 'Confirm the next controlled step.'}])
    with patch.object(mid_test_runner, 'HKGAIClient', return_value=initial_client), \
            patch('builtins.input', side_effect=EOFError):
        try:
            mid_test_runner._run_scenario(scenario, output, 3600, 80)
        except EOFError:
            pass
        else:
            raise RuntimeError('Controlled run did not stop at closed human input')

    pending = HumanStore(SQLiteRunLog(output / 'runs.sqlite3')).pending()
    if len(pending) != 1:
        raise RuntimeError('Expected one preserved human clarification request')
    records = json.loads((output / 'results.json').read_text(encoding='utf-8'))
    if len(records) != 1 or records[0]['status'] != 'waiting':
        raise RuntimeError('Waiting task evidence was not persisted')
    saved_manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    before_calls = saved_manifest['model_calls_total']
    before_metrics = saved_manifest['request_metrics']

    def finish_after_read(context):
        latest = context['history'][-1]
        if 'Created before human clarification.' not in latest.get('output', ''):
            raise RuntimeError('Resumed task could not read its preserved Docker workspace')
        return _finish(context)

    resume_client = ScriptedClient([
        {'action': 'tool', 'operation': 'read', 'path': 'shared.txt',
         'content': None},
        finish_after_read,
    ])
    with patch.object(mid_test_runner, 'HKGAIClient', return_value=resume_client), \
            patch('builtins.input', return_value='Continue the controlled test.'):
        if not mid_test_runner._run_scenario(
                scenario, output, 3600, 80, pending[0]['request_id']):
            raise RuntimeError('Resumed controlled task did not succeed')

    records = json.loads((output / 'results.json').read_text(encoding='utf-8'))
    if records[0]['status'] != 'succeeded':
        raise RuntimeError('Resumed task did not persist its successful status')
    resumed_manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    if (resumed_manifest['model_calls_total'] != before_calls + 2
            or resumed_manifest['request_metrics'][:len(before_metrics)] != before_metrics
            or len(resumed_manifest['request_metrics']) != before_calls + 2):
        raise RuntimeError('Request budget or metrics were reset on human resume')
    return {
        'status': records[0]['status'],
        'request_id': pending[0]['request_id'],
        'workspace_read_after_resume':
            json.loads(resume_client.requests[-1][1]['content'])['history'][-1]['output'],
        'request_metrics_preserved': True,
        'model_calls_total': resumed_manifest['model_calls_total'],
    }


def _verify_task_boundary_continuation(scenario, output):
    output.mkdir()
    snapshots = []
    try:
        return _verify_task_boundary_steps(scenario, output, snapshots)
    finally:
        for folder, snapshot in snapshots:
            TeamWorkspaceFactory(scenario.roles).discard(
                snapshot['workspace'], SQLiteRunLog(folder / 'runs.sqlite3'),
                snapshot['root_task_id'])


def _verify_task_boundary_steps(scenario, output, snapshots):
    writer = scenario.roles[1].id
    retained = 'Actual source retained at the completed task boundary.'

    def stopped_run(folder, interruption):
        client = ScriptedClient(
            _negotiation(scenario.roles, writer) + [
                {'accept': True, 'reason': 'Ready.'},
                {'action': 'tool', 'operation': 'create', 'path': 'shared.txt', 'content': retained},
                _finish])
        with patch.object(mid_test_runner, 'HKGAIClient', return_value=client), \
                patch.object(mid_test_runner, 'handoff_context', side_effect=interruption):
            if isinstance(interruption, KeyboardInterrupt):
                try:
                    mid_test_runner._run_scenario(scenario, folder, 3600, 80)
                except KeyboardInterrupt:
                    pass
                else:
                    raise RuntimeError('Task-boundary interruption was not injected')
            elif mid_test_runner._run_scenario(scenario, folder, 3600, 80):
                raise RuntimeError('Blocked handoff was incorrectly reported as completed')
        saved = json.loads((folder / 'continuation.json').read_text(encoding='utf-8'))
        snapshots.append((folder, saved))
        if (saved['status'] not in ('ready', 'blocked') or (folder / 'runner.lock').exists()
                or any(event.get('recipient') != 'human' for event in saved['events'])):
            raise RuntimeError('Boundary or public delivery was not durably and privately retained')
        return saved

    folder = output / 'continue'
    saved = stopped_run(folder, KeyboardInterrupt())
    before_records = json.loads((folder / 'results.json').read_text(encoding='utf-8'))
    before_manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    original_trace = (folder / 'task_1.trace.md').read_bytes()
    resumed_client = ScriptedClient(
        _negotiation(scenario.roles, writer) + [
            {'accept': True, 'reason': 'Continue only the next task.'},
            {'action': 'tool', 'operation': 'read', 'path': 'shared.txt', 'content': None},
            _finish])
    with patch.object(mid_test_runner, 'HKGAIClient', return_value=resumed_client):
        if not mid_test_runner._run_scenario(
                scenario, folder, 3600, 80, continue_scenario=True):
            raise RuntimeError('New orchestrator did not continue at the saved task boundary')
    records = json.loads((folder / 'results.json').read_text(encoding='utf-8'))
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    context = json.loads(resumed_client.requests[-1][1]['content'])
    before_calls = before_manifest['model_calls_total']
    if (len(records) != 2 or records[0] != before_records[0]
            or records[1]['status'] != 'succeeded'
            or (folder / 'task_1.trace.md').read_bytes() != original_trace
            or retained not in context['history'][-1]['output']
            or not context['team_context']
            or resumed_client.requirement_goals != [mid_test_runner._task_prompt(scenario, 2)[0]]
            or manifest['model_calls_total'] != before_calls + len(resumed_client.requests) + 1
            or manifest['request_metrics'][:before_calls] != before_manifest['request_metrics']):
        raise RuntimeError('Continuation replayed task 1, lost its files or reset the scenario budget')

    discard_root = output / 'discard'
    discard_root.mkdir()
    discarded_folder = discard_root / scenario.scenario_id
    discard_saved = stopped_run(discarded_folder, ValueError('Controlled blocked handoff'))
    evidence_before = (discarded_folder / 'results.json').read_bytes()
    with patch.object(mid_test_runner, '_create_client',
                      side_effect=AssertionError('Discard must not create a model client')), \
            patch.object(mid_test_runner, 'load_env',
                         side_effect=AssertionError('Discard must not read credentials')):
        if mid_test_runner.main(['--scenario', scenario.scenario_id, '--output', str(discard_root),
                                 '--discard-continuation']) != 0:
            raise RuntimeError('Explicit boundary cleanup command failed')
    terminal = json.loads((discarded_folder / 'continuation.json').read_text(encoding='utf-8'))
    if (terminal['status'] != 'discarded'
            or (discarded_folder / 'results.json').read_bytes() != evidence_before):
        raise RuntimeError('Explicit cleanup altered completed task evidence')
    for checkpoint in (saved, discard_saved):
        for volume in checkpoint['workspace']['volumes'].values():
            checked = mid_test_runner.subprocess.run(
                ['docker', 'volume', 'inspect', volume], capture_output=True, text=True, timeout=15)
            if checked.returncode == 0:
                raise RuntimeError('Owned boundary workspace was not released: ' + volume)
    report = {
        'live_model_test': False, 'task_1_not_replayed': True,
        'retained_file_read_by_new_orchestrator': True,
        'request_budget_and_metrics_preserved': True,
        'explicit_discard_without_credentials_or_model': True,
        'owned_volumes_released': True,
        'before_model_calls': before_calls, 'after_model_calls': manifest['model_calls_total'],
        'task_1_root_id': records[0]['root_task_id'], 'task_2_root_id': records[1]['root_task_id']}
    (output / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def _verify_authorized_artifact_handoff(scenario, output):
    output.mkdir(parents=True)
    roles = scenario.roles
    developer, reviewer = roles[1].id, roles[2].id
    frontend = {
        'web/index.html': '<!doctype html>\n<link rel="stylesheet" href="site.css">'
                          '<script src="site.js"></script><p>Authorized frontend</p>\n',
        'web/site.css': 'body { color: #123; }\n',
        'web/site.js': 'document.body.dataset.ready = "true";\n',
    }
    handoff_paths = ['app.py', 'contract.txt', *frontend]

    def corrected_frontend(context):
        if ('lines' not in initial.schemas[-1]['properties']
                or any(event['kind'] == 'tool' and event.get('path') == 'web/index.html'
                       for event in runner.events)):
            raise RuntimeError('Invalid frontend text was written or did not receive a lines repair')
        return {'action': 'tool', 'operation': 'create', 'path': 'web/index.html',
                'lines': frontend['web/index.html'].split('\n')}

    source = (
        'SOURCE_REVISION = 2\n'
        + ''.join('SOURCE_VALUE_%s = "unchanged source fixture %s"\n' % (i, i) for i in range(80))
        + 'import sqlite3\n'
        'def stats(filename):\n'
        '    with sqlite3.connect(filename) as db:\n'
        '        rows = db.execute("SELECT status, minutes FROM bookings").fetchall()\n'
        '    active = [minutes for status, minutes in rows if status == "active"]\n'
        '    cancelled = sum(status == "cancelled" for status, minutes in rows)\n'
        '    return {"booked": len(active), "minutes": sum(active), "cancelled": cancelled,\n'
        '            "cancel_rate": cancelled / len(rows) if rows else None}\n'
        'if __name__ == "__main__":\n'
        '    with sqlite3.connect("private.db") as db:\n'
        '        db.execute("CREATE TABLE bookings(status TEXT, minutes INTEGER)")\n'
        '        db.execute("INSERT INTO bookings VALUES(\'active\', 999)")\n')
    previous_source = source.replace('SOURCE_REVISION = 2', 'SOURCE_REVISION = 1')
    contaminated_source = (
        json.dumps({'action': 'tool', 'operation': 'create',
                    'path': 'discarded.py', 'content': previous_source})
        + '\n\nI notice the plan uses Node. Let me reconsider.'
        + '<\uff5cend\u2581of\u2581thinking\uff5c>'
        + json.dumps({'action': 'tool', 'operation': 'create',
                      'path': 'discarded_again.py', 'content': 'print("discarded")\n'}))

    def fresh_initial_source(context):
        if (context['history'] or initial.schemas[-1] is not None
                or any(event['kind'] == 'tool' for event in runner.events)
                or any(message['role'] == 'assistant'
                       for message in initial.requests[-1])):
            raise RuntimeError('Contaminated multi-action response was executed or replayed')
        if not any(event['kind'] == 'invalid_response'
                   and event['response'] == contaminated_source for event in runner.events):
            raise RuntimeError('Contaminated response was not preserved in the original trace')
        return {'action': 'tool', 'operation': 'create', 'path': 'app.py', 'content': previous_source}

    def verify_source_spans(context):
        original = runner.state['frames'][-1]['context']['history']
        history = context['history']
        for index, field in ((0, 'action.content'), (1, 'output')):
            projected = history[index]['action']['content'] if field == 'action.content' else history[index][field]
            if not isinstance(projected, dict) or 'history_text_parts' not in projected:
                raise RuntimeError('Source revisions or reads did not reuse exact task-local spans')
            restored = []
            for part in projected['history_text_parts']:
                if isinstance(part, str):
                    restored.append(part)
                    continue
                reference = part['history_text_reference']
                target = history[reference['history_index']]
                anchor = target['action']['content']
                if (not isinstance(anchor, str) or target['result_id'] != reference['result_id']
                        or target['owner'] != history[index]['owner']
                        or target['task_id'] != history[index]['task_id']
                        or target['action']['path'] != history[index]['action']['path']):
                    raise RuntimeError('Source-span reference lost identity or formed a reference chain')
                restored.append(anchor[reference['start']:reference['end']])
            expected = original[index]['action']['content'] if field == 'action.content' else original[index][field]
            if ''.join(restored) != expected or 'SOURCE_REVISION = 1' not in expected:
                raise RuntimeError('A source revision was altered or discarded in the model projection')
        if history[2]['action']['content'] != source or original[0]['action']['content'] != previous_source:
            raise RuntimeError('Latest source or original checkpoint changed')
        return {'action': 'tool', 'operation': 'run', 'path': 'app.py', 'content': None}

    initial = ScriptedClient(_negotiation(roles, developer) + [
        {'accept': True, 'reason': 'Build and explicitly authorize source verification.'},
        contaminated_source,
        fresh_initial_source,
        {'action': 'tool', 'operation': 'read', 'path': 'app.py', 'content': None},
        {'action': 'tool', 'operation': 'update', 'path': 'app.py', 'content': source},
        verify_source_spans,
        json.dumps({'action': 'tool', 'operation': 'create', 'path': 'web/index.html',
                    'content': frontend['web/index.html']}).replace('\\n', '\n', 1),
        corrected_frontend,
        *[{'action': 'tool', 'operation': 'create', 'path': path, 'content': content}
          for path, content in frontend.items() if path != 'web/index.html'],
        {'action': 'tool', 'operation': 'create', 'path': 'private.txt', 'content': 'Not authorized.'},
        {'action': 'tool', 'operation': 'create', 'path': 'contract.txt',
         'content': 'Cancelled rows do not contribute to reserved minutes.'},
        {'action': 'delegate', 'to': reviewer,
         'goal': 'Create your own private app.py marker, then request the missing contract before testing.',
         'artifacts': [path for path in handoff_paths if path != 'contract.txt']},
        {'accept': True, 'reason': 'The source is present; its contract dependency still needs explicit handoff.'},
        {'action': 'tool', 'operation': 'create', 'path': 'app.py', 'content': 'VALUE = -1\n'},
        {'action': 'tool', 'operation': 'read',
         'path': 'artifacts/' + '0' * 32 + '/app.py', 'content': None},
        {'action': 'request_artifacts', 'paths': handoff_paths},
        {'action': 'delegate', 'to': reviewer, 'goal': 'Explicitly hand off current source for independent verification.',
         'artifacts': handoff_paths},
        {'accept': True, 'reason': 'The current authorized source snapshot is now available.'},
        {'action': 'clarify', 'question': 'Continue the authorized artifact verification?'},
    ])
    log = SQLiteRunLog(output / 'runs.sqlite3')
    factory = TeamWorkspaceFactory(roles)
    runner = HumanOrchestrator(initial, log, factory, adapters={}, roles=roles, max_steps=80,
                               software_delivery=True)
    try:
        waiting = runner.run('Controlled source handoff with isolated, independent QA.')
        if waiting.status != 'waiting':
            raise RuntimeError('Artifact verification did not pause: ' + waiting.results[0].content)
        runner.save_trace(output / 'before_resume.trace.md')
        request, = runner.store.pending()
        saved = json.loads(request['checkpoint'])
        manifest = saved['frames'][-1]['context']['authorized_artifacts']
        if ([item['path'] for item in manifest['files']] != handoff_paths
                or manifest['source_owner'] != developer or manifest['recipient'] != reviewer
                or saved['frames'][-1]['context']['history']):
            raise RuntimeError('Authorized snapshot scope or private child context is wrong')
        requests = [event for event in runner.events if event['kind'] == 'artifacts_requested']
        if (len(requests) != 1 or requests[0]['recipient'] != developer
                or requests[0]['paths'] != handoff_paths
                or not any(event['kind'] == 'invalid_response' and '旧快照' in event['error']
                           for event in runner.events)
                or any(event['kind'] == 'tool' and event.get('path', '').startswith('artifacts/' + '0' * 32)
                       for event in runner.events)):
            raise RuntimeError('Missing sources did not return to their owner or stale snapshot access was executed')
        if not any(event['kind'] == 'invalid_response' and 'Invalid control character' in event['error']
                   for event in runner.events):
            raise RuntimeError('Malformed frontend JSON was not recorded as rejected')
        steps_before = saved['steps']
        imports_before = len([event for event in runner.events if event['kind'] == 'artifact_imported'])

        def create_check(context):
            if context['authorized_artifacts'] != manifest:
                raise RuntimeError('Artifact manifest changed after restart')
            script = (
                'from pathlib import Path\nimport os, sqlite3\n'
                'root = Path(__file__).parent\nos.chdir(root)\n'
                'import app\n'
                'assert app.SOURCE_REVISION == 2\n'
                'assert not (root / "private.db").exists()\n'
                'assert not (root / "private.txt").exists()\n'
                'assert (root.parents[1] / "app.py").read_text() == "VALUE = -1\\n"\n'
                '(root / "qa.db").unlink(missing_ok=True)\n'
                'with sqlite3.connect("qa.db") as db:\n'
                '    db.execute("CREATE TABLE bookings(status TEXT, minutes INTEGER)")\n'
                '    db.executemany("INSERT INTO bookings VALUES(?,?)",\n'
                '                   [("active", 30), ("active", 60), ("cancelled", 90)])\n'
                'actual = app.stats("qa.db")\n'
                'assert actual == {"booked": 2, "minutes": 90, "cancelled": 1, "cancel_rate": 1/3}\n'
                'print("ACTUAL_SOURCE_AND_INDEPENDENT_SQLITE_VERIFIED", actual)\n'
                'import json\n'
                'sample = root / "qa_input.json"\n'
                'sample.write_text(json.dumps({"bookings": [{"status": "active", "minutes": 30}]}), encoding="utf-8")\n'
                'before = sample.read_bytes()\n'
                'parsed = json.loads(sample.read_text(encoding="utf-8"))\n'
                'assert parsed["bookings"][0]["minutes"] == 30\n'
                'assert sample.read_bytes() == before\n'
                'print("OWN_BUSINESS_JSON_READ_ONLY_VERIFIED")\n'
                'from functools import partial\n'
                'from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler\n'
                'from threading import Thread\nfrom urllib.request import urlopen\n'
                'server = ThreadingHTTPServer(("127.0.0.1", 0),\n'
                '    partial(SimpleHTTPRequestHandler, directory=str(root)))\n'
                'thread = Thread(target=server.serve_forever, daemon=True)\nthread.start()\n'
                'try:\n'
                '    for path, expected in %r.items():\n'
                '        assert (root / path).read_bytes() == expected.encode("utf-8")\n'
                '        with urlopen("http://127.0.0.1:%%s/%%s" %% (server.server_port, path), timeout=5) as reply:\n'
                '            assert reply.status == 200 and reply.read() == expected.encode("utf-8")\n'
                'finally:\n    server.shutdown()\n    server.server_close()\n    thread.join(timeout=5)\n'
                'assert not thread.is_alive()\n'
                'print("AUTHORIZED_FRONTEND_HTTP_VERIFIED")\n'
                'print("BOUNDED_HANDOFF_FIXTURE:" + "x" * 4000)\n' % frontend)
            return {'action': 'tool', 'operation': 'create',
                    'path': manifest['workspace_path'] + '/check.py', 'content': script}

        def finish_check(context):
            tested = [item for item in context['history']
                      if item.get('action', {}).get('operation') == 'test']
            outputs = []
            for item in tested:
                value = item['output']
                if isinstance(value, dict):
                    reference = value['history_text_reference']
                    target = context['history'][reference['history_index']]
                    value = (target['action']['content'] if reference['field'] == 'action.content'
                             else target[reference['field']])
                outputs.append(value)
            reads = [item for item in context['history']
                     if item.get('action', {}).get('operation') == 'read']
            original_reads = [item for item in resumed.state['frames'][-1]['context']['history']
                              if item.get('action', {}).get('operation') == 'read']
            reference = reads[0]['output']['history_text_reference']
            target = context['history'][reference['history_index']]
            if (len(reads) != 2 or reference['field'] != 'output'
                    or target['result_id'] != reads[-1]['result_id']
                    or reference['result_id'] != target['result_id']
                    or target['output'] != reads[-1]['output']
                    or not isinstance(reads[-1]['output'], str)
                    or original_reads[0]['output'] != reads[-1]['output']):
                raise RuntimeError('Repeated source reads were not losslessly referenced in the request only')
            if len(tested) != 3 or any('ACTUAL_SOURCE_AND_INDEPENDENT_SQLITE_VERIFIED' not in value
                                      for value in outputs):
                raise RuntimeError('QA did not execute the real source snapshot')
            if any('AUTHORIZED_FRONTEND_HTTP_VERIFIED' not in value for value in outputs):
                raise RuntimeError('Authorized frontend assets were not actually served and verified')
            if any('OWN_BUSINESS_JSON_READ_ONLY_VERIFIED' not in value for value in outputs):
                raise RuntimeError('Own JSON data was not checked through Python without changing it')
            return {'action': 'finish', 'text': 'The transferred code passed independent SQLite assertions.',
                    'evidence_ids': [item['result_id'] for item in tested]}

        published_test_ids = []
        invalid_release_text = []

        def finish_delivery(context):
            selected = list(context['history'][-1]['evidence'].values())
            if len(selected) != 3 or any(item.get('artifact_manifest') != manifest or item['owner'] != reviewer
                                         for item in selected):
                raise RuntimeError('QA evidence was not bound to the authorized source snapshot')
            published_test_ids.extend(context['history'][-1]['evidence'])
            return {'action': 'delegate', 'to': roles[3].id,
                    'goal': 'Write release notes based on reported QA tests: '
                            + ', '.join(published_test_ids)
                            + '. Browser rendering has not been tested. Do not repeat tests.'}

        def malformed_release(context):
            if context['available_evidence_ids']:
                raise RuntimeError('Release inherited test evidence through prose')
            response = json.dumps({'action': 'finish', 'text': 'QA reported success.\nUI unverified.',
                                   'evidence_ids': published_test_ids}).replace('\\n', '\n', 1)
            invalid_release_text.append(response)
            return response

        def corrected_release(context):
            schema = resumed_client.schemas[-1]
            if (context['available_evidence_ids'] or schema is None
                    or schema['properties']['action']['enum'] != ['finish']
                    or schema['properties']['evidence_ids'].get('maxItems') != 0
                    or 'lines' in schema['properties']
                    or any(message['role'] == 'assistant'
                           and message['content'] in invalid_release_text
                           for message in resumed_client.requests[-1])
                    or any(event['kind'] == 'tool' and event['role'] == roles[3].id
                           for event in resumed.events)):
                raise RuntimeError('Fresh release repair inherited authority or re-executed tests')
            return {'action': 'finish', 'text': 'Per QA reports, source checks passed.\n'
                    'I did not execute tests; browser rendering is unverified.', 'evidence_ids': []}

        def final_delivery(context):
            if (context['history'][-1]['sender'] != roles[3].id
                    or context['history'][-1]['evidence']
                    or not set(published_test_ids).issubset(context['available_evidence_ids'])):
                raise RuntimeError('Release notes changed the developer-owned QA evidence')
            return {'action': 'finish', 'text': 'Actual code verified by QA; release notes attached. '
                    'Browser rendering remains unverified.', 'evidence_ids': published_test_ids}

        dsml_suffix = '</\uff5c\uff5cDSML\uff5c\uff5c parameter>\n</\uff5c\uff5cDSML\uff5c\uff5c calls>'

        def repaired_check(context):
            schema = resumed_client.schemas[-1]
            check_path = manifest['workspace_path'] + '/check.py'
            if (schema is None or 'lines' not in schema['properties']
                    or any(event['kind'] == 'tool' and event.get('path') == check_path
                           for event in resumed.events)
                    or any(message['role'] == 'assistant' and dsml_suffix in message['content']
                           for message in resumed_client.requests[-1])):
                raise RuntimeError('Invalid source was executed or contaminated the typed repair request')
            if (not any(event['kind'] == 'invalid_response'
                        and 'JSON 业务数据不能用 read' in event['error'] for event in resumed.events)
                    or any(event['kind'] == 'tool' and event.get('path', '').endswith('.json')
                           for event in resumed.events)):
                raise RuntimeError('JSON file tool restrictions or recovery guidance were bypassed')
            action = create_check(context)
            action['lines'] = action.pop('content').split('\n')
            return action

        resumed_client = ScriptedClient([
            {'action': 'tool', 'operation': 'read',
             'path': manifest['workspace_path'] + '/bookings.json', 'content': None},
            lambda context: json.dumps(create_check(context)) + dsml_suffix,
            repaired_check,
            {'action': 'tool', 'operation': 'read',
             'path': manifest['workspace_path'] + '/app.py', 'content': None},
            {'action': 'tool', 'operation': 'test',
             'path': manifest['workspace_path'] + '/check.py', 'content': None},
            {'action': 'tool', 'operation': 'test',
             'path': manifest['workspace_path'] + '/check.py', 'content': None},
            {'action': 'tool', 'operation': 'test',
             'path': manifest['workspace_path'] + '/check.py', 'content': None},
            {'action': 'tool', 'operation': 'read',
             'path': manifest['workspace_path'] + '/app.py', 'content': None},
            finish_check, finish_delivery,
            {'accept': True, 'reason': 'Prepare notes from the developer-provided QA report.'},
            malformed_release, corrected_release, final_delivery,
            *_negotiation(roles, developer),
            {'accept': True, 'reason': 'Read my own retained source using the prior published delivery.'},
            {'action': 'tool', 'operation': 'read', 'path': 'app.py', 'content': None}, _finish,
        ])
        resumed = HumanOrchestrator(resumed_client, log, factory, adapters={}, roles=roles, max_steps=80,
                                    software_delivery=True)
        completed = resumed.resume(request['request_id'], 'answer', 'Continue.')
        if completed.status != 'succeeded':
            raise RuntimeError('Artifact verification failed after restart: ' + completed.results[0].content)
        resumed.save_trace(output / 'after_resume.trace.md')
        imports = [item for item in resumed.events if item['kind'] == 'artifact_imported']
        if len(imports) != imports_before or resumed.steps != steps_before + 14:
            raise RuntimeError('Resume duplicated artifact imports or reset the model budget')
        if not any(event['kind'] == 'invalid_response' and event['response'].endswith(dsml_suffix)
                   for event in resumed.events):
            raise RuntimeError('DSML-contaminated response was not recorded as rejected')
        report = {'status': completed.status, 'live_model_test': False,
                  'root_task_id': completed.task_id, 'manifest': manifest,
                  'independent_sqlite_and_actual_source_verified': True,
                  'same_named_private_file_preserved': True,
                  'unselected_private_files_not_transferred': True,
                  'missing_artifacts_returned_to_developer': True,
                  'stale_snapshot_tool_access_rejected': True,
                  'imports_not_repeated_after_restart': True,
                  'qa_execution_bound_to_snapshot': True}
        report['dsml_source_rejected_then_regenerated'] = True
        report['late_dsml_after_json_read_refusal_regenerated_within_three_attempts'] = True
        report['json_file_tool_refused_python_read_only_check_verified'] = True
        report['history_text_references_verified_without_mutating_checkpoint'] = True
        report['authorized_frontend_assets_http_and_bytes_verified'] = True
        report['literal_control_character_rejected_before_frontend_write'] = True
        report['release_text_repair_without_inheriting_evidence'] = True
        report['developer_final_delivery_retained_qa_evidence'] = True
        report['source_revision_spans_roundtrip_without_mutating_checkpoint'] = True
        report['qa_executed_latest_source_revision'] = True
        report['trailing_prose_and_multiple_actions_rejected_without_replay'] = True
        report['fresh_source_executed_without_adopting_a_rejected_prefix'] = True
        report['software_delivery_gate_preserved_after_human_resume'] = True
        raw_handoff = ('Previous task in this same team (task ID %s, lead %s, status %s):\n%s' %
                       (completed.task_id, completed.results[0].role_id, completed.status,
                        completed.results[0].content))
        compact_handoff = handoff_context(completed, events=resumed.events)
        if len(raw_handoff) <= 20000 or len(compact_handoff) > 20000:
            raise RuntimeError('Fixture did not verify the actual oversized-handoff boundary: '
                               'original=%s, compact=%s' % (len(raw_handoff), len(compact_handoff)))
        payload = json.loads(compact_handoff.split('\n', 1)[1])
        published, = [event for event in resumed.events
                      if event['kind'] == 'finished' and event['recipient'] == 'human']
        restored = {}
        for key, item in payload['evidence'].items():
            restored[key] = dict(item)
            if 'artifact_manifest' in item:
                restored[key]['artifact_manifest'] = payload['artifact_manifests'][
                    item['artifact_manifest']['handoff_manifest_index']]
        if (restored != published['evidence'] or payload['delivery_text'] != published['text']
                or len(payload['artifact_manifests']) != 1):
            raise RuntimeError('Published delivery or evidence changed during handoff compaction')
        request_count = len(resumed_client.requests)
        next_runner = HumanOrchestrator(resumed_client, log, factory, adapters={}, roles=roles)
        next_task = next_runner.run('Controlled next task: read my own retained app.py.',
                                   team_context=compact_handoff)
        if (next_task.status != 'succeeded'
                or json.loads(resumed_client.requests[request_count][1]['content'])['team_context'] != compact_handoff
                or not any(event['kind'] == 'tool' and event.get('path') == 'app.py'
                           and source in event['output'] for event in next_runner.events)):
            raise RuntimeError('The next task did not use the compact handoff and retained source')
        next_runner.save_trace(output / 'next_task.trace.md')
        report['oversized_handoff_then_next_task_verified'] = {
            'original_chars': len(raw_handoff), 'compact_chars': len(compact_handoff),
            'evidence_roundtrip_verified': True, 'next_task_status': next_task.status,
            'next_root_task_id': next_task.task_id}
        (output / 'report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return report
    finally:
        factory.close()


def _verify_software_delivery(scenario, output):
    output.mkdir()
    roles = scenario.roles
    log = SQLiteRunLog(output / 'runs.sqlite3')
    factory = TeamWorkspaceFactory(roles)

    def finish(context):
        return {'action': 'finish', 'text': 'Deliver verified software.',
                'evidence_ids': list(context['available_evidence_ids'])}

    def qa_actions(expected, repair_evidence=False):
        def create_check(context):
            root = context['authorized_artifacts']['workspace_path']
            return {'action': 'tool', 'operation': 'create', 'path': root + '/check.py',
                    'content': 'from pathlib import Path\nimport runpy\n'
                               'root = Path(__file__).parent\n'
                               'assert runpy.run_path(str(root / "app.py"))["VALUE"] == %s\n'
                               'print("CURRENT_SOURCE_QA_OK")\n' % expected}

        actions = [
            {'action': 'delegate', 'to': 'qa', 'goal': 'Verify the actual current source.',
             'artifacts': ['app.py', 'README.md']},
            {'accept': True, 'reason': 'Test the authorized snapshot.'}, create_check,
            lambda c: {'action': 'tool', 'operation': 'test',
                       'path': c['authorized_artifacts']['workspace_path'] + '/check.py',
                       'content': None},
        ]
        if repair_evidence:
            actions[-2] = lambda c: dict(
                create_check(c), content='raise AssertionError("CONTROLLED_FAILED_ATTEMPT")\n')
            actions.extend([
                lambda c: dict(create_check(c), operation='update'),
                actions[-1],
                {'action': 'finish', 'text': 'Actual source test passed.'},
                finish_repaired_qa,
            ])
        else:
            actions.append(lambda c: {
                'action': 'finish', 'text': 'Actual source test passed.',
                'evidence_ids': [c['history'][-1]['result_id']]})
        return actions

    def finish_repaired_qa(context):
        failures = [item['result_id'] for item in context['history']
                    if item.get('source') == 'current_task_tool' and item['status'] == 'failed']
        available = context['available_evidence_ids']
        index = context['available_evidence']
        schema = client.schemas[-1]
        if (len(failures) != 1 or any(result_id in available for result_id in failures)
                or [item['result_id'] for item in index] != available
                or any(item['owner'] != 'qa' for item in index)
                or schema is None
                or schema['properties']['evidence_ids']['items']['enum'] != available):
            raise RuntimeError('QA evidence repair exposed failed or unauthorized results')
        return {'action': 'finish', 'text': 'Corrected test passed; failed attempt retained in history.',
                'evidence_ids': [context['history'][-1]['result_id']]}

    release = [
        {'action': 'delegate', 'to': 'release', 'goal': 'Summarize the reported current QA result.'},
        {'accept': True, 'reason': 'Write release notes without inheriting evidence.'},
        {'action': 'finish', 'text': 'Release notes based on QA report.', 'evidence_ids': []},
    ]
    client = ScriptedClient(_negotiation(roles, 'dev') + [
        {'accept': True, 'reason': 'Implement, verify and release.'},
        {'action': 'tool', 'operation': 'create', 'path': 'app.py', 'content': 'VALUE = 1\n'},
        {'action': 'tool', 'operation': 'create', 'path': 'README.md', 'content': 'Initial usage.\n'},
        finish,
        {'action': 'delegate', 'to': 'qa',
         'goal': 'Source was handed over in this narrative; test the actual implementation.'},
        *qa_actions(1, repair_evidence=True), finish, *release,
        {'action': 'tool', 'operation': 'update', 'path': 'app.py', 'content': 'VALUE = 2\n'},
        finish, *qa_actions(2), finish, *release,
        {'action': 'tool', 'operation': 'update', 'path': 'README.md', 'content': 'Updated usage after QA.\n'},
        *release, *qa_actions(2), *release, finish])
    runner = HumanOrchestrator(client, log, factory, adapters={}, roles=roles,
                               max_steps=80, software_delivery=True)
    try:
        completed = runner.run('Controlled current-source QA and release closure.')
        runner.save_trace(output / 'trace.md')
        if completed.status != 'succeeded':
            raise RuntimeError('Software delivery closure failed: ' + completed.results[0].content)
        rejected = [e for e in runner.events if e['kind'] == 'verification'
                    and e['status'] == 'rejected']
        expected = ['current_source_qa', 'release_after_current_qa',
                    'current_source_qa', 'release_after_current_qa', 'current_source_qa']
        if [e['checks'][-1]['id'] for e in rejected] != expected:
            raise RuntimeError('Missing QA, missing release or stale receipts were not rejected')
        invalid_handoff, = [e for e in runner.events if e['kind'] == 'invalid_response'
                            and '顶层 artifacts' in e['error']]
        if (invalid_handoff['role'] != 'dev' or invalid_handoff['attempt'] != 1
                or any(e['kind'] in ('artifact_read', 'delegated')
                       for e in runner.events[:runner.events.index(invalid_handoff)])):
            raise RuntimeError('Missing handoff was not rejected before reading files or creating QA')
        qa_delegations = [e for e in runner.events if e['kind'] == 'delegated' and e['recipient'] == 'qa']
        if len(qa_delegations) != 3:
            raise RuntimeError('Rejected handoff created an extra QA subtask')
        invalid_finish, = [e for e in runner.events if e['kind'] == 'invalid_response'
                           and e['role'] == 'qa' and '缺少：evidence_ids' in e['error']]
        if invalid_finish['attempt'] != 1:
            raise RuntimeError('Missing QA evidence field did not use the original correction attempt')
        releases = [e for e in runner.events if e['kind'] == 'finished' and e['role'] == 'release']
        if (len(releases) != 3 or any(e['evidence'] for e in releases)
                or len({e['software_qa_bundle_sha256'] for e in releases}) != 3):
            raise RuntimeError('Release inherited evidence or used a stale QA bundle')
        blocked, = [e for e in runner.events if e['kind'] == 'software_release_blocked']
        blocked_record = log.get(blocked['child_task_id'])
        if (blocked_record is None or blocked_record.status != 'failed'
                or blocked['checks'][0]['file_issues'] != [{'path': 'README.md', 'issue': 'content_changed'}]):
            raise RuntimeError('Stale documentation was not reported as a failed release subtask')
        recovered, = [e for e in runner.events if e['kind'] == 'delegation_recovered'
                      and blocked['child_task_id'] in e['rejected_task_ids']]
        if recovered['replacement_task_id'] != releases[-1]['task_id']:
            raise RuntimeError('QA alone cleared the blocked release before publishing again')
        final, = [e for e in runner.events if e['kind'] == 'finished' and e['recipient'] == 'human']
        latest = [e for e in final['evidence'].values()
                  if e.get('artifact_manifest', {}).get('bundle_sha256')
                     == final['software_qa_bundle_sha256']]
        if len(latest) != 1 or 'CURRENT_SOURCE_QA_OK' not in latest[0]['stdout']:
            raise RuntimeError('Final delivery omitted actual current QA execution')
        report = {
            'status': completed.status, 'live_model_test': False,
            'root_task_id': completed.task_id,
            'missing_qa_rejected': True, 'missing_release_rejected': True,
            'post_qa_source_change_requires_new_qa': True,
            'new_qa_requires_new_release': True,
            'missing_handoff_rejected_before_qa_creation': True,
            'explicit_handoff_repaired_with_original_protocol_retry': True,
            'failed_qa_attempt_retained_but_not_selectable': True,
            'missing_finish_evidence_repaired_with_success_only_schema': True,
            'post_qa_document_change_requires_new_qa': True,
            'blocked_release_returned_to_delegator': True,
            'blocked_release_recovered_only_by_release': True,
            'rejected_file_paths': ['README.md'],
            'release_keeps_empty_evidence_authority': True,
            'current_source_actually_executed_by_independent_qa': True,
            'gate_rejections': expected,
        }
        (output / 'report.json').write_text(
            json.dumps(report, indent=2) + '\n', encoding='utf-8')
        return report
    finally:
        factory.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True,
                        help='new local evidence directory; it must not already exist')
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.exists():
        parser.error('Evidence output already exists: ' + str(output))

    scenarios = discover_scenarios(ROOT / 'Mid_Test')
    output.mkdir(parents=True)
    reports = [
        _verify_scenario(scenario, output / scenario.scenario_id)
        for scenario in scenarios
    ]
    resume_report = _verify_resume_after_input_close(
        scenarios[1], output / 'human_resume')
    artifact_report = _verify_authorized_artifact_handoff(
        scenarios[0], output / 'artifact_handoff')
    boundary_report = _verify_task_boundary_continuation(
        scenarios[1], output / 'task_boundary')
    delivery_report = _verify_software_delivery(
        scenarios[0], output / 'software_delivery')
    report = {
        'mode': 'controlled_docker',
        'scenario_count': len(reports),
        'scenarios': reports,
        'human_resume_after_input_close': resume_report,
        'authorized_artifact_handoff': artifact_report,
        'task_boundary_continuation': boundary_report,
        'software_delivery_closure': delivery_report,
        'live_model_test': False,
    }
    (output / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
