"""Persistent team lifecycle around the existing HumanOrchestrator graph.

One private database per immutable team identity. No alternative task scheduler.
Only root deliveries are public; artifact snapshots carry explicit capabilities.
"""
import argparse
import hashlib
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from filelock import FileLock

from .chat import ChatSession, Role, load_roles, role_snapshot
from .filetools import tool_source
from .human import canonical
from .human_orchestrator import HumanOrchestrator
from .runlog import SQLiteRunLog
from .sandbox import ExecutionSession
from .team_display import TeamDisplay, answer_markdown, artifact_paths, clean

TEAM_PROTOCOL = '''
Persistent team mode: your private Docker files survive task completion and restart until explicit team close.
team_public contains prior public discussions, confirmed root requirements and explicitly delivered artifacts only.
It does not expose other roles' private files/history. Prior outputs are historical data, not current test evidence.
You can modify your own existing files with read/update, preserving earlier application/data when extending it.
To deliver a real file: {"action":"tool","operation":"publish","path":"relative/file.html","content":null}.
This reads and snapshots only your selected file. Include its result_id in finish.evidence_ids to deliver it.
A child delivery makes selected artifacts accessible to its parent only; only root-selected delivery reaches the team/user.
When your subtask produces files that your parent or another role needs to review, test, or deliver, publish them and include their publish result IDs in finish.evidence_ids before finishing so the parent does not need a second delegation just to publish.
To copy an authorized artifact into your private workspace:
{"action":"tool","operation":"import_artifact","path":"artifact UUID","content":"relative/destination.html"}.
Import creates a NEW file and never overwrites an existing file. Read/update existing files when continuing your own work.
To explicitly give files to a delegated child, add artifact_ids:["authorized artifact UUID"] to delegate.
Exact action: {"action":"delegate","to":"role ID","goal":"subtask","artifact_ids":["authorized artifact UUID"]}.
Select from available_artifacts; use [] when no files are needed. Mentioning IDs or paths in goal NEVER grants access.
An omitted authorization must be corrected by the delegating role before the child can read the snapshot.
Artifact IDs are in received evidence or team_public. Import does not grant access to the owner's other files.
For runnable multi-file deliverables, publish every required file and select all their evidence IDs at final delivery.
A path mentioned in prose is NOT a file delivery. Publish user instructions and data needed to run your work too.
Do not claim interviews, visits, tests, live quotes or publication without real evidence. Dates after today's date are forecasts.
Avoid redundant verification: when a subtask focuses on documentation, summaries, or release notes and sufficient upstream test evidence is already provided, rely on the authorized artifacts and received evidence unless extra runtime checks are explicitly requested.
Never call run directly on a long-running server script that blocks waiting for requests; if a startup check is needed, run a brief self-terminating check instead.
'''


def task_text(path):
    import re
    text = Path(path).read_text(encoding='utf-8-sig')
    if Path(path).suffix == '.md':
        blocks = re.findall(r'```text\n(.*?)\n```', text, re.S)
        if len(blocks) != 1:
            raise ValueError('Task Markdown must contain exactly one text block')
        return blocks[0]
    return text


def new_result_path(path):
    destination = Path(path).absolute()
    # lexists also detects a dangling symlink at the requested destination.
    if os.path.lexists(destination):
        raise FileExistsError(f'Result destination already exists: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not os.access(destination.parent, os.W_OK | os.X_OK):
        raise PermissionError(f'Cannot write results in: {destination.parent}')
    return destination


class Team:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        if not (self.directory / 'runs.sqlite3').is_file():
            raise ValueError('Team does not exist; initialize explicitly')
        self.log = SQLiteRunLog(self.directory / 'runs.sqlite3')
        self.data = self._load()
        self.id = self.data['id']
        self.roles = tuple(Role(**r) for r in self.data['roles'])
        role_snapshot(self.roles)

    @classmethod
    def create(cls, directory, roles, *, max_steps=32, max_seconds=3600, human_timeout=86400, search='wikipedia'):
        if not 1 <= max_steps <= 512 or not 1 <= max_seconds <= 86400 or not 1 <= human_timeout <= 86400:
            raise ValueError('Invalid bounded team budgets')
        if search not in ('wikipedia', 'bing'):
            raise ValueError('Unknown search provider')
        config = role_snapshot(roles)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=False)
        log = SQLiteRunLog(directory / 'runs.sqlite3')
        data = dict(id=str(uuid4()), roles=config, status='open', workspace=None,
                    public=[], chat={}, active=None, tasks=[], max_steps=max_steps,
                    max_seconds=max_seconds, human_timeout=human_timeout, search=search)
        with log._transaction() as c:
            c.execute('CREATE TABLE team_state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), data TEXT NOT NULL)')
            c.execute('INSERT INTO team_state VALUES (1,?)', (canonical(data),))
        return cls(directory)

    def lock(self):
        return FileLock(self.directory / 'team.lock', timeout=1)

    def _load(self):
        with self.log._transaction() as c:
            return json.loads(c.execute('SELECT data FROM team_state WHERE singleton=1').fetchone()['data'])

    def save(self):
        with self.log._transaction() as c:
            c.execute('UPDATE team_state SET data=? WHERE singleton=1', (canonical(self.data),))

    def require_open(self):
        if self.data['status'] != 'open':
            raise ValueError('Team is not open: ' + self.data['status'])

    def public(self):
        return self.data['public']

    def append_public(self, entry):
        self.data['public'].append(entry)
        self.save()

    def begin(self, root, goal):
        self.require_open()
        if self.data['active'] is not None:
            raise ValueError('Existing team task must be resumed or recovered first')
        self.data['active'] = root
        self.data['tasks'].append(root)
        self.append_public({'task_id': root, 'user_task': goal})

    def factory(self):
        team = self

        class TeamExecution:
            def __init__(self, run_log, root_task_id):
                self.root = root_task_id

            def __enter__(self):
                if team.data['workspace'] is not None:
                    self.session = self.restore(team.data['workspace'], team.log, self.root)
                else:
                    self.session = ExecutionSession(run_log=team.log, root_task_id=self.root, roles=team.roles)
                    # Persist resource names BEFORE creating anything: an interrupted
                    # initialization can be explicitly cleaned without resource guessing.
                    self.session.volumes = {r: self.session.prefix + '-' + r for r in self.session.roles}
                    team.data['workspace'] = self.session.checkpoint()
                    team.data['status'] = 'initializing'
                    team.save()
                    self.session.__enter__()
                    team.data['status'] = 'open'
                    team.save()
                return self.session

            def __exit__(self, *args):
                # Detach, not close: team ownership outlives a root task.
                return False

            @classmethod
            def restore(cls, snapshot, run_log, root_task_id):
                if snapshot != team.data['workspace'] or snapshot.get('roles') != team.data['roles']:
                    raise ValueError('Team workspace identity changed')
                session = ExecutionSession.restore(snapshot, run_log, root_task_id)
                # Restored graph uses execution.__exit__; detach there too.
                return session

            @classmethod
            def discard(cls, snapshot, run_log, root_task_id):
                if snapshot != team.data['workspace']:
                    raise ValueError('Team workspace identity changed')

        return TeamExecution

    def runner(self, client, **kwargs):
        from .webtools import WebTools
        from .github_tools import configured_adapters
        return HumanOrchestrator(client, self.log, execution_factory=self.factory(),
            roles=self.roles, team=self, max_steps=self.data['max_steps'],
            max_seconds=self.data['max_seconds'], human_timeout=self.data['human_timeout'],
            web_tools=WebTools(provider=self.data['search']), adapters=configured_adapters(), **kwargs)

    def execute(self, client, goal=None, request=None, decision=None, answer=None, **kwargs):
        self.require_open()
        if goal is not None and self.data['active'] is not None:
            raise ValueError('Team has an active task; answer, reject or recover it first')
        runner = self.runner(client, **kwargs)
        if request:
            row = runner.store.get(request)
            if row['root_id'] != self.data['active']:
                raise ValueError('Request is not the active team task')
        try:
            turn = runner.resume(request, decision, answer) if request else runner.run(goal)
        finally:
            if runner.events:
                runner.save_trace(self.directory / 'traces' / (runner.events[0]['task_id'] + '.md'))
                # Preserve each invocation, including initial waiting and failed output.
                archive = self.directory / 'invocations'
                archive.mkdir(exist_ok=True)
                (archive / (str(uuid4()) + '.json')).write_text(canonical(dict(
                    events=runner.events, steps=runner.steps, state=getattr(runner, 'state', {}))), encoding='utf-8')
        if turn.status != 'waiting':
            if turn.status == 'succeeded':
                delivery = next(e for e in reversed(runner.events) if e['kind'] == 'finished' and e['recipient'] == 'human')
                if not any(e.get('task_id') == turn.task_id and 'negotiation' in e for e in self.public()):
                    self.append_public({'task_id': turn.task_id, 'negotiation': {'lead': runner.state['lead'], 'proposals': runner.state['proposals']}})
                self.append_public({'task_id': turn.task_id, 'delivery': delivery})
            self.data['active'] = None
            self.save()
        return turn, runner

    def chat(self, client, text, target=None):
        self.require_open()
        if self.data['active']:
            raise ValueError('Finish/resume active task before new chat')
        session = ChatSession(client, self.roles, persistent=True)
        session._history = self.data['chat']
        # Group sees public material only. DM sees only that private channel.
        if target is None:
            session._history['group'] = [{'role': 'user', 'content': canonical(self.public())}]
        turn = session.send(text, target)
        self.data['chat'] = session._history
        if target is None:
            self.append_public({'group_user': text, 'replies': [asdict(r) for r in turn.results if r.status == 'succeeded']})
        else:
            self.save()
        return turn

    def artifacts(self):
        found = {}
        for entry in self.public():
            for key, evidence in entry.get('delivery', {}).get('evidence', {}).items():
                if 'artifact' in evidence:
                    found[evidence['artifact']['id']] = evidence['artifact']
        return found

    def authorized_artifacts(self, evidence):
        found = self.artifacts()
        for value in evidence.values():
            if 'artifact' in value:
                found[value['artifact']['id']] = value['artifact']
        return found

    def validate_artifact_action(self, action, evidence):
        if action['operation'] == 'publish':
            tool_source('read', action['path'], action['content'])
        else:
            if action['path'] not in self.authorized_artifacts(evidence):
                raise ValueError('Artifact was not explicitly delivered to this role/team')
            tool_source('create', action['content'], '')

    def artifact_tool(self, runner, frame, action):
        self.validate_artifact_action(action, frame['evidence'])
        if action['operation'] == 'publish':
            result = runner._workspace_result(frame['role'], frame['task_id'],
                dict(action='tool', operation='read', path=action['path'], content=None))
            runner._record_tool(frame, action, result)
            if result.status == 'succeeded':
                content = result.stdout
                if len(content) > 24000:
                    raise ValueError('Artifact exceeds 24000 characters')
                artifact = dict(id=result.task_id, path=action['path'], owner=frame['role'],
                    root_id=runner.state['root_id'], content=content,
                    sha256=hashlib.sha256(content.encode('utf-8')).hexdigest(),
                    previous_versions=[a['id'] for a in self.artifacts().values() if a['owner'] == frame['role'] and a['path'] == action['path']])
                frame['evidence'][result.task_id]['artifact'] = artifact
                frame['context']['history'][-1]['artifact'] = artifact
        else:
            artifact = self.authorized_artifacts(frame['evidence'])[action['path']]
            result = runner._workspace_result(frame['role'], frame['task_id'], dict(
                action='tool', operation='create', path=action['content'], content=artifact['content']))
            runner._record_tool(frame, action, result)
            runner.event('artifact_imported', frame['task_id'], frame['role'],
                         artifact_id=artifact['id'], sha256=artifact['sha256'], destination=action['content'], status=result.status)

    def export(self, ids, destination):
        selected = self.artifacts()
        if not ids or len(set(ids)) != len(ids) or any(i not in selected for i in ids):
            raise ValueError('Select unique, explicitly root-delivered artifact IDs')
        artifacts = [selected[i] for i in ids]
        if len({a['path'] for a in artifacts}) != len(artifacts):
            raise ValueError('Choose one version per output path')
        for a in artifacts:
            if a['path'] == 'artifact-manifest.json':
                raise ValueError('Reserved export manifest path; choose another delivery name')
            tool_source('read', a['path'])
            if hashlib.sha256(a['content'].encode('utf-8')).hexdigest() != a['sha256']:
                raise ValueError('Artifact hash mismatch')
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        for a in artifacts:
            target = destination / a['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            # A case-insensitive filesystem can alias different role paths.
            with target.open('xb') as file:
                file.write(a['content'].encode('utf-8'))
        with (destination / 'artifact-manifest.json').open('x', encoding='utf-8') as manifest:
            manifest.write(canonical(dict(team_id=self.id,
                artifacts=[{k:v for k,v in a.items() if k != 'content'} for a in artifacts])))
        return destination.resolve()

    def root_delivery(self, root):
        for entry in reversed(self.public()):
            if entry.get('task_id') == root and 'delivery' in entry:
                return entry['delivery']
        raise ValueError('No successful public delivery for this root task')

    def export_result(self, root, path):
        event = self.root_delivery(root)
        destination = new_result_path(path)
        ids = [v['artifact']['id'] for v in event['evidence'].values() if 'artifact' in v]
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            package = Path(tmp) / 'result'
            package.mkdir()
            if ids:
                self.export(ids, package / 'artifacts')
            (package / 'answer.md').write_bytes(answer_markdown(event['text']).encode('utf-8'))
            if os.name == 'nt':
                # Windows rejects a rename onto an existing destination.
                package.rename(destination)
            else:
                # Reserve the name exclusively before replacing the empty directory.
                destination.mkdir()
                try:
                    package.replace(destination)
                except OSError:
                    destination.rmdir()
                    raise
        return destination

    def recover(self):
        """Explicitly abandon an interrupted task; never replay unknown side effects."""
        root = self.data['active']
        if root:
            from .human import HumanStore
            store = HumanStore(self.log)
            if any(r['root_id'] == root for r in store.pending()):
                raise ValueError('Published human request exists; answer or reject it')
            from .evaluation import _close_crashed_tasks
            _close_crashed_tasks(self.log, root, 'Explicit crash recovery; prior side effects may be unknown; no replay')
            with self.log._transaction() as c:
                c.execute("UPDATE human_requests SET status='failed' WHERE root_id=? AND status IN ('claimed','consumed')", (root,))
            self.data['active'] = None
        if self.data['status'] == 'initializing':
            self.save()
            raise ValueError('Interrupted initialization: close team to clean reserved resources')
        if self.data['workspace']:
            ExecutionSession.restore(self.data['workspace'], self.log, None)
        self.save()

    def report(self):
        from .evaluation import _descendants
        from .runlog import elapsed_seconds
        results = []
        for root in self.data['tasks']:
            record = self.log.get(root)
            snapshots = []
            for path in (self.directory / 'invocations').glob('*.json'):
                value = json.loads(path.read_text(encoding='utf-8'))
                if value['state'].get('root_id') == root:
                    snapshots.append(value)
            latest = max(snapshots, key=lambda x: len(x['events'])) if snapshots else dict(events=[], steps=0, state={})
            events = latest['events']
            descendants = _descendants(self.log, root)
            results.append(dict(task_id=root, status=record.status, failure=record.error,
                elapsed_seconds=elapsed_seconds(record.started_at, record.ended_at or self.log._now()),
                active_seconds=latest['state'].get('active_seconds'), model_requests=latest['steps'],
                delegations=sum(e['kind'] == 'delegated' for e in events),
                tool_executions=sum(r.kind == 'tool' for r in descendants),
                role_tasks=[asdict(r) for r in descendants if r.kind == 'role'],
                quality='not independently assessed', trace=str(self.directory / 'traces' / (root + '.md'))))
        return dict(team_id=self.id, configuration={k:self.data[k] for k in ('roles','max_steps','max_seconds','human_timeout','search')}, tasks=results)

    def close(self):
        if self.data['active']:
            raise ValueError('Reject pending task or explicitly recover interrupted task before close')
        self.data['status'] = 'closing'
        self.save()
        if self.data['workspace']:
            ExecutionSession.discard(self.data['workspace'], self.log, None)
        self.data['status'] = 'closed'
        self.save()


def main(argv=None):
    from .hkgai import HKGAIClient, load_env
    from .__main__ import display
    from .runtime import configure_utf8_stdio
    configure_utf8_stdio()
    p = argparse.ArgumentParser(description='Persistent team lifecycle (shared LangGraph runtime)')
    p.add_argument('--directory', required=True, type=Path)
    sub = p.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init')
    init.add_argument('--roles', required=True, type=Path)
    init.add_argument('--max-steps', type=int, default=32)
    init.add_argument('--max-seconds', type=int, default=3600)
    init.add_argument('--human-timeout', type=int, default=86400)
    init.add_argument('--search', choices=['wikipedia', 'bing'], default='wikipedia')
    task = sub.add_parser('task')
    inp = task.add_mutually_exclusive_group(required=True)
    inp.add_argument('--file', type=Path)
    inp.add_argument('--text')
    chat = sub.add_parser('chat')
    chat.add_argument('--text', required=True)
    chat.add_argument('--to')
    resume = sub.add_parser('resume')
    resume.add_argument('request')
    resume.add_argument('decision', choices=['answer', 'approve', 'reject', 'timeout'])
    resume.add_argument('--answer')
    for parser in (task, resume):
        parser.add_argument('--export-result', type=Path, metavar='NEW_DIRECTORY',
                            help='Save the final Markdown answer and selected files on success')
    saved = sub.add_parser('export-result', help='Export a saved successful task without calling the model')
    saved.add_argument('root', help='Root task ID')
    saved.add_argument('--output', type=Path, required=True)
    export = sub.add_parser('export')
    export.add_argument('--artifact', action='append', required=True)
    export.add_argument('--output', type=Path, required=True)
    for command in ('status', 'pending', 'close', 'recover', 'artifacts', 'report'):
        sub.add_parser(command)
    args = p.parse_args(argv)
    try:
        if args.command == 'init':
            team = Team.create(args.directory, load_roles(args.roles), max_steps=args.max_steps,
                max_seconds=args.max_seconds, human_timeout=args.human_timeout, search=args.search)
            print(canonical({'team_id': team.id, 'roles': team.data['roles']}))
            return 0
        team = Team(args.directory)
        with team.lock():
            # Reload under the process lock to avoid stale read / lost update.
            team = Team(args.directory)
            if args.command == 'status':
                print(canonical({k:v for k,v in team.data.items() if k not in ('chat', 'public')}))
            elif args.command == 'report':
                print(canonical(team.report()))
            elif args.command == 'artifacts':
                print(canonical([{k:v for k,v in a.items() if k != 'content'} for a in team.artifacts().values()]))
            elif args.command == 'pending':
                for r in team.runner(None).store.pending():
                    print(canonical({k:r[k] for k in ('request_id', 'root_id', 'role', 'kind', 'expires_at', 'payload')}))
            elif args.command == 'export':
                print(team.export(args.artifact, args.output))
            elif args.command == 'export-result':
                show_export(team, args.root, args.output, TeamDisplay(team.roles))
            elif args.command == 'close':
                team.close()
            elif args.command == 'recover':
                team.recover()
            else:
                destination = getattr(args, 'export_result', None)
                if destination is not None and getattr(args, 'decision', None) not in ('reject', 'timeout'):
                    destination = new_result_path(destination)
                load_env()
                os.environ.setdefault('HKGAI_TIMEOUT_SECONDS', '120')
                client = None if args.command == 'resume' and args.decision in ('reject', 'timeout') else HKGAIClient()
                if args.command == 'chat':
                    turn = team.chat(client, args.text, args.to)
                    display(turn)
                else:
                    if args.command == 'task':
                        view = TeamDisplay(team.roles)
                        turn, runner = team.execute(client, goal=task_text(args.file) if args.file else args.text,
                                                    on_event=view.event)
                    else:
                        goal = next((e['user_task'] for e in reversed(team.public())
                                     if e.get('task_id') == team.data['active'] and 'user_task' in e), '')
                        view = TeamDisplay(team.roles, resume_goal=goal)
                        turn, runner = team.execute(client, request=args.request, decision=args.decision,
                                                    answer=args.answer, on_event=view.event)
                    if turn.status == 'waiting':
                        waiting = runner.state['waiting']
                        event = next(e for e in reversed(runner.events) if e['kind'] == 'human_waiting'
                                     and e['request_id'] == waiting['request_id'])
                        view.waiting(event, waiting, args.directory, destination)
                    elif turn.status == 'succeeded':
                        event = team.root_delivery(turn.task_id)
                        view.delivery(event, artifact_paths(event))
                        if destination is not None:
                            try:
                                show_export(team, turn.task_id, destination, view)
                            except (ValueError, OSError) as exc:
                                view.row(event, 'EXPORT FAILED', 'Task succeeded. Its result is saved in the team.',
                                         clean(exc), color=31, group=True)
                                view.body('Retry the saved export in a new directory:')
                                view.command([*view.cli(args.directory), 'export-result', turn.task_id, '--output',
                                              str(destination.with_name(destination.name + '-retry'))])
                                return 1
                return 0 if turn.status == 'succeeded' else 2 if turn.status == 'waiting' else 1
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(type(exc).__name__ + ': ' + clean(exc))
        return 1


def show_export(team, root, destination, view):
    path = team.export_result(root, destination)
    view.row({}, 'EXPORTED', 'Open the saved answer:', color=32, group=True)
    open_path = ['Invoke-Item', '-LiteralPath'] if os.name == 'nt' else ['open']
    view.command([*open_path, str(path / 'answer.md')])
    if (path / 'artifacts').is_dir():
        view.command([*open_path, str(path / 'artifacts')])


if __name__ == '__main__':
    raise SystemExit(main())
