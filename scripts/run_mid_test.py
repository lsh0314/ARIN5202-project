"""Single invocation evidence driver; all scheduling stays in HumanOrchestrator.

Loads original role/task text. No answer scripts, scoring answers or auto-retries.
Run task 2 explicitly only after reviewing task 1. Interactive mode asks for
human input in the current terminal and exports the final delivery.
"""
import argparse
from dataclasses import asdict
from getpass import getpass
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import shutil
from datetime import datetime, timezone
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.chat import load_roles
from multiagent.hkgai import HKGAIClient, ModelError, load_env
from multiagent.human import HumanStore
from multiagent.runtime import configure_utf8_stdio
from multiagent.team import Team, task_text
from multiagent.team_display import TeamDisplay, artifact_paths, clean
from multiagent.__main__ import display


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def source_hashes():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path('multiagent').glob('*.py'))}


class AuditedHKGAI(HKGAIClient):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        directory.mkdir(exist_ok=True)

    def _complete(self, messages, **options):
        path = self.directory / (str(uuid4()) + '.json')
        record = dict(started_at=datetime.now(timezone.utc).isoformat(), model=self.model,
                      url=self.url, timeout=self.timeout, messages=messages, options=options)
        write(path, record)
        started = time.monotonic()
        try:
            result = super()._complete(messages, **options)
            record['response'] = result
            return result
        except Exception as exc:
            record['error'] = str(exc)
            raise
        finally:
            record['duration_seconds'] = time.monotonic() - started
            write(path, record)


def ask_in_terminal(request):
    print(f"\n等待 {clean(request['role'])} 的人工请求（{request['request_id']}）")
    payload = request['payload']
    approval = request['kind'] == 'approve'
    if approval:
        print(json.dumps(payload, ensure_ascii=True, indent=2))
    else:
        print(clean(payload['question']))
    if not sys.stdin.isatty():
        return None
    try:
        if approval:
            response = input('输入 approve 或 reject，直接回车保留暂停：').strip()
            return dict(decision=response) if response in ('approve', 'reject') else None
        response = input('输入答复，直接回车保留暂停：').strip()
        return dict(decision='answer', answer=response) if response else None
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path)
    p.add_argument('--materials', type=Path, default=Path('Mid_Test'))
    p.add_argument('--scenario', type=int, choices=(1, 2, 3), required=True)
    p.add_argument('--interactive', action='store_true', help='Prompt in this terminal and export the result')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--task', type=int, choices=(1, 2))
    mode.add_argument('--request')
    mode.add_argument('--resume', action='store_true', help='Answer the pending request in an existing run (with --output)')
    p.add_argument('--decision', choices=('answer','approve','reject','timeout'))
    p.add_argument('--answer')
    a = p.parse_args()
    if a.resume and (not a.interactive or a.output is None):
        p.error('--resume needs --interactive and the existing --output directory')
    if a.request and not a.decision:
        p.error('--request needs --decision')
    if a.decision and not a.request:
        p.error('--decision needs --request')
    if a.task is None and not a.request and not a.resume:
        if not a.interactive:
            p.error('specify --task or --request')
        a.task = 1
    if a.output is None and (not a.interactive or a.task != 1):
        p.error('specify --output')

    if a.interactive:
        configure_utf8_stdio()
        os.umask(0o077)
        if a.decision not in ('reject', 'timeout') and not os.getenv('HKGAI_API_KEY', '').strip():
            if not sys.stdin.isatty():
                p.error('set HKGAI_API_KEY or launch from an interactive terminal')
            key = getpass('课程 HKGAI API key（输入时隐藏）：').strip()
            if not key:
                p.error('HKGAI_API_KEY is empty')
            os.environ['HKGAI_API_KEY'] = key
        os.environ.setdefault('HKGAI_BASE_URL', 'https://test-new-api.hkchat.app/v1')
        os.environ.setdefault('HKGAI_MODEL', 't2_hkgai-v3_fp8_1m_e7')
        if a.output is None:
            label = {1: 'software', 2: 'newsroom', 3: 'fund'}[a.scenario]
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
            result_root = Path('Mid_Test_results')
            result_root.mkdir(exist_ok=True)
            a.output = Path(tempfile.mkdtemp(prefix=f'midtest_{label}_{stamp}_', dir=result_root))
        print(f'证据目录：{a.output.resolve()}', flush=True)

    scene = a.output / ('scenario%d' % a.scenario)
    dirs = list(a.materials.glob('scenario_%d_*' % a.scenario))
    if len(dirs) != 1:
        raise ValueError('Expected one original scenario directory')
    original = dirs[0]
    if not scene.exists():
        if a.task != 1:
            raise ValueError('Initialize via task 1 first')
        scene.mkdir(parents=True, exist_ok=False)
        inputs = scene / 'inputs'
        inputs.mkdir()
        for name in ('01_role_initialization.md','02_task_1.md','03_task_2.md'):
            (inputs / name).write_bytes((original / name).read_bytes())
        (inputs / 'README.md').write_bytes((a.materials / 'README.md').read_bytes())
        Team.create(scene / 'team', load_roles(inputs / '01_role_initialization.md'),
                    max_steps=128, max_seconds=3600, human_timeout=86400, search='bing')
        write(scene / 'manifest.json', dict(source=source_hashes(), python=sys.version,
              materials={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs.iterdir()},
              started_at=datetime.now(timezone.utc).isoformat()))
    manifest = json.loads((scene / 'manifest.json').read_text(encoding='utf-8'))
    current_source = source_hashes()
    version = hashlib.sha256(json.dumps(current_source, sort_keys=True).encode()).hexdigest()
    archive = a.output / 'source_versions' / version
    archive.mkdir(parents=True, exist_ok=True)
    for filename in current_source:
        dest = archive / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copyfile(filename, dest)
    write(archive / 'hashes.json', current_source)
    team = Team(scene / 'team')
    with team.lock():
        team = Team(scene / 'team')
        if a.resume:
            requests = HumanStore(team.log).pending()
            if len(requests) != 1 or requests[0]['root_id'] != team.data['active']:
                raise ValueError('No pending request for the active task')
            request = requests[0]
            decision = ask_in_terminal({**request, 'payload': json.loads(request['payload'])})
            if decision is None:
                return 2
            a.request, a.decision = request['request_id'], decision['decision']
            a.answer = decision.get('answer')
        write(scene / ('invocation-source-' + str(uuid4()) + '.json'), dict(
            source_version=version, hashes=current_source, task=a.task, request=a.request,
            recorded_at=datetime.now(timezone.utc).isoformat(), differs_from_initial=current_source != manifest['source']))
        if a.task:
            marker = scene / ('task%d-start.json' % a.task)
            if marker.exists():
                raise ValueError('First attempt already started; do not overwrite/retry it')
            if a.task == 2:
                previous = json.loads((scene / 'task1-start.json').read_text(encoding='utf-8'))
                record = team.log.get(previous['task_id'])
                if record.status != 'succeeded' or team.data['active']:
                    raise ValueError('Task 1 is not completed; task 2 must wait')
            marker.write_text('{}', encoding='utf-8')  # reserve first attempt even if setup fails
        load_env()
        os.environ.setdefault('HKGAI_TIMEOUT_SECONDS', '120')
        client = None if a.request and a.decision in ('reject','timeout') else AuditedHKGAI(scene / 'requests')
        progress = lambda e: print('[%s] %s %s' % (e['kind'], e['role'], e['task_id']), flush=True)

        if a.interactive:
            view = TeamDisplay(team.roles)
            progress = view.event
            if client:
                print(f'模型：{client.model} · {client.url}', flush=True)
        if a.task:
            name = '02_task_1.md' if a.task == 1 else '03_task_2.md'
            invocation = dict(goal=task_text(scene / 'inputs' / name))
        else:
            invocation = dict(request=a.request, decision=a.decision, answer=a.answer)
        while True:
            try:
                turn, runner = team.execute(client, on_event=progress, **invocation)
                if 'goal' in invocation:
                    write(marker, dict(task_id=turn.task_id, status_at_start_return=turn.status))
                if not a.interactive:
                    display(turn)
                write(scene / ('result-' + str(uuid4()) + '.json'), dict(turn=asdict(turn), steps=runner.steps))
            finally:
                report = team.report()
                write(scene / 'report.json', report)
            if not a.interactive or turn.status != 'waiting':
                break
            waiting = runner.state['waiting']
            event = next(e for e in reversed(runner.events) if e['kind'] == 'human_waiting')
            decision = ask_in_terminal({**waiting, 'role': event['role']})
            if decision is None:
                print(f'已保存暂停状态。用同一个脚本加 --output "{a.output.resolve()}" --resume 继续。')
                return 2
            if decision['decision'] == 'reject':
                client = None
            invocation = dict(request=waiting['request_id'], **decision)

        if a.interactive:
            task = next(item for item in report['tasks'] if item['task_id'] == turn.task_id)
            print(f"\n流程状态：{turn.status} · {task['elapsed_seconds']:.1f} 秒 · "
                  f"{task['model_requests']} 次模型请求 · {task['tool_executions']} 次工具执行")
            print(f'运行报告：{(scene / "report.json").resolve()}')
            if turn.status == 'succeeded':
                delivery = team.root_delivery(turn.task_id)
                paths = artifact_paths(delivery)
                view.delivery(delivery, paths)
                number = a.task or next(n for n in (1, 2)
                    if (scene / f'task{n}-start.json').is_file()
                    and json.loads((scene / f'task{n}-start.json').read_text(encoding='utf-8')).get('task_id') == turn.task_id)
                result = team.export_result(turn.task_id, scene / f'Task-{number}')
                print(f'最终结果：{result}')
                if not paths:
                    print('本次只交付了答复文本。')
        return 0 if turn.status == 'succeeded' else 2 if turn.status == 'waiting' else 1

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, ModelError) as exc:
        print(clean(exc), file=sys.stderr)
        raise SystemExit(1) from None
    except (EOFError, KeyboardInterrupt):
        raise SystemExit(130) from None
