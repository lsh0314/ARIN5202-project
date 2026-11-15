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


HELP = '''命令：
  /dm analyst 消息    与分析员私聊
  /dm reviewer 消息   与审阅员私聊
  /group 消息         向两个角色发送群消息
  /task 目标          自主分工、转派并在临时沙箱执行
  /pending            查看待处理人工请求（重启后仍可用）
  /answer 编号 答复   回答澄清请求
  /approve 编号       批准该请求展示的具体操作
  /reject 编号        拒绝并终止任务
  /help               查看帮助
  /quit               退出
普通文本默认发到群聊。上下文只在当前进程内保存，私聊与群聊分开。'''


def display(turn):
    print('\n任务 %s | %s | %s' % (turn.task_id, turn.channel, turn.status))
    for result in turn.results:
        print('[%s | %s | 子任务 %s]\n%s' % (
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
        print('任务存储初始化失败：%s。任务未启动。' % exc, file=sys.stderr)
        return 1
    try:
        turn = (orchestrator.resume(request_id, decision, answer) if request_id
                else orchestrator.run(goal))
    except (OSError, sqlite3.Error, ValueError) as exc:
        print('任务存储或恢复失败：%s。无法确认完整运行记录。' % exc, file=sys.stderr)
        return 1
    finally:
        if orchestrator.events:
            root = orchestrator.events[0]['task_id']
            trace = log.path.parent / 'traces' / (root + '.md')
            try:
                orchestrator.save_trace(trace)
            except (OSError, UnicodeError) as exc:
                print('警告：轨迹保存失败（%s）：%s。任务结果仍会显示，运行状态未改变。' %
                      (trace, exc), file=sys.stderr)
            else:
                print('协作轨迹：%s' % trace)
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
        print('任务存储初始化失败：%s。任务未启动。' % exc, file=sys.stderr)
        return 1
    try:
        source = script.read_text(encoding='utf-8')
        if not source.strip():
            raise ValueError('脚本不能为空。')
        chat = session.send(message, task_id=task_id)
        print('群聊回复')
        display(chat)
        if chat.status != 'succeeded':
            raise ModelError('群聊未完成，已停止沙箱执行。')
        with ExecutionSession(run_log=run_log, root_task_id=task_id, roles=tuple(session.roles.values())) as execution:
            turn = execution.send(source)
        run_log.finish(task_id, turn.status)
    except (Exception, KeyboardInterrupt) as exc:
        detail = '用户中断任务。' if isinstance(exc, KeyboardInterrupt) else str(exc)
        if run_log.get(task_id).status == 'running':
            run_log.finish(task_id, 'failed', detail)
        print('任务 %s | group | failed' % task_id, file=sys.stderr)
        print(detail, file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1

    print('沙箱执行')
    display(turn)
    return 0 if turn.status == 'succeeded' else 1


def main(argv=None):
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description='ARIN5202 HKGAI 对话与沙箱入口')
    parser.add_argument('--message', help='发送单条消息后退出')
    parser.add_argument('--roles', type=Path, help='Role JSON or initialization Markdown; omit for legacy pair')
    parser.add_argument('--to', help='指定私聊角色；省略则群聊')
    parser.add_argument('--script', type=Path, help='在群聊各角色的沙箱运行指定的本地 Python 脚本')
    parser.add_argument('--task', help='自主完成目标（使用 HKGAI 和 Docker）')
    parser.add_argument('--evaluate', type=Path, help='按可信 JSON 样例文件批量运行并评估任务')
    parser.add_argument('--rescore', type=Path, help='只读重评已有批次报告，不调用模型或执行工具')
    parser.add_argument('--evaluation-report', type=Path, help='新建 JSON 逐题报告；省略时保存在数据库相邻 evaluations 目录')
    human_args = parser.add_mutually_exclusive_group()
    human_args.add_argument('--pending', action='store_true', help='列出待处理请求，并终止已过期任务')
    human_args.add_argument('--answer', metavar='REQUEST', help='回复澄清请求编号')
    human_args.add_argument('--approve', metavar='REQUEST', help='批准具体操作请求编号')
    human_args.add_argument('--reject', metavar='REQUEST', help='拒绝请求编号')
    parser.add_argument('--response', help='与 --answer 配合的具体答复')
    parser.add_argument('--human-timeout', type=int, default=300, help='人工答复期限秒数，默认300')
    parser.add_argument('--verification-policy', type=Path, help='可信本地JSON验收条件，仅用于新 --task；恢复沿用保存条件')
    args = parser.parse_args(argv)
    if args.evaluate is not None and args.rescore is not None:
        parser.error('--evaluate 与 --rescore 不能同用')
    if args.evaluation_report is not None and args.evaluate is None and args.rescore is None:
        parser.error('--evaluation-report 需要配合 --evaluate 或 --rescore')
    if args.rescore is not None and args.evaluation_report is None:
        parser.error('--rescore 需要新的 --evaluation-report 输出路径')
    if (args.evaluate is not None or args.rescore is not None) and any((
            args.task is not None, args.message is not None, args.to, args.script,
            args.pending, args.answer, args.approve, args.reject,
            args.response is not None, args.verification_policy is not None)):
        parser.error('评估命令不能与聊天、任务或人工请求命令混用')
    if args.roles and (args.evaluate or args.rescore):
        parser.error('评估角色应在批次 JSON 的 roles 中配置')
    if args.verification_policy is not None and args.task is None:
        parser.error('--verification-policy 需要新 --task；不能替换已暂停任务的验收条件')
    if not 1 <= args.human_timeout <= 86400:
        parser.error('--human-timeout 必须为1..86400秒')
    if bool(args.answer) != (args.response is not None):
        parser.error('--answer 与 --response 必须一起使用')
    if any((args.pending, args.answer, args.approve, args.reject)) and any((args.task, args.message, args.to, args.script)):
        parser.error('人工请求命令不能与新任务或聊天命令混用')
    if args.task is not None and (args.message is not None or args.to or args.script is not None):
        parser.error('--task 不与 --message、--to 或 --script 同用')
    if args.to and args.message is None:
        parser.error('--to 需要配合 --message')
    if args.script is not None and (args.message is None or args.to):
        parser.error('--script 需要配合群聊 --message')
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
                line = input('\n你> ').strip()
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
                        raise ValueError('用法：/answer 编号 答复，或 /approve|/reject 编号')
                    run_task(session.client, human=True, request_id=command[1], decision=decision,
                             answer=command[2] if decision == 'answer' else None, timeout=args.human_timeout)
                    continue
                target = None
                if line.startswith('/dm '):
                    parts = line.split(maxsplit=2)
                    if len(parts) != 3:
                        raise ValueError('用法：/dm 角色编号 消息')
                    _, target, line = parts
                elif line.startswith('/group '):
                    line = line[len('/group '):]
                elif line.startswith('/'):
                    raise ValueError('未知命令；输入 /help 查看帮助。')
                display(session.send(line, target))
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
        return 0
    except (ModelError, ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\n已退出。')
        return 130


if __name__ == '__main__':
    from .runtime import configure_utf8_stdio
    configure_utf8_stdio()
    sys.exit(main())
