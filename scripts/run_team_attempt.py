"""One explicitly requested new attempt on an existing persistent team.

Never rewinds a failed checkpoint, deletes first-attempt markers, copies private
files into prompts, or answers human questions. Output must be a fresh directory.
"""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_mid_test import AuditedHKGAI, source_hashes, write
from multiagent.hkgai import load_env
from multiagent.team import Team, task_text
from multiagent.__main__ import display


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--team', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--file', type=Path)
    mode.add_argument('--request')
    p.add_argument('--related-task')
    p.add_argument('--requires-success')
    p.add_argument('--decision', choices=('answer','approve','reject','timeout'))
    p.add_argument('--answer')
    a=p.parse_args()
    if a.request and not a.decision: p.error('--request needs --decision')
    team=Team(a.team)
    with team.lock():
        team=Team(a.team)
        team.require_open()
        if a.file and team.data['active']: raise ValueError('Existing active task must be handled first')
        if a.related_task and team.log.get(a.related_task) is None: raise ValueError('Related task is absent')
        if a.requires_success and team.log.get(a.requires_success).status != 'succeeded':
            raise ValueError('Required earlier task has not succeeded')
        a.output.mkdir(parents=True,exist_ok=False)
        source=source_hashes()
        for name in source:
            dest=a.output/'source'/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(name,dest)
        with sqlite3.connect(team.log.path) as src, sqlite3.connect(a.output/'before.sqlite3') as dest:
            src.backup(dest)
        goal=task_text(a.file) if a.file else None
        if a.file: shutil.copyfile(a.file,a.output/a.file.name)
        write(a.output/'manifest.json',dict(team_directory=str(team.directory),team_id=team.id,
            related_task=a.related_task,requires_success=a.requires_success,request=a.request,
            decision=a.decision,answer=a.answer,python=sys.version,source=source,
            workspace_before=team.data['workspace'],public_before_sha256=hashlib.sha256(
                json.dumps(team.public(),sort_keys=True).encode()).hexdigest(),
            goal=goal,kind='new task attempt' if a.file else 'explicit human response'))
        load_env();os.environ.setdefault('HKGAI_TIMEOUT_SECONDS','120')
        client=None if a.decision in ('reject','timeout') else AuditedHKGAI(a.output/'requests')
        progress=lambda e: print('[%s] %s %s' % (e['kind'],e['role'],e['task_id']),flush=True)
        try:
            turn,runner=team.execute(client,goal=goal,request=a.request,decision=a.decision,answer=a.answer,on_event=progress)
            write(a.output/'result.json',dict(turn=asdict(turn),steps=runner.steps))
            write(a.output/'events.json',runner.events)
            write(a.output/'pending.json',runner.store.pending())
            display(turn)
        finally:
            write(a.output/'report.json',team.report())
        return 0 if turn.status=='succeeded' else 2 if turn.status=='waiting' else 1

if __name__=='__main__':raise SystemExit(main())
