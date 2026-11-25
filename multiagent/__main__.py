import argparse
import json
from datetime import datetime
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

from .chat import ChatSession, ROLES, load_roles
from .hkgai import HKGAIClient, ModelError, load_env
from .runtime import configure_utf8_stdio
from .runlog import SQLiteRunLog
from .sandbox import ExecutionSession
from .orchestrator import Orchestrator
from .human_orchestrator import HumanOrchestrator
from .github_tools import configured_adapters
from .webtools import WebTools


HELP = '''Commands:
  /dm ROLE MESSAGE     Send a private message to a role (e.g. analyst or reviewer)
  /group MESSAGE       Send a message to the group
  /task GOAL           Let the team plan, delegate, and execute in temporary sandboxes
  /pending              List pending human requests, including after a restart
  /answer ID RESPONSE   Answer a clarification request
  /approve ID           Approve the specific operation shown in the request
  /reject ID            Reject the request and stop the task
  /help                 Show these commands
  /quit                 Exit
Plain text goes to the group. Private and group chat histories are separate and last for this session.'''


def display(turn):
    print('\nTask %s | %s | %s' % (turn.task_id, turn.channel, turn.status))
    for result in turn.results:
        print('[%s | %s | subtask %s]\n%s' % (
            result.role_id, result.status, result.task_id, result.content))


def run_task(client, goal=None, *, human=False, request_id=None, decision=None, answer=None, timeout=300, verification_policy=None, roles=None):
    configure_utf8_stdio()
    def progress(event):
        print('[%s] %s | %s' % (event['kind'], event['role'], event['task_id']), flush=True)
    try:
        log = SQLiteRunLog()
        if roles is None:
            if request_id:
                from .human import HumanStore
                from .chat import Role
                saved_roles = json.loads(HumanStore(log).get(request_id)['checkpoint']).get('roles')
                roles = tuple(Role(**r) for r in saved_roles) if saved_roles else ROLES
            else:
                roles = ROLES
        orchestrator = (HumanOrchestrator(client, log, on_event=progress, human_timeout=timeout, verification_policy=verification_policy, adapters=configured_adapters(), web_tools=WebTools(), roles=roles)
                        if human else Orchestrator(client, log, on_event=progress, verification_policy=verification_policy, roles=roles))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print('Task storage initialization failed: %s. Task did not start.' % exc, file=sys.stderr)
        return 1
    try:
        turn = (orchestrator.resume(request_id, decision, answer) if request_id
                else orchestrator.run(goal))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print('Task storage or recovery failed: %s. The complete run record could not be confirmed.' % exc, file=sys.stderr)
        return 1
    finally:
        if orchestrator.events:
            root = orchestrator.events[0]['task_id']
            trace = log.path.parent / 'traces' / (root + '.md')
            try:
                orchestrator.save_trace(trace)
            except (OSError, UnicodeError) as exc:
                print('Warning: could not save trace (%s): %s. The task result is still available with its original status.' %
                      (trace, exc), file=sys.stderr)
            else:
                print('Collaboration trace: %s' % trace)
    display(turn)
    return 0 if turn.status == 'succeeded' else (2 if turn.status == 'waiting' else 1)


def show_pending():
    runner = HumanOrchestrator(None, SQLiteRunLog())
    for row in runner.store.pending():
        if datetime.fromisoformat(runner.log._now()) >= datetime.fromisoformat(row['expires_at']):
            run_task(None, human=True, request_id=row['request_id'], decision='timeout')
        else:
            print(json.dumps({key: row[key] for key in
                              ('request_id', 'root_id', 'role', 'kind', 'expires_at', 'payload')},
                             ensure_ascii=False, indent=2))
    return 0


def run_group_script(session, message, script):
    task_id = str(uuid4())
    try:
        run_log = SQLiteRunLog()
        run_log.start(task_id, None, 'orchestrator', kind='root')
    except (OSError, sqlite3.Error) as exc:
        print('Task storage initialization failed: %s. Task did not start.' % exc, file=sys.stderr)
        return 1
    try:
        source = script.read_text(encoding='utf-8')
        if not source.strip():
            raise ValueError('Script cannot be empty.')
        chat = session.send(message, task_id=task_id)
        print('Group replies')
        display(chat)
        if chat.status != 'succeeded':
            raise ModelError('Group chat did not finish. Sandbox execution stopped.')
        with ExecutionSession(run_log=run_log, root_task_id=task_id, roles=tuple(session.roles.values())) as execution:
            turn = execution.send(source)
        run_log.finish(task_id, turn.status)
    except (Exception, KeyboardInterrupt) as exc:
        detail = 'The user interrupted the task.' if isinstance(exc, KeyboardInterrupt) else str(exc)
        if run_log.get(task_id).status == 'running':
            run_log.finish(task_id, 'failed', detail)
        print('Task %s | group | failed' % task_id, file=sys.stderr)
        print(detail, file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1

    print('Sandbox execution')
    display(turn)
    return 0 if turn.status == 'succeeded' else 1


def main(argv=None):
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description='ARIN5202 HKGAI chat and sandbox CLI')
    parser.add_argument('--message', help='Send one message and exit')
    parser.add_argument('--roles', type=Path, help='Role JSON or initialization Markdown; omit for legacy pair')
    parser.add_argument('--to', help='Send a private message to this role (default: group chat)')
    parser.add_argument('--script', type=Path, help="Run a local Python script in each group member's sandbox")
    parser.add_argument('--task', help='Complete a goal using HKGAI and Docker')
    parser.add_argument('--evaluate', type=Path, help='Run and evaluate a batch of tasks from a trusted JSON case file')
    parser.add_argument('--rescore', type=Path, help='Rescore an existing batch report without model or tool calls')
    parser.add_argument('--evaluation-report', type=Path, help='Write a new per-task JSON report (default: evaluations directory beside the database)')
    human_args = parser.add_mutually_exclusive_group()
    human_args.add_argument('--pending', action='store_true', help='List pending human requests and stop expired tasks')
    human_args.add_argument('--answer', metavar='REQUEST', help='Answer a clarification request by ID')
    human_args.add_argument('--approve', metavar='REQUEST', help='Approve the specific operation in a request by ID')
    human_args.add_argument('--reject', metavar='REQUEST', help='Reject a request by ID')
    parser.add_argument('--response', help='Reply text for --answer')
    parser.add_argument('--human-timeout', type=int, default=300, help='Human response timeout in seconds (default: 300)')
    parser.add_argument('--verification-policy', type=Path, help='Trusted local JSON acceptance criteria for a new --task. Resumed tasks use their saved criteria')
    args = parser.parse_args(argv)
    if args.evaluate is not None and args.rescore is not None:
        parser.error('--evaluate and --rescore are mutually exclusive')
    if args.evaluation_report is not None and args.evaluate is None and args.rescore is None:
        parser.error('--evaluation-report requires --evaluate or --rescore')
    if args.rescore is not None and args.evaluation_report is None:
        parser.error('--rescore requires a new --evaluation-report output path')
    if (args.evaluate is not None or args.rescore is not None) and any((
            args.task is not None, args.message is not None, args.to, args.script,
            args.pending, args.answer, args.approve, args.reject,
            args.response is not None, args.verification_policy is not None)):
        parser.error('Evaluation commands cannot be combined with chat, task, or human request commands')
    if args.roles and (args.evaluate or args.rescore):
        parser.error('Configure evaluation roles in the roles field of the batch JSON')
    if args.verification_policy is not None and args.task is None:
        parser.error('--verification-policy requires a new --task. Paused tasks must use their saved criteria')
    if not 1 <= args.human_timeout <= 86400:
        parser.error('--human-timeout must be between 1 and 86400 seconds')
    if bool(args.answer) != (args.response is not None):
        parser.error('--answer and --response must be used together')
    if any((args.pending, args.answer, args.approve, args.reject)) and any((args.task, args.message, args.to, args.script)):
        parser.error('Human request commands cannot be combined with new tasks or chat')
    if args.task is not None and (args.message is not None or args.to or args.script is not None):
        parser.error('--task cannot be combined with --message, --to, or --script')
    if args.to and args.message is None:
        parser.error('--to requires --message')
    if args.script is not None and (args.message is None or args.to):
        parser.error('--script requires a group --message')
    try:
        verification_policy = None
        if args.verification_policy is not None:
            from .verification import normalize_policy
            from .orchestrator import _unique_json_object, _reject_json_constant
            verification_policy = normalize_policy(json.loads(args.verification_policy.read_text(encoding='utf-8'),
                object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant))
        if args.rescore is not None:
            from .evaluation import rescore_file
            return rescore_file(args.rescore, args.evaluation_report)
        load_env()
        if args.pending:
            return show_pending()
        if args.reject:
            return run_task(None, human=True, request_id=args.reject, decision='reject', roles=load_roles(args.roles) if args.roles else None)
        if args.evaluate is not None:
            from .evaluation import evaluate_file
            return evaluate_file(args.evaluate, args.evaluation_report, HKGAIClient(),
                                 timeout=args.human_timeout)
        roles = load_roles(args.roles) if args.roles else ROLES
        session = ChatSession(HKGAIClient(), roles)
        if args.answer or args.approve:
            return run_task(session.client, human=True, request_id=args.answer or args.approve,
                            decision='answer' if args.answer else 'approve', answer=args.response,
                            timeout=args.human_timeout, roles=roles if args.roles else None)
        if args.task is not None:
            return run_task(session.client, args.task, human=True, timeout=args.human_timeout, verification_policy=verification_policy, roles=roles)
        if args.script is not None:
            return run_group_script(session, args.message, args.script)
        if args.message is not None:
            turn = session.send(args.message, args.to)
            display(turn)
            return 0 if turn.status == 'succeeded' else 1
        print(HELP)
        while True:
            try:
                line = input('\nYou> ').strip()
            except EOFError:
                break
            if not line:
                continue
            if line == '/quit':
                break
            if line == '/help':
                print(HELP)
                continue
            try:
                if line.startswith('/task '):
                    run_task(session.client, line[len('/task '):], human=True, timeout=args.human_timeout, roles=tuple(session.roles.values()))
                    continue
                if line == '/pending':
                    show_pending()
                    continue
                command = line.split(maxsplit=2)
                if command[0] in ('/answer', '/approve', '/reject'):
                    decision = command[0][1:]
                    if len(command) != (3 if decision == 'answer' else 2):
                        raise ValueError('Usage: /answer ID RESPONSE, /approve ID, or /reject ID')
                    run_task(session.client, human=True, request_id=command[1], decision=decision,
                             answer=command[2] if decision == 'answer' else None, timeout=args.human_timeout)
                    continue
                target = None
                if line.startswith('/dm '):
                    parts = line.split(maxsplit=2)
                    if len(parts) != 3:
                        raise ValueError('Usage: /dm ROLE_ID MESSAGE')
                    _, target, line = parts
                elif line.startswith('/group '):
                    line = line[len('/group '):]
                elif line.startswith('/'):
                    raise ValueError('Unknown command. Enter /help to see available commands.')
                display(session.send(line, target))
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
        return 0
    except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\nGoodbye.')
        return 130


if __name__ == '__main__':
    from .runtime import configure_utf8_stdio
    configure_utf8_stdio()
    sys.exit(main())
