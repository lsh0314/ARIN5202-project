"""Single invocation evidence driver; all scheduling stays in HumanOrchestrator.

Loads original role/task text. No answer scripts, scoring answers or auto-retries.
Run task 2 explicitly only after reviewing task 1; human answers are CLI input.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import shutil
from datetime import datetime, timezone
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.chat import load_roles
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.team import Team, task_text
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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--materials', type=Path, default=Path('Mid_Test'))
    p.add_argument('--scenario', type=int, choices=(1, 2, 3), required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--task', type=int, choices=(1, 2))
    mode.add_argument('--request')
    p.add_argument('--decision', choices=('answer','approve','reject','timeout'))
    p.add_argument('--answer')
    a = p.parse_args()
    if a.request and not a.decision:
        p.error('--request needs --decision')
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
    write(scene / ('invocation-source-' + str(uuid4()) + '.json'), dict(
        source_version=version, hashes=current_source, task=a.task, request=a.request,
        recorded_at=datetime.now(timezone.utc).isoformat(), differs_from_initial=current_source != manifest['source']))
    team = Team(scene / 'team')
    with team.lock():
        team = Team(scene / 'team')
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
        try:
            if a.task:
                name = '02_task_1.md' if a.task == 1 else '03_task_2.md'
                turn, runner = team.execute(client, goal=task_text(scene / 'inputs' / name), on_event=progress)
                write(marker, dict(task_id=turn.task_id, status_at_start_return=turn.status))
            else:
                turn, runner = team.execute(client, request=a.request, decision=a.decision, answer=a.answer, on_event=progress)
            display(turn)
            write(scene / ('result-' + str(uuid4()) + '.json'), dict(turn=__import__('dataclasses').asdict(turn), steps=runner.steps))
        finally:
            write(scene / 'report.json', team.report())
        return 0 if turn.status == 'succeeded' else 2 if turn.status == 'waiting' else 1

if __name__ == '__main__':
    raise SystemExit(main())
