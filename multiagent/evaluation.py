"""Trusted, independent scoring over the shared runtime and its task log."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Callable, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .chat import Role
from .results import StrictModel
from .verification import check_delivery, normalize_policy

CaseId = Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')]
Goal = Annotated[str, StringConstraints(min_length=1, max_length=24000)]
ExpectedText = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
RoleId = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]{0,31}$')]


class EvaluationRole(StrictModel):
    id: RoleId
    name: str
    instructions: str


class Expectations(StrictModel):
    expected_answer_contains: list[ExpectedText] = Field(default_factory=list, max_length=20)
    verification_policy: dict | None = None

    @model_validator(mode='after')
    def valid_expectations(self):
        if any(not value.strip() for value in self.expected_answer_contains):
            raise ValueError('Expected answer fragments cannot be whitespace')
        if len(set(self.expected_answer_contains)) != len(self.expected_answer_contains):
            raise ValueError('Expected answer fragments must be unique')
        if not self.expected_answer_contains and self.verification_policy is None:
            raise ValueError('A task needs expected answer text or a verification policy')
        self.verification_policy = normalize_policy(self.verification_policy)
        return self


class EvaluationCase(Expectations):
    id: CaseId
    goal: Goal
    role_expectations: dict[RoleId, Expectations] = Field(default_factory=dict)

    @model_validator(mode='after')
    def nonempty_goal(self):
        if not self.goal.strip():
            raise ValueError('Evaluation goal cannot be whitespace')
        return self


class EvaluationBatch(StrictModel):
    version: Literal[1] = 1
    roles: list[EvaluationRole] | None = None
    cases: list[EvaluationCase] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique_case_ids(self):
        from .chat import ROLES, Role, validate_roles
        roles = validate_roles(tuple(Role(**r.model_dump()) for r in self.roles) if self.roles is not None else ROLES)
        if any(set(case.role_expectations) - {r.id for r in roles} for case in self.cases):
            raise ValueError('Unknown expected role in configured team')
        ids = [case.id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError('Evaluation case IDs must be unique')
        return self


class StoredRoleResult(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow')

    status: Literal['running', 'waiting', 'succeeded', 'failed', 'rejected', 'timed_out']
    succeeded: bool
    verification_status: Literal['passed', 'rejected', 'unverified']


class StoredCase(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow', allow_inf_nan=False)

    id: CaseId
    task_id: str | None
    status: Literal['running', 'waiting', 'succeeded', 'failed', 'rejected', 'timed_out']
    succeeded: bool
    failure: str | None
    duration_seconds: float = Field(ge=0)
    duration_final: bool
    tool_task_count: int = Field(ge=0)
    role_tasks: list[StoredRoleResult]


class StoredReport(BaseModel):
    model_config = ConfigDict(strict=True, extra='ignore')

    version: Literal[1]
    batch: EvaluationBatch
    run_db: str = Field(min_length=1)
    engine: Literal['langgraph-human']
    started_at: str
    interrupted: bool
    cases: list[StoredCase]

    @model_validator(mode='after')
    def matching_cases(self):
        ids = [case.id for case in self.cases]
        roots = [case.task_id for case in self.cases if case.task_id is not None]
        if len(set(ids)) != len(ids) or len(set(roots)) != len(roots):
            raise ValueError('Repeated case or root task in evaluation report')
        if not set(ids) <= {case.id for case in self.batch.cases}:
            raise ValueError('Evaluation report refers to unknown cases')
        if any(case.task_id is None and (case.succeeded or case.status != 'failed')
               for case in self.cases):
            raise ValueError('An unrecorded task cannot be completed successfully')
        datetime.fromisoformat(self.started_at)
        return self


def _read_json(path):
    from .orchestrator import _reject_json_constant, _unique_json_object
    return json.loads(Path(path).read_text(encoding='utf-8-sig'),
                      object_pairs_hook=_unique_json_object,
                      parse_constant=_reject_json_constant)


def load_batch(path):
    return EvaluationBatch.model_validate(_read_json(path))


def _descendants(run_log, root_id):
    records, seen = [], {root_id}
    pending = list(reversed(run_log.children(root_id)))
    while pending:
        record = pending.pop()
        if record.task_id in seen:
            raise ValueError('Task log contains a repeated child: ' + record.task_id)
        seen.add(record.task_id)
        records.append(record)
        pending.extend(reversed(run_log.children(record.task_id)))
    return records


def _close_crashed_tasks(run_log, root_id, detail):
    for record in reversed(_descendants(run_log, root_id)):
        if record.status in ('running', 'waiting'):
            run_log.mark_failed(record.task_id, detail)
    root = run_log.get(root_id)
    if root is not None and root.status in ('running', 'waiting', 'succeeded'):
        run_log.mark_failed(root_id, detail)


def _runner_root_id(runner):
    state = getattr(runner, 'state', None)
    return state.get('root_id') if isinstance(state, dict) else None


def _duration(record, observed_at):
    return (record.duration_seconds if record.ended_at is not None else
            max(0.0, (datetime.fromisoformat(observed_at) -
                      datetime.fromisoformat(record.started_at)).total_seconds()))


def _delivery_checks(expectations, record, delivery, run_log, task_ids):
    if expectations is None:
        return {'succeeded': False, 'verification_status': 'unverified', 'checks': []}
    text = delivery.get('text', '') if delivery is not None else ''
    checks = [
        {'id': 'answer_%s' % index, 'kind': 'text_contains', 'expected': value,
         'passed': value in text}
        for index, value in enumerate(expectations.expected_answer_contains)
    ]
    evidence = delivery.get('evidence', {}) if delivery is not None else {}
    source_tasks = {}
    for key, value in evidence.items():
        source = run_log.get(key)
        if (key not in task_ids or source is None or source.kind != 'tool'
                or source.status != 'succeeded' or source.owner != value['owner']):
            raise ValueError('Delivery cites invalid tool evidence: ' + key)
        source_tasks[key] = source.parent_task_id
    outcome = check_delivery(expectations.verification_policy, {
        'role': record.owner, 'text': text, 'evidence': evidence, 'source_tasks': source_tasks,
    })
    checks.extend(outcome['checks'])
    passed = (delivery is not None and record.status == 'succeeded'
              and all(check['passed'] for check in checks))
    return {'succeeded': passed, 'verification_status': 'passed' if passed else 'rejected',
            'checks': checks}


def score_case(case, run_log, root_id, events, *, failure=None, fallback_duration=0.0,
               verify_deliveries=True):
    root = run_log.get(root_id) if root_id is not None else None
    descendants = _descendants(run_log, root_id) if root is not None else []
    roles = [record for record in descendants if record.kind == 'role']
    tools = [record for record in descendants if record.kind == 'tool']
    task_ids = {record.task_id for record in descendants}
    deliveries = {}
    for event in events if verify_deliveries else ():
        if event.get('kind') == 'finished' and event.get('task_id') in task_ids:
            record = run_log.get(event['task_id'])
            if record.owner != event.get('role'):
                raise ValueError('Delivery role does not match task owner')
            deliveries[record.task_id] = event
    leads = [record for record in roles if record.parent_task_id == root_id]
    if verify_deliveries and len(leads) > 1:
        raise ValueError('Expected at most one lead role task')
    lead = leads[0] if len(leads) == 1 else None
    final = deliveries.get(lead.task_id) if lead is not None else None
    if final is not None and final.get('recipient') != 'human':
        final = None
    observed_at = run_log._now()
    root_check = (_delivery_checks(case if verify_deliveries else None,
                                  lead, final, run_log, task_ids)
                  if lead is not None else
                  {'succeeded': False, 'verification_status': 'unverified', 'checks': []})
    role_results = []
    for record in roles:
        expected = case.role_expectations.get(record.owner)
        if expected is None and lead is not None and record.task_id == lead.task_id:
            expected = case
        outcome = _delivery_checks(expected if verify_deliveries else None,
                                   record, deliveries.get(record.task_id),
                                   run_log, task_ids)
        role_results.append({
            'task_id': record.task_id, 'parent_task_id': record.parent_task_id,
            'owner': record.owner, 'status': record.status,
            'started_at': record.started_at, 'ended_at': record.ended_at,
            'duration_seconds': _duration(record, observed_at),
            'duration_final': record.ended_at is not None,
            'answer': deliveries.get(record.task_id, {}).get('text'),
            **outcome,
        })
    missing_roles = sorted(set(case.role_expectations) - {record.owner for record in roles})
    succeeded = (verify_deliveries and failure is None
                 and root is not None and root.status == 'succeeded'
                 and root_check['succeeded'] and not missing_roles)
    if not succeeded and failure is None:
        if root is None:
            failure = 'Root task was not recorded'
        elif root.status != 'succeeded':
            failure = root.error or 'Root task is ' + root.status
        elif missing_roles:
            failure = 'Required role tasks were not created: ' + ', '.join(missing_roles)
        else:
            failure = 'Final delivery did not satisfy trusted expectations'
    waiting_events = [event for event in events if event.get('kind') == 'human_waiting']
    pending_request = None
    if root is not None and root.status == 'waiting' and waiting_events:
        latest = waiting_events[-1]
        pending_request = {'request_id': latest['request_id'], 'role': latest['role'],
                           'kind': latest['kind_requested']}
    return {
        'id': case.id, 'task_id': root_id,
        'status': root.status if root is not None else 'failed',
        'started_at': root.started_at if root is not None else None,
        'ended_at': root.ended_at if root is not None else None,
        'succeeded': succeeded, 'failure': failure,
        'pending_request': pending_request,
        'observed_at': observed_at,
        'duration_seconds': _duration(root, observed_at) if root is not None else fallback_duration,
        'duration_final': root is None or root.ended_at is not None,
        'answer': final.get('text') if final is not None else None,
        'verification_status': root_check['verification_status'],
        'checks': root_check['checks'], 'missing_roles': missing_roles,
        'role_tasks': role_results,
        'tool_task_count': len(tools),
        'tool_failures': sum(record.status != 'succeeded' for record in tools),
        'unclassified_task_count': sum(record.kind == 'task' for record in descendants),
    }


def _report(batch, results, started_at, interrupted=False):
    roles = [task for result in results for task in result['role_tasks']]
    duration = sum(result['duration_seconds'] for result in results)
    return {
        'version': 1, 'started_at': started_at,
        'observed_at': datetime.now(timezone.utc).isoformat(),
        'interrupted': interrupted,
        'batch': batch.model_dump(),
        'summary': {
            'root_tasks': {
                'succeeded': sum(result['succeeded'] for result in results),
                'total': len(batch.cases),
                'completion_rate': sum(result['succeeded'] for result in results) / len(batch.cases),
            },
            'role_tasks': {
                'succeeded': sum(task['succeeded'] for task in roles),
                'total': len(roles),
                'completion_rate': sum(task['succeeded'] for task in roles) / len(roles) if roles else None,
                'unverified': sum(task['verification_status'] == 'unverified' for task in roles),
            },
            'role_process_succeeded': sum(task['status'] == 'succeeded' for task in roles),
            'not_started': len(batch.cases) - len(results),
            'pending': sum(result['status'] in ('waiting', 'running') for result in results),
            'tool_tasks_excluded': sum(result['tool_task_count'] for result in results),
            'total_duration_seconds': duration,
            'average_root_duration_seconds': duration / len(results) if results else None,
            'durations_final': len(results) == len(batch.cases) and all(
                result['duration_final'] for result in results),
        },
        'cases': list(results),
    }


def evaluate_batch(batch, run_log, runner_factory: Callable, on_case_complete=None):
    batch = batch if isinstance(batch, EvaluationBatch) else EvaluationBatch.model_validate(batch)
    started_at = datetime.now(timezone.utc).isoformat()
    results = []
    interrupted = False
    for case in batch.cases:
        started = time.monotonic()
        runner, root_id, failure = None, None, None
        try:
            runner = runner_factory(case)
            turn = runner.run(case.goal)
            root_id = turn.task_id
        except (Exception, KeyboardInterrupt) as exc:
            failure = '%s: %s' % (type(exc).__name__, exc)
            root_id = _runner_root_id(runner)
            if root_id is not None and run_log.get(root_id) is not None:
                _close_crashed_tasks(run_log, root_id, failure)
            interrupted = isinstance(exc, KeyboardInterrupt)
        try:
            result = score_case(case, run_log, root_id, getattr(runner, 'events', ()),
                                failure=failure, fallback_duration=time.monotonic() - started)
        except (ValueError, TypeError, KeyError) as exc:
            detail = 'Scoring failed: %s: %s' % (type(exc).__name__, exc)
            failure = failure + '\n' + detail if failure else detail
            if root_id is not None and run_log.get(root_id) is not None:
                _close_crashed_tasks(run_log, root_id, failure)
            result = score_case(case, run_log, root_id, (), failure=failure,
                                fallback_duration=time.monotonic() - started,
                                verify_deliveries=False)
        results.append(result)
        if on_case_complete is not None:
            on_case_complete(result, runner, _report(batch, results, started_at, interrupted))
        if interrupted:
            break
    return _report(batch, results, started_at, interrupted)


def _write_report(path, report):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _reserve_report(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        stream.write('{}\n')


def _exit_code(report):
    if report['interrupted']:
        return 130
    if report['summary']['pending']:
        return 2
    roots = report['summary']['root_tasks']
    return 0 if roots['succeeded'] == roots['total'] else 1


def evaluate_file(cases_path, report_path, client, timeout=300):
    from .github_tools import configured_adapters
    from .human_orchestrator import HumanOrchestrator
    from .runlog import SQLiteRunLog
    from .webtools import WebTools

    batch = load_batch(cases_path)
    run_log = SQLiteRunLog()
    report_path = (Path(report_path) if report_path is not None else
                   run_log.path.parent / 'evaluations' / (str(uuid4()) + '.json'))
    _reserve_report(report_path)
    metadata = {'run_db': str(run_log.path.resolve()), 'engine': 'langgraph-human'}
    _write_report(report_path, {**_report(batch, [], datetime.now(timezone.utc).isoformat()), **metadata})

    def runner_factory(case):
        def progress(event):
            print('[%s] %s | %s' % (event['kind'], event['role'], event['task_id']),
                  file=sys.stderr, flush=True)
        return HumanOrchestrator(client, run_log, on_event=progress, human_timeout=timeout,
                                 adapters=configured_adapters(), web_tools=WebTools(),
                                 verification_policy=case.verification_policy,
                                 **({'roles': tuple(Role(**r.model_dump()) for r in batch.roles)} if batch.roles is not None else {}))

    def save_case(result, runner, partial):
        _write_report(report_path, {**partial, **metadata})
        if runner is not None and runner.events and result['task_id']:
            trace = run_log.path.parent / 'traces' / (result['task_id'] + '.md')
            try:
                runner.save_trace(trace)
            except (OSError, UnicodeError) as exc:
                print('Trace could not be saved: %s: %s' % (trace, exc), file=sys.stderr)

    report = {**evaluate_batch(batch, run_log, runner_factory, save_case), **metadata}
    _write_report(report_path, report)
    print('Evaluation report: %s' % report_path, file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return _exit_code(report)


def rescore_file(source_path, report_path):
    """Read durable checkpoints only; never resume, approve or execute a task."""
    from .human_orchestrator import HumanOrchestrator
    from .runlog import SQLiteRunLog

    try:
        source = StoredReport.model_validate(_read_json(source_path))
    except (ValidationError, ValueError) as exc:
        raise ValueError('Invalid evaluation report: %s' % exc) from None
    batch = source.batch
    db = Path(source.run_db)
    if not db.is_file():
        raise ValueError('Evaluation database is missing: ' + str(db))
    run_log = SQLiteRunLog(db)
    runner = HumanOrchestrator(None, run_log)
    results = []
    old_results = {result.id: result for result in source.cases}
    for case in batch.cases:
        old = old_results.get(case.id)
        if old is None:
            continue
        root_id = old.task_id
        if root_id is None:
            results.append(old.model_dump())
            continue
        root = run_log.get(root_id)
        if root is None or root.parent_task_id is not None or root.kind != 'root':
            raise ValueError('No matching root task record: ' + root_id)
        with runner._graph() as graph:
            snapshot = graph.get_state(runner._config(root_id)).values.get('snapshot')
        if snapshot is None:
            if root.status not in ('failed', 'rejected', 'timed_out'):
                raise ValueError('No matching durable graph checkpoint: ' + root_id)
            results.append(score_case(
                case, run_log, root_id, (),
                failure=root.error or 'Terminal failure without a durable graph checkpoint',
                verify_deliveries=False))
            continue
        if snapshot.get('root_id') != root_id:
            raise ValueError('No matching durable graph checkpoint: ' + root_id)
        if snapshot.get('goal') != case.goal:
            raise ValueError('Evaluation case goal does not match the executed task: ' + case.id)
        results.append(score_case(case, run_log, root_id, snapshot['events']))
    report = {**_report(batch, results, source.started_at, source.interrupted),
              'run_db': str(db.resolve()), 'engine': source.engine,
              'rescored_from': str(Path(source_path).resolve())}
    report_path = Path(report_path)
    _reserve_report(report_path)
    _write_report(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return _exit_code(report)
