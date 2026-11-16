"""Run the supplied Mid_Test scenarios with their four-role teams."""
import argparse
import hashlib
import json
import os
import platform
import sys
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MID_TEST = ROOT / 'Mid_Test'
sys.path.insert(0, str(ROOT))

from multiagent.hkgai import HKGAIClient, ModelError, RetryableModelError, load_env
from multiagent.deepseek import DeepSeekClient
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.human import HumanStore
from multiagent.runlog import SQLiteRunLog
from multiagent.team import TeamWorkspaceFactory, discover_scenarios, handoff_context
from multiagent.webtools import WebTools
from multiagent.evaluation import _write_report
from multiagent.chat import TaskResult, Turn


def _configure_model_timeout(timeout, provider='hkgai'):
    variable = ('DEEPSEEK_TIMEOUT_SECONDS' if provider == 'deepseek'
                else 'HKGAI_TIMEOUT_SECONDS')
    if timeout is not None:
        os.environ[variable] = str(timeout)
    else:
        os.environ.setdefault(variable, '120')


def _create_client(provider):
    if provider == 'deepseek':
        return DeepSeekClient()
    if provider == 'hkgai':
        return HKGAIClient()
    raise ValueError('Unknown model provider')


class BoundedClient:
    def __init__(self, client, limit, requests=0, retry_gateway_once=False,
                 request_metrics=()):
        self.client, self.limit = client, limit
        self.requests = requests
        self.retry_gateway_once = retry_gateway_once
        self.request_metrics = list(request_metrics)

    def budget_status(self):
        return {'requests_used': self.requests, 'request_limit': self.limit,
                'requests_remaining': self.limit - self.requests}

    def _count(self):
        if self.requests >= self.limit:
            raise ModelError('Scenario model-call limit reached; evidence was preserved.')
        self.requests += 1

    def _attempt(self, callback, operation, input_chars):
        self._count()
        index = self.requests
        label = getattr(self.client, 'label', 'model')
        print('[%s request %s/%s] %s started; input_chars=%s; timeout=%ss' %
              (label, index, self.limit, operation, input_chars,
               getattr(self.client, 'timeout', '?')), file=sys.stderr, flush=True)
        started = time.perf_counter()
        status = 'failed'
        try:
            result = callback()
            status = 'succeeded'
            return result
        finally:
            elapsed = time.perf_counter() - started
            self.request_metrics.append({
                'request_index': index, 'operation': operation, 'status': status,
                'duration_seconds': round(elapsed, 6), 'input_chars': input_chars,
            })
            print('[%s request %s/%s] %s; elapsed=%.2fs; remaining=%s' %
                  (label, index, self.limit, status, elapsed, self.limit - self.requests),
                  file=sys.stderr, flush=True)

    def _call(self, callback, operation, input_chars):
        try:
            return self._attempt(callback, operation, input_chars)
        except RetryableModelError as exc:
            if not self.retry_gateway_once or exc.status_code not in (502, 503, 504):
                raise
            if self.requests >= self.limit:
                raise ModelError('Scenario model-call limit reached; evidence was preserved.') from exc
            print('%s; retrying once after 1 second.' % exc,
                  file=sys.stderr, flush=True)
            time.sleep(1)
            return self._attempt(callback, operation, input_chars)

    def complete(self, messages):
        return self._call(lambda: self.client.complete(messages), 'complete',
                          sum(len(message['content']) for message in messages))

    def complete_structured(self, messages, schema=None):
        return self._call(
            lambda: self.client.complete_structured(messages, schema=schema),
            'complete_structured', sum(len(message['content']) for message in messages))

    def extract_task_requirements(self, goal):
        return self._call(lambda: self.client.extract_task_requirements(goal),
                          'extract_task_requirements', len(goal))


def _write_json(path, value):
    _write_report(path, value)


def _respond_to_waiting(runner, turn, on_update=None):
    if on_update is not None:
        on_update(turn)
    while turn.status == 'waiting':
        requests = [item for item in runner.store.pending() if item['root_id'] == turn.task_id]
        if len(requests) != 1:
            raise RuntimeError('Expected exactly one pending human request for this task')
        request = requests[0]
        print('\n待处理人工请求 %s：%s' % (request['request_id'], request['kind']))
        print(json.dumps(json.loads(request['payload']), ensure_ascii=False, indent=2))
        if request['kind'] == 'clarify':
            answer = input('请回复团队的问题：').strip()
            if not answer:
                print('答复不能为空。')
                continue
            turn = runner.resume(request['request_id'], 'answer', answer)
        else:
            choice = input('如确认上述具体操作，请输入 approve；拒绝请输入 reject：').strip()
            if choice not in ('approve', 'reject'):
                print('未执行操作；请输入 approve 或 reject。')
                continue
            turn = runner.resume(request['request_id'], choice)
        if on_update is not None:
            on_update(turn)
    return turn


def _file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


_SCENARIO_1_BOOKING_SCOPE = """用户已确认的补充口径，请直接实现、测试和交付，不再澄清这些已确定事项：
1. 预置Aurora、Beacon、Cedar三个示例房间；容量暂不填，房间清单后续可配置。
2. 营业时间为09:00–18:00，预订粒度30分钟，不允许跨日。
3. 允许背靠背预订；同一房间的有效预约不得重叠。预约须在营业时段内，不额外增加最长时长或提前预订天数限制。
4. 取消后立即释放时段，但保留原记录并标记cancelled，供后续看板统计；本次不增加修改预约功能。
5. 只填写预订人姓名，不增加登录账号。
6. 统一香港时间（UTC+8）；交付本地运行、浏览器可访问的零第三方依赖网页应用，暂不部署公网。
7. 不导入历史表格。新系统可使用JSON文件持久化；后续看板沿用实际权威数据源，不迁移、不双写。
8. 按这些口径完成实现、自测，并通过delegate的顶层artifacts字段显式交接实际源码及运行依赖给QA验证。默认假设和已知限制写入使用说明，不把尚未执行的测试声称为通过。
这些口径不等于已经实现或测试通过，不自动批准任何外部操作；其他确实缺失且影响实现的新信息仍可按原人工流程询问。"""


_SCENARIO_1_DASHBOARD_SCOPE = """用户已确认的补充口径，请直接实现、测试和交付，不再澄清这些已确定事项：
1. 本次基于已有预订系统增加只读统计看板，不修改原预约流程或记录。按预订开始日期归属，日期范围包含首尾两天。沿用不跨日预约规则；已确认营业时间为09:00–18:00，不改为08:00–20:00。若现有实现与已确认规则有偏差，明确报告，不静默改动原系统或数据。
2. 默认最近30个自然日（含今天），最大跨度365天，两者可配置。
3. 预订次数、预留时长、最忙日期和时段只统计未取消(active)的预约；取消次数单独统计。
4. 取消率=所选预约日期范围内取消预约数÷该范围内全部预约数（含已取消和未取消）；分母为零时显示“—”。
5. 最忙时段使用30分钟粒度，不按小时；按有效预约占用分钟数降序排列，同时展示预约次数。
6. 容量仅作为已有的可选字段展示，不强制补填；本次不新增利用率指标。
7. 保持零第三方依赖，使用Python标准库及内联SVG/CSS。保留实际现有的权威数据源：已有SQLite就只读SQLite；已有JSON（如bookings.json）则选A，只读JSON。本次不迁移、不导入、不同步、不双写、不修改预约记录；SQLite改造另开任务。先读取实际源码确认真实数据结构，不仅凭交接文本断言存储格式。
8. 由dev先完成实际实现、服务接口和页面集成、自测，再通过delegate的顶层artifacts字段显式交接本次实际源码及全部运行依赖给QA；文字中声称已交接不算授权。QA在独立沙箱使用独立测试数据验证这些实际副本，不另写参考实现代替验收，不凭空改写接口契约。若缺本次源码或依赖，使用request_artifacts行动向直接委派者只请求所需源文件路径，不读取前次任务的旧artifacts快照，不转发私有诊断；dev补齐并重新显式授权后再验收。release整理真实证据和使用说明。
这些口径不等于已经实现或测试通过，不自动批准任何外部操作；其他确实缺失且影响实现的新信息仍可按原人工流程询问。"""


def _task_prompt(scenario, index):
    original = scenario.tasks[index - 1]
    scope = None
    if scenario.scenario_id == 'scenario_1':
        if index == 1:
            scope = _SCENARIO_1_BOOKING_SCOPE
        elif index == 2:
            scope = _SCENARIO_1_DASHBOARD_SCOPE
    return (original + '\n\n【用户已确认的补充要求】\n' + scope if scope else original), scope


def _manifest_for(scenario, timeout, model_call_limit, client,
                  retry_gateway_once=False, provider='hkgai', max_task_steps=None):
    runtime_paths = (
        Path(__file__).resolve(),
        *sorted((ROOT / 'multiagent').glob('*.py')),
        ROOT / 'pyproject.toml',
        ROOT / 'uv.lock',
    )
    runtime_hash_input = ''.join(
        '%s:%s\n' % (path.relative_to(ROOT).as_posix(), _file_sha256(path))
        for path in runtime_paths)
    tasks = []
    for index, path in enumerate(scenario.task_paths, start=1):
        prompt, scope = _task_prompt(scenario, index)
        tasks.append({'index': index, 'source': str(path), 'sha256': _file_sha256(path),
                      'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                      'confirmed_scope': scope})
    supplemented = any(item['confirmed_scope'] is not None for item in tasks)
    return {
        'version': 2,
        'scenario_id': scenario.scenario_id,
        'title': scenario.title,
        'role_ids': [role.id for role in scenario.roles],
        'python_version': platform.python_version(),
        'role_initialization': {
            'source': str(scenario.role_path),
            'sha256': _file_sha256(scenario.role_path),
        },
        'tasks': tasks,
        'task_input_mode': ('original_with_user_confirmed_scope' if supplemented else 'original'),
        'software_delivery': (scenario.scenario_id == 'scenario_1'
                              and {'dev', 'qa', 'release'} <= {role.id for role in scenario.roles}),
        'runtime_sha256': hashlib.sha256(runtime_hash_input.encode('utf-8')).hexdigest(),
        'model': client.model,
        'provider': provider,
        'experiment_only': provider != 'hkgai' or supplemented,
        'structured_output_mode': ('json_object_with_local_validation'
                                   if provider == 'deepseek' else 'json_schema'),
        'model_url': client.url,
        'model_timeout_seconds': client.timeout,
        'model_call_limit': model_call_limit,
        'max_steps_per_task': max_task_steps if max_task_steps is not None else model_call_limit,
        'retry_gateway_once': retry_gateway_once,
        'human_timeout_seconds': timeout,
    }


def _validate_docker():
    try:
        info = subprocess.run(
            ['docker', 'info', '--format', '{{.OSType}}'],
            capture_output=True, text=True, encoding='utf-8', timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError('Docker Engine is unavailable; start Linux containers first') from exc
    if info.returncode or info.stdout.strip() != 'linux':
        raise RuntimeError('A running Docker Linux Engine is required: ' + info.stderr.strip())
    image = subprocess.run(
        ['docker', 'image', 'inspect', 'python:3.12-slim'],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    if image.returncode:
        raise RuntimeError('Required local image python:3.12-slim is missing; pull it before running')


def _ask_resume_decision(runner, request_id):
    request = runner.store.get(request_id)
    if request['status'] != 'waiting':
        raise ValueError('Human request is not pending')
    print('\n待处理人工请求 %s：%s' % (request_id, request['kind']))
    print(json.dumps(json.loads(request['payload']), ensure_ascii=False, indent=2))
    if request['kind'] == 'clarify':
        answer = input('请回复团队的问题：').strip()
        if not answer:
            raise ValueError('Clarification answer cannot be empty')
        return 'answer', answer
    choice = input('如确认上述具体操作，请输入 approve；拒绝请输入 reject：').strip()
    if choice not in ('approve', 'reject'):
        raise ValueError('No operation was executed; enter approve or reject')
    return choice, None


@contextmanager
def _scenario_lock(output):
    path = output / 'runner.lock'
    try:
        with path.open('x', encoding='utf-8') as stream:
            stream.write(str(os.getpid()) + '\n')
    except FileExistsError as exc:
        raise RuntimeError('Scenario is already claimed; inspect runner.lock and its process '
                           'before removing a stale lock') from exc
    try:
        yield
    finally:
        path.unlink()


def _read_boundary(scenario, output, manifest, records):
    path = output / 'continuation.json'
    if not path.is_file():
        raise ValueError('No saved task boundary; old runs cannot be reconstructed')
    saved = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(saved, dict) or not isinstance(saved.get('workspace'), dict):
        raise ValueError('Invalid saved task boundary')
    if (saved.get('version') != 1 or saved.get('status') not in ('ready', 'blocked')
            or not records or not 0 < len(records) < len(scenario.tasks)
            or any(item['status'] != 'succeeded' or item['task_index'] != index
                   for index, item in enumerate(records, 1))
            or saved.get('completed_task_index') != len(records)
            or saved.get('root_task_id') != records[-1]['root_task_id']
            or saved.get('role') not in manifest['role_ids']
            or saved.get('records_sha256') != _file_sha256(output / 'results.json')
            or saved.get('manifest_sha256') != _file_sha256(output / 'manifest.json')
            or saved.get('workspace', {}).get('roles') != manifest['role_ids']):
        raise ValueError('Saved task boundary is consumed, invalid or no longer matches the evidence')
    return saved


def _discard_continuation(scenario, output):
    with _scenario_lock(output):
        manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
        records = json.loads((output / 'results.json').read_text(encoding='utf-8'))
        if manifest['role_ids'] != [role.id for role in scenario.roles]:
            raise ValueError('Saved team does not match the selected scenario')
        saved = _read_boundary(scenario, output, manifest, records)
        log = SQLiteRunLog(output / 'runs.sqlite3')
        if HumanStore(log).pending():
            raise ValueError('Pending human requests cannot be discarded through a task boundary')
        factory = TeamWorkspaceFactory(scenario.roles)
        factory.discard(saved['workspace'], log, saved['root_task_id'])
        saved['status'] = 'discarded'
        saved['discarded_at'] = datetime.now(timezone.utc).isoformat()
        _write_json(output / 'continuation.json', saved)
        print('Discarded only the saved team workspaces; original task evidence was preserved.',
              flush=True)


def _run_scenario(scenario, output, timeout, model_call_limit, resume_request=None,
                  retry_gateway_once=False, provider='hkgai', max_task_steps=None, *,
                  continue_scenario=False):
    if resume_request and continue_scenario:
        raise ValueError('Human resume and task-boundary continuation are separate operations')
    raw_client = _create_client(provider)
    expected_manifest = _manifest_for(
        scenario, timeout, model_call_limit, raw_client, retry_gateway_once, provider,
        max_task_steps)
    if resume_request or continue_scenario:
        if not output.is_dir():
            raise FileNotFoundError('Scenario evidence directory does not exist: ' + str(output))
    else:
        output.mkdir()
    with _scenario_lock(output):
        return _run_scenario_locked(scenario, output, raw_client, expected_manifest,
                                    resume_request, continue_scenario)


def _run_scenario_locked(scenario, output, raw_client, expected_manifest,
                         resume_request, continue_scenario):
    timeout = expected_manifest['human_timeout_seconds']
    model_call_limit = expected_manifest['model_call_limit']
    retry_gateway_once = expected_manifest['retry_gateway_once']
    provider = expected_manifest['provider']
    restoring = bool(resume_request or continue_scenario)
    old_manifest = {}
    if restoring:
        old_manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
        if any(old_manifest.get(key) != value for key, value in expected_manifest.items()):
            raise ValueError('Saved scenario inputs or settings changed; refusing to resume')
        records = json.loads((output / 'results.json').read_text(encoding='utf-8'))
        if resume_request and (not records or records[-1]['status'] != 'waiting'):
            raise ValueError('The last recorded task is not waiting for a human response')
    else:
        records = []
    boundary = _read_boundary(scenario, output, old_manifest, records) if continue_scenario else None
    run_log = SQLiteRunLog(output / 'runs.sqlite3')
    workspace_factory = TeamWorkspaceFactory(scenario.roles)
    previous_calls = old_manifest.get('model_calls_total', 0) if restoring else 0
    if restoring and (type(previous_calls) is not int or not 0 <= previous_calls <= model_call_limit
                      or records[-1].get('model_calls_total') != previous_calls
                      or [item['request_index'] for item in old_manifest.get('request_metrics', ())]
                         != list(range(1, previous_calls + 1))):
        raise ValueError('Saved request budget or metrics are inconsistent')
    client = BoundedClient(
        raw_client, model_call_limit, previous_calls,
        retry_gateway_once=retry_gateway_once,
        request_metrics=old_manifest.get('request_metrics', ()) if restoring else ())
    runner = HumanOrchestrator(
        client, run_log, execution_factory=workspace_factory,
        max_steps=expected_manifest['max_steps_per_task'],
        human_timeout=timeout, adapters={}, web_tools=WebTools(),
        roles=scenario.roles,
        software_delivery=expected_manifest['software_delivery'])
    if continue_scenario:
        if boundary is None:
            raise ValueError('No saved successful-task boundary')
        if runner.store.pending():
            raise ValueError('A pending human request must use --resume, not --continue')
        workspace_factory.restore(boundary['workspace'], run_log, boundary['root_task_id'])
    manifest = {
        **old_manifest, **expected_manifest, 'model_calls_total': client.requests,
        'request_metrics': client.request_metrics,
        'started_at': (old_manifest.get('started_at') if restoring
                       else datetime.now(timezone.utc).isoformat()),
    }
    if not restoring:
        _write_json(output / 'manifest.json', manifest)
    handoff = None
    preserve_boundary = boundary is not None

    def save_record(index, turn):
        trace = output / ('task_%s.trace.md' % index)
        runner.save_trace(trace)
        record = {
            'task_index': index,
            'root_task_id': turn.task_id,
            'status': turn.status,
            'result': turn.results[0].content if turn.results else '',
            'trace': str(trace),
            'model_calls_total': client.requests,
            'provider': provider,
            'experiment_only': expected_manifest['experiment_only'],
        }
        if len(records) >= index:
            records[index - 1] = record
        else:
            records.append(record)
        _write_json(output / 'results.json', records)
        save_metrics()

    def save_metrics():
        manifest['model_calls_total'] = client.requests
        manifest['request_metrics'] = client.request_metrics
        _write_json(output / 'manifest.json', manifest)

    def announce_task(index, action):
        print('%s / task %s: %s (provider=%s; task_steps=%s; remaining_calls=%s)' %
              (scenario.scenario_id, index, action, provider,
               expected_manifest['max_steps_per_task'],
               client.limit - client.requests), flush=True)

    def save_boundary():
        if boundary is None:
            raise RuntimeError('Cannot save an absent task boundary')
        save_metrics()
        boundary['records_sha256'] = _file_sha256(output / 'results.json')
        boundary['manifest_sha256'] = _file_sha256(output / 'manifest.json')
        _write_json(output / 'continuation.json', boundary)

    def prepare_handoff(index, turn):
        nonlocal boundary, preserve_boundary
        if boundary is None and getattr(workspace_factory, 'preserve_workspace', False):
            session = workspace_factory.session
            if session is None:
                raise RuntimeError('Successful task has no active workspace to retain')
            result = turn.results[0]
            boundary = {
                'version': 1, 'status': 'ready', 'completed_task_index': index,
                'root_task_id': turn.task_id, 'result_task_id': result.task_id,
                'result_parent_task_id': result.parent_task_id, 'role': result.role_id,
                'workspace': session.checkpoint(),
                'events': [event for event in runner.events
                           if event.get('kind') == 'finished' and event.get('recipient') == 'human'
                           and event.get('task_id') == result.task_id
                           and event.get('role') == result.role_id],
            }
            preserve_boundary = True
        if boundary is not None:
            boundary['status'] = 'ready'
            boundary.pop('error', None)
            manifest['scenario_status'] = 'between_tasks'
            save_boundary()
        try:
            context = handoff_context(turn, events=boundary['events'] if boundary else runner.events)
        except ValueError as exc:
            if boundary is None:
                raise
            boundary['status'], boundary['error'] = 'blocked', str(exc)
            manifest['scenario_status'] = 'handoff_blocked'
            save_boundary()
            print('Task %s succeeded, but its next-task handoff is blocked: %s. '
                  'Workspaces were retained; use --continue with the original settings '
                  'or --discard-continuation to release them.' % (index, exc),
                  file=sys.stderr, flush=True)
            return None
        return context

    try:
        if continue_scenario:
            if boundary is None:
                raise ValueError('No saved successful-task boundary')
            previous = records[-1]
            turn = Turn(boundary['root_task_id'], (boundary['role'],), 'task', 'succeeded', (
                TaskResult(boundary['result_task_id'], boundary['result_parent_task_id'],
                           boundary['role'], ('human',), 'task', 'succeeded', previous['result']),))
            handoff = prepare_handoff(previous['task_index'], turn)
            if handoff is None:
                return False
        if resume_request:
            request = runner.store.get(resume_request)
            if request['root_id'] != records[-1]['root_task_id']:
                raise ValueError('Resume request does not match the latest waiting task')
            decision, answer = _ask_resume_decision(runner, resume_request)
            index = records[-1]['task_index']
            announce_task(index, 'resuming')
            turn = _respond_to_waiting(
                runner, runner.resume(resume_request, decision, answer),
                lambda updated: save_record(index, updated))
            if turn.status != 'succeeded':
                manifest['completed_at'] = datetime.now(timezone.utc).isoformat()
                save_metrics()
                return False
            if turn.status == 'succeeded' and index < len(scenario.tasks):
                handoff = prepare_handoff(index, turn)
                if handoff is None:
                    return False
        for index in range(1, len(scenario.tasks) + 1):
            if index <= len(records):
                continue
            goal, _scope = _task_prompt(scenario, index)
            if boundary is not None:
                boundary['status'] = 'consumed'
                _write_json(output / 'continuation.json', boundary)
                preserve_boundary = False
                boundary = None
            announce_task(index, 'started')
            turn = _respond_to_waiting(
                runner, runner.run(goal, team_context=handoff),
                lambda updated: save_record(index, updated))
            print('%s / task %s: %s (%s)' %
                  (scenario.scenario_id, index, turn.status, turn.task_id), flush=True)
            if turn.status != 'succeeded':
                break
            if index < len(scenario.tasks):
                handoff = prepare_handoff(index, turn)
                if handoff is None:
                    return False
        manifest['completed_at'] = datetime.now(timezone.utc).isoformat()
        manifest['scenario_status'] = ('succeeded' if len(records) == len(scenario.tasks)
                                       and all(item['status'] == 'succeeded' for item in records)
                                       else 'failed')
        save_metrics()
        return (len(records) == len(scenario.tasks)
                and all(record['status'] == 'succeeded' for record in records))
    finally:
        if not preserve_boundary and not runner.store.pending():
            workspace_factory.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run the supplied four-role Mid_Test scenarios.')
    parser.add_argument('--scenario', default='all',
                        help='scenario_1, scenario_2, scenario_3, or all (default)')
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument('--resume', help='resume a pending human request in one scenario')
    recovery.add_argument('--continue', dest='continue_scenario', action='store_true',
                          help='continue at a saved successful-task boundary without replaying it')
    recovery.add_argument('--discard-continuation', action='store_true',
                          help='release only the saved boundary workspaces; no model requests')
    parser.add_argument('--provider', choices=('hkgai', 'deepseek'), default='hkgai',
                        help='model provider; DeepSeek is for local experiments only')
    parser.add_argument('--output', type=Path, required=True,
                        help='evidence root: new for a run, existing for recovery or discard')
    parser.add_argument('--human-timeout', type=int, default=3600)
    parser.add_argument('--model-timeout', type=int,
                        help='model request timeout in seconds (default: 120 unless configured in environment)')
    parser.add_argument('--retry-gateway-once', action='store_true',
                        help='opt in to one retry per HTTP 502/503/504 response; may incur duplicate charges')
    parser.add_argument('--max-model-calls', type=int, default=200,
                        help='maximum model requests per scenario (1–400, default: 200; higher budgets may increase charges)')
    parser.add_argument('--max-task-steps', type=int,
                        help='model steps per task, including negotiation and repairs (1–400, default: --max-model-calls)')
    parser.add_argument('--dry-run', action='store_true',
                        help='validate and list the scenario inputs without API or Docker calls')
    args = parser.parse_args(argv)
    if not 1 <= args.human_timeout <= 86400:
        parser.error('--human-timeout must be between 1 and 86400 seconds')
    if args.model_timeout is not None and not 1 <= args.model_timeout <= 300:
        parser.error('--model-timeout must be between 1 and 300 seconds')
    if not 1 <= args.max_model_calls <= 400:
        parser.error('--max-model-calls must be between 1 and 400')
    if args.max_task_steps is not None and not 1 <= args.max_task_steps <= 400:
        parser.error('--max-task-steps must be between 1 and 400')
    recovering = bool(args.resume or args.continue_scenario or args.discard_continuation)
    if recovering and args.dry_run:
        parser.error('Recovery options cannot be combined with --dry-run')
    try:
        scenarios = discover_scenarios(MID_TEST)
        by_id = {scenario.scenario_id: scenario for scenario in scenarios}
        if recovering and args.scenario == 'all':
            parser.error('Recovery requires one explicit --scenario')
        if args.scenario == 'all':
            selected = scenarios
        elif args.scenario in by_id:
            selected = (by_id[args.scenario],)
        else:
            parser.error('Unknown scenario; expected one of: ' + ', '.join(by_id))
        if args.dry_run:
            print(json.dumps([
                {'scenario_id': scenario.scenario_id, 'title': scenario.title,
                 'role_ids': [role.id for role in scenario.roles],
                 'task_count': len(scenario.tasks)}
                for scenario in selected], ensure_ascii=False, indent=2))
            return 0
        output = args.output.resolve()
        if args.discard_continuation:
            _discard_continuation(selected[0], output / selected[0].scenario_id)
            return 0
        load_env()
        _configure_model_timeout(args.model_timeout, args.provider)
        _create_client(args.provider)
        if args.provider == 'deepseek':
            print('DeepSeek experiment only; not HKGAI course-model results.',
                  file=sys.stderr, flush=True)
        if any(s.scenario_id == 'scenario_1' for s in selected):
            print('scenario_1 includes user-confirmed booking/dashboard requirements; '
                  'not unchanged Mid_Test results.', file=sys.stderr, flush=True)
        _validate_docker()
        if args.resume or args.continue_scenario:
            scenario = selected[0]
            scenario_output = output / scenario.scenario_id
            return 0 if _run_scenario(
                scenario, scenario_output, args.human_timeout,
                args.max_model_calls, args.resume,
                retry_gateway_once=args.retry_gateway_once,
                provider=args.provider, max_task_steps=args.max_task_steps,
                continue_scenario=args.continue_scenario) else 1
        if output.exists():
            raise FileExistsError('Evidence output already exists: ' + str(output))
        output.mkdir(parents=True)
        passed = True
        for scenario in selected:
            passed = _run_scenario(
                scenario, output / scenario.scenario_id,
                args.human_timeout, args.max_model_calls,
                retry_gateway_once=args.retry_gateway_once,
                provider=args.provider, max_task_steps=args.max_task_steps) and passed
        return 0 if passed else 1
    except (OSError, ValueError, ModelError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Interrupted; pending human requests or saved task boundaries and evidence '
              'are preserved. An already-started ordinary task is not replayed.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
