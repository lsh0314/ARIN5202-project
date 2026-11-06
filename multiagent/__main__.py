import argparse
import sys
from pathlib import Path
from uuid import uuid4

from .chat import ChatSession, ROLES
from .hkgai import HKGAIClient, ModelError, load_env
from .runlog import SQLiteRunLog
from .sandbox import ExecutionSession


HELP = '''命令：
  /dm analyst 消息    与分析员私聊
  /dm reviewer 消息   与审阅员私聊
  /group 消息         向两个角色发送群消息
  /help               查看帮助
  /quit               退出
普通文本默认发到群聊。上下文只在当前进程内保存，私聊与群聊分开。'''


def display(turn):
    print('\n任务 %s | %s | %s' % (turn.task_id, turn.channel, turn.status))
    for result in turn.results:
        print('[%s | %s | 子任务 %s]\n%s' % (
            result.role_id, result.status, result.task_id, result.content))


def run_group_script(session, message, script):
    task_id = str(uuid4())
    run_log = SQLiteRunLog()
    run_log.start(task_id, None, 'orchestrator')
    try:
        source = script.read_text(encoding='utf-8')
        if not source.strip():
            raise ValueError('脚本不能为空。')
        chat = session.send(message, task_id=task_id)
        print('群聊回复')
        display(chat)
        if chat.status != 'succeeded':
            raise ModelError('群聊未完成，已停止沙箱执行。')
        with ExecutionSession(run_log=run_log, root_task_id=task_id) as execution:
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
    parser = argparse.ArgumentParser(description='ARIN5202 HKGAI 对话与沙箱入口')
    parser.add_argument('--message', help='发送单条消息后退出')
    parser.add_argument('--to', choices=[r.id for r in ROLES], help='指定私聊角色；省略则群聊')
    parser.add_argument('--script', type=Path, help='在群聊各角色的沙箱运行指定的本地 Python 脚本')
    args = parser.parse_args(argv)
    if args.to and args.message is None:
        parser.error('--to 需要配合 --message')
    if args.script is not None and (args.message is None or args.to):
        parser.error('--script 需要配合群聊 --message')
    load_env()
    try:
        session = ChatSession(HKGAIClient())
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
                target = None
                if line.startswith('/dm '):
                    parts = line.split(maxsplit=2)
                    if len(parts) != 3:
                        raise ValueError('用法：/dm analyst|reviewer 消息')
                    _, target, line = parts
                elif line.startswith('/group '):
                    line = line[len('/group '):]
                elif line.startswith('/'):
                    raise ValueError('未知命令；输入 /help 查看帮助。')
                display(session.send(line, target))
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
        return 0
    except (ModelError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\n已退出。')
        return 130


if __name__ == '__main__':
    sys.exit(main())
