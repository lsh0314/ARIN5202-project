"""Reproducible phase-four C evaluation using a fixed SQLite memory snapshot."""
import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from multiagent.chat import ROLES
from multiagent.evaluation import (
    EvaluationBatch, StoredReport, _exit_code, _read_json, _report, _write_report,
    evaluate_batch, load_batch,
)
from multiagent.github_tools import configured_adapters
from multiagent.hkgai import HKGAIClient, ModelError, load_env
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.memory import SQLiteRoleMemory
from multiagent.runlog import SQLiteRunLog
from multiagent.runtime import configure_utf8_stdio
from multiagent.webtools import WebTools


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def copy_database(source, target):
    source, target = Path(source).resolve(), Path(target)
    if not source.is_file():
        raise ValueError('Source database does not exist: %s' % source)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb'):
        pass
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
        with closing(sqlite3.connect(str(target))) as destination:
            original.backup(destination)
            if destination.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
                raise ValueError('Snapshot database could not leave WAL mode')
            if destination.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Snapshot database failed integrity check')
            runs = {row[1] for row in destination.execute('PRAGMA table_info(task_runs)')}
            if not {'task_id', 'parent_task_id', 'owner', 'started_at', 'ended_at',
                    'status', 'error'} <= runs:
                raise ValueError('Snapshot must contain a valid task_runs table')
            experiences = {row[1] for row in
                           destination.execute('PRAGMA table_info(role_experiences)')}
            if experiences and not {'memory_id', 'owner', 'source_task_id', 'goal',
                                    'kind', 'lesson'} <= experiences:
                raise ValueError('Snapshot has an invalid role_experiences table')
            destination.execute('PRAGMA foreign_keys=ON')
            with destination:
                exists = destination.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_requests'"
                ).fetchone()
                if exists:
                    destination.execute('DELETE FROM human_requests')


def copy_fixed_snapshot(source, target):
    source = Path(source).resolve()
    wal = Path(str(source) + '-wal')
    if wal.exists():
        raise ValueError('Snapshot has an active WAL; create a fresh snapshot first')
    before = digest(source)
    copy_database(source, target)
    if wal.exists() or digest(source) != before:
        raise ValueError('Snapshot changed during backup; results cannot be reproduced')
    return before


def new_output(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=False)
    return path


def _json(path, value):
    _write_report(path, value)


def _git_revision():
    return subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).resolve().parents[1],
        text=True).strip()


def _git_dirty():
    return bool(subprocess.check_output(
        ['git', 'status', '--porcelain', '--untracked-files=normal'],
        cwd=Path(__file__).resolve().parents[1], text=True).strip())


def _model_configuration(client):
    return {
        'model': client.model if isinstance(client, HKGAIClient) else 'controlled-test-client',
        'model_timeout_seconds': client.timeout if isinstance(client, HKGAIClient) else None,
        'model_url': client.url if isinstance(client, HKGAIClient) else None,
    }


def _model_identity(client):
    return _model_configuration(client), client.key if isinstance(client, HKGAIClient) else None


def _code_identity():
    return _git_revision(), digest(Path(__file__))


def _validate_case_files(batch):
    seen = set()
    for case in batch.cases:
        normalized = case.id.casefold()
        prefix = normalized.split('.', 1)[0]
        if (normalized in seen or prefix in {'con', 'prn', 'aux', 'nul'}
                or re.fullmatch(r'(?:com|lpt)[1-9]', prefix)):
            raise ValueError('Unsafe or duplicate case ID for evidence files: ' + case.id)
        seen.add(normalized)


def run_condition(batch, snapshot, output, client, timeout=300, empty=False,
                  runner_factory=None, expected_snapshot_sha256=None):
    batch = batch if isinstance(batch, EvaluationBatch) else EvaluationBatch.model_validate(batch)
    _validate_case_files(batch)
    output = new_output(output)
    db = output / 'runs.sqlite3'
    snapshot_hash = copy_fixed_snapshot(snapshot, db)
    if expected_snapshot_sha256 is not None and snapshot_hash != expected_snapshot_sha256:
        raise ValueError('Starting snapshot has changed between conditions')
    log = SQLiteRunLog(db)
    SQLiteRoleMemory(log)
    if empty:
        with log._transaction() as connection:
            connection.execute('DELETE FROM role_experiences')

    manifest = {
        'version': 1, 'snapshot_sha256': snapshot_hash,
        'snapshot': str(Path(snapshot).resolve()), 'memory': 'empty' if empty else 'retained',
        'git_revision': _git_revision(), 'human_timeout_seconds': timeout,
        'worktree_dirty': _git_dirty(), 'runner_sha256': digest(Path(__file__)),
        **_model_configuration(client),
        'max_steps': 32, 'max_depth': 3,
        'engine': 'langgraph-human', 'run_db': str(db.resolve()),
    }
    _json(output / 'manifest.json', manifest)
    _json(output / 'report.json', {
        **_report(batch, [], datetime.now(timezone.utc).isoformat()),
        **manifest, 'evidence_complete': False,
    })
    if runner_factory is None:
        def default_runner(case, run_log):
            return HumanOrchestrator(
                client, run_log, human_timeout=timeout, adapters=configured_adapters(),
                web_tools=WebTools(), verification_policy=case.verification_policy)
        runner_factory = default_runner

    def save_case(result, runner, partial):
        _json(output / 'report.json', {**partial, **manifest, 'evidence_complete': False})
        events = runner.events if runner is not None else []
        actions = []
        for event in events:
            if event['kind'] == 'memory_retrieved':
                actions.append({
                    'kind': event['kind'], 'role': event['role'],
                    'task_id': event['task_id'],
                    'memory_ids': [item['memory_id'] for item in event['memories']],
                })
            elif event['kind'] in ('accepted', 'delegated', 'tool', 'finished',
                                   'human_waiting', 'memory_error'):
                actions.append({key: event[key] for key in
                    ('kind', 'role', 'task_id', 'operation', 'path', 'status', 'recipient',
                     'child_task_id', 'error')
                    if key in event})
        _json(output / (result['id'] + '.actions.json'), actions)
        if runner is not None and events and result['task_id']:
            runner.save_trace(output / (result['id'] + '.trace.md'))
        _json(output / 'report.json', {**partial, **manifest, 'evidence_complete': True})

    report = {**evaluate_batch(batch, log, lambda case: runner_factory(case, log), save_case),
              **manifest, 'evidence_complete': True}
    _json(output / 'report.json', report)
    return report


def compare(batch, snapshot, output, client_factory, timeout=300, runner_factory=None):
    batch = batch if isinstance(batch, EvaluationBatch) else EvaluationBatch.model_validate(batch)
    _validate_case_files(batch)
    if len(batch.cases) != 1:
        raise ValueError('Memory comparison requires exactly one new case')
    case = batch.cases[0]
    output = new_output(output)
    source = output / 'starting.sqlite3'
    original_hash = copy_fixed_snapshot(snapshot, source)
    log = SQLiteRunLog(source)
    memory = SQLiteRoleMemory(log)
    with log._transaction() as connection:
        if connection.execute(
                'SELECT 1 FROM role_experiences WHERE goal = ?', (case.goal[:2000],)).fetchone():
            raise ValueError('Comparison goal matches a stored experience; choose a new case')
    matches = {role.id: [item.memory_id for item in memory.retrieve(role.id, case.goal)]
               for role in ROLES}
    if not any(matches.values()):
        raise ValueError('No retained experience matches the comparison goal')
    starting_hash = digest(source)
    _json(output / 'comparison-input.json', {
        'case': case.model_dump(), 'snapshot_sha256': starting_hash,
        'source_snapshot': str(Path(snapshot).resolve()),
        'source_snapshot_sha256': original_hash,
        'eligible_memory_ids': matches,
        'notice': 'Human must verify the case was not previously seen; matching is not use.',
    })
    reports = {}
    client = client_factory()
    model_identity = _model_identity(client)
    code_identity = _code_identity()
    for label in ('empty', 'retained'):
        if _model_identity(client) != model_identity:
            raise ValueError('Model configuration changed during comparison')
        if _code_identity() != code_identity:
            raise ValueError('Recorded code version changed during comparison')
        factory = None
        if runner_factory is not None:
            factory = lambda case, run_log, label=label: runner_factory(label, case, run_log)
        reports[label] = run_condition(
            batch, source, output / label, client, timeout, label == 'empty', factory,
            expected_snapshot_sha256=starting_hash)
        if Path(str(source) + '-wal').exists() or digest(source) != starting_hash:
            raise ValueError('Starting snapshot has changed between conditions')
        if reports[label]['interrupted']:
            return reports, 130
        if (_model_identity(client) != model_identity
                or any(reports[label][key] != value
                       for key, value in model_identity[0].items())):
            raise ValueError('Model configuration changed during comparison')
        if (_code_identity() != code_identity
                or (reports[label]['git_revision'], reports[label]['runner_sha256'])
                != code_identity):
            raise ValueError('Recorded code version changed during comparison')
    comparison = {
        'snapshot_sha256': starting_hash,
        'source_snapshot': str(Path(snapshot).resolve()),
        'source_snapshot_sha256': original_hash,
        'case_id': case.id,
        'conditions': {label: {
            'succeeded': report['cases'][0]['succeeded'],
            'status': report['cases'][0]['status'],
            'failure': report['cases'][0]['failure'],
            'duration_seconds': report['cases'][0]['duration_seconds'],
            'duration_final': report['cases'][0]['duration_final'],
            'answer': report['cases'][0]['answer'],
            'actions': label + '/' + case.id + '.actions.json',
        } for label, report in reports.items()},
        'retained_minus_empty_seconds': (
            reports['retained']['cases'][0]['duration_seconds'] -
            reports['empty']['cases'][0]['duration_seconds'])
            if all(report['cases'][0]['duration_final'] for report in reports.values())
            else None,
        'note': 'One run per condition; ordering, model randomness and external state may affect results.',
    }
    _json(output / 'comparison.json', comparison)
    return reports, max(_exit_code(report) for report in reports.values())


def _checks_passed(details):
    checks = details.get('checks')
    return (isinstance(checks, list) and bool(checks)
            and all(isinstance(check, dict) and check.get('passed') is True for check in checks))


def summarize(path):
    data = _read_json(path)
    if isinstance(data, dict) and 'evidence_complete' in data and data['evidence_complete'] is not True:
        raise ValueError('Evidence incomplete or invalid; inspect the original run directory')
    source = StoredReport.model_validate(data)
    cases = {case.id: case for case in source.batch.cases}
    for case in source.cases:
        if case.succeeded:
            details = case.model_extra or {}
            role_details = [role.model_extra or {} for role in case.role_tasks]
            owners = {item['owner'] for item in role_details
                      if isinstance(item.get('owner'), str)}
            leads = [role for role in case.role_tasks
                     if (role.model_extra or {}).get('parent_task_id') == case.task_id]
            if (case.status != 'succeeded' or case.failure is not None
                    or details.get('verification_status') != 'passed'
                    or details.get('missing_roles', []) != [] or not _checks_passed(details)
                    or not set(cases[case.id].role_expectations) <= owners
                    or len(leads) != 1 or leads[0].status != 'succeeded'
                    or (leads[0].model_extra or {}).get('owner') not in
                    tuple(role.id for role in ROLES)):
                raise ValueError('Contradictory root success record: ' + case.id)
        if case.duration_final == (case.status in ('running', 'waiting')):
            raise ValueError('Contradictory root duration record: ' + case.id)
        if not case.succeeded and not case.failure:
            raise ValueError('Contradictory root failure record: ' + case.id)
        if any(role.succeeded != (role.verification_status == 'passed')
               or (role.succeeded and (role.status != 'succeeded'
                                       or not _checks_passed(role.model_extra or {})))
               for role in case.role_tasks):
            raise ValueError('Contradictory role success record: ' + case.id)
    return _report(source.batch, [case.model_dump() for case in source.cases],
                   source.started_at, source.interrupted)['summary']


def main(argv=None):
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    snapshot = sub.add_parser('snapshot', help='Create a fixed backup of an existing run database')
    snapshot.add_argument('--source', type=Path, required=True)
    snapshot.add_argument('--output', type=Path, required=True)
    summary = sub.add_parser('summarize', help='Recalculate metrics from per-case records')
    summary.add_argument('--report', type=Path, required=True)
    for name in ('batch', 'compare'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--snapshot', type=Path, required=True)
        cmd.add_argument('--cases', type=Path, required=True)
        cmd.add_argument('--output', type=Path, required=True)
        cmd.add_argument('--timeout', type=int, default=300)
    args = parser.parse_args(argv)
    if args.command == 'snapshot':
        copy_database(args.source, args.output)
        print('Snapshot SHA-256:', digest(args.output))
        return 0
    if args.command == 'summarize':
        print(json.dumps(summarize(args.report), ensure_ascii=False, indent=2))
        return 0
    if not 1 <= args.timeout <= 86400:
        parser.error('--timeout must be between 1 and 86400 seconds')
    batch = load_batch(args.cases)
    load_env()
    client = HKGAIClient()
    if args.command == 'batch':
        report = run_condition(batch, args.snapshot, args.output, client, args.timeout)
        print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
        return _exit_code(report)
    reports, code = compare(batch, args.snapshot, args.output, lambda: client, args.timeout)
    for label, report in reports.items():
        print(label, json.dumps(report['summary'], ensure_ascii=False))
    return code


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ModelError, ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print('%s: %s' % (type(exc).__name__, exc), file=sys.stderr)
        raise SystemExit(1) from None
