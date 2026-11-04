import argparse
import sys

from .chat import ChatSession, ROLES
from .hkgai import HKGAIClient, ModelError, load_env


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


def main():
    parser = argparse.ArgumentParser(description='ARIN5202 HKGAI 文本对话入口')
    parser.add_argument('--message', help='发送单条消息后退出')
    parser.add_argument('--to', choices=[r.id for r in ROLES], help='指定私聊角色；省略则群聊')
    args = parser.parse_args()
    if args.to and args.message is None:
        parser.error('--to 需要配合 --message')
    load_env()
    try:
        session = ChatSession(HKGAIClient())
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
