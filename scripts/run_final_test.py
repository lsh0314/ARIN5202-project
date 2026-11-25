"""Run the single task in final_test with its four-role team and DeepSeek."""
import argparse
import hashlib
import json
import ntpath
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / 'final_test'
sys.path.insert(0, str(ROOT))

from multiagent.deepseek import DeepSeekClient
from multiagent.chat import Role
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.human import digest
from multiagent.hkgai import load_env
from multiagent.runlog import SQLiteRunLog
from multiagent.sandbox import ExecutionSession
from multiagent.team import TeamScenario, TeamWorkspaceFactory
from scripts.run_mid_test import (
    BoundedClient, _ask_resume_decision, _configure_model_timeout,
    _respond_to_waiting, _scenario_lock, _validate_docker, _write_json,
)


SCENARIO_ID = 'final_test_equipment_lending'
EXPECTED_ROLES = {'lead', 'dev', 'qa', 'release'}
WEB_REQUIREMENT = (
    'Additional requester requirement: Deliver this as a local web application with '
    'a browser-accessible user interface, not only a command-line interface. '
    'Keep all original offline and standard-library constraints. Include all '
    'application source files, tests and a README with exact startup and browser '
    'instructions in the files handed to QA. QA must run the application locally '
    'and verify that the web page and the required lending rules work.'
)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_task_package(directory=DEFAULT_INPUT):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Task package must be a local directory: ' + str(directory))
    directory = directory.resolve()
    role_path = directory / '01_role_initialization.md'
    task_path = directory / '02_task.md'
    for path in (role_path, task_path):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError('Task package is missing a regular local file: ' + path.name)

    role_text = role_path.read_text(encoding='utf-8')
    names = {
        match.group(1): match.group(2).strip()
        for match in re.finditer(
            r'^\|\s*`([a-z][a-z0-9_-]{0,31})`\s*\|\s*([^|]+?)\s*\|',
            role_text, re.MULTILINE)
    }
    headings = list(re.finditer(
        r'^##\s+(.+?)\s+\(([a-z][a-z0-9_-]{0,31})\)\s*$',
        role_text, re.MULTILINE))
    roles = []
    for index, heading in enumerate(headings):
        role_id = heading.group(2)
        end = headings[index + 1].start() if index + 1 < len(headings) else len(role_text)
        section = role_text[heading.end():end]
        prompt = re.search(r'```text\s*\n(.*?)\n```', section, re.DOTALL)
        if role_id not in names or prompt is None or not prompt.group(1).strip():
            raise ValueError('Incomplete role definition: ' + role_id)
        roles.append(Role(role_id, names[role_id], prompt.group(1).strip()))
    if len(roles) != 4 or {role.id for role in roles} != EXPECTED_ROLES:
        raise ValueError('Expected exactly the lead/dev/qa/release roles')

    task_text = task_path.read_text(encoding='utf-8')
    blocks = re.findall(r'```(?:text)?\s*\n(.*?)\n```', task_text, re.DOTALL)
    if len(blocks) != 1 or not blocks[0].strip():
        raise ValueError('Expected exactly one nonempty task prompt in ' + str(task_path))
    title_match = re.search(r'^#\s+(Task\s+\d+:\s+.+)$', task_text, re.MULTILINE)
    if title_match is None:
        raise ValueError('Task title is missing')
    scenario = TeamScenario(
        SCENARIO_ID, title_match.group(1), tuple(roles), (blocks[0].strip(),),
        role_path, (task_path,))
    return scenario, {
        'directory': str(directory),
        'role_path': str(role_path),
        'task_path': str(task_path),
        'role_sha256': _sha256(role_path),
        'task_sha256': _sha256(task_path),
        'task_prompt_sha256': hashlib.sha256(
            blocks[0].strip().encode('utf-8')).hexdigest(),
    }


def _runtime_sha256():
    paths = (
        Path(__file__).resolve(),
        *sorted((ROOT / 'multiagent').glob('*.py')),
        ROOT / 'scripts' / 'run_mid_test.py',
        ROOT / 'pyproject.toml',
        ROOT / 'uv.lock',
    )
    content = ''.join(
        '%s:%s\n' % (path.relative_to(ROOT).as_posix(), _sha256(path))
        for path in paths)
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def _expected_manifest(scenario, package_info, timeout, model_call_limit,
                       max_task_steps, human_timeout, client):
    return {
        'version': 1,
        'scenario_id': SCENARIO_ID,
        'title': scenario.title,
        'role_ids': [role.id for role in scenario.roles],
        'task_count': 1,
        'task_input_mode': 'original_task_prompt_with_web_requirement',
        'additional_requirement': WEB_REQUIREMENT,
        'task_package': package_info,
        'software_delivery': True,
        'web_tools_enabled': False,
        'sandbox_network_enabled': False,
        'python_version': sys.version.split()[0],
        'runtime_sha256': _runtime_sha256(),
        'provider': 'deepseek',
        'experiment_only': True,
        'model': client.model,
        'model_url': client.url,
        'model_timeout_seconds': timeout,
        'model_call_limit': model_call_limit,
        'max_steps_per_task': max_task_steps,
        'human_timeout_seconds': human_timeout,
        'retry_gateway_once': False,
        'model_calls_total': 0,
        'request_metrics': [],
    }


def _export_application(events, root_id, session, output):
    final = [event for event in events if event.get('kind') == 'finished'
             and event.get('recipient') == 'human']
    if len(final) != 1 or session is None:
        raise RuntimeError('Cannot find the completed task or its active workspace for export')
    bundle = final[0].get('software_qa_bundle_sha256')
    manifests = [item.get('artifact_manifest') for item in final[0].get('evidence', {}).values()
                 if item.get('owner') == 'qa' and item.get('operation') in ('test', 'run')
                 and item.get('artifact_manifest', {}).get('bundle_sha256') == bundle]
    if not bundle or not manifests or any(item != manifests[0] for item in manifests):
        raise RuntimeError('No unambiguous QA-verified application bundle was selected')
    manifest = manifests[0]
    if (manifest.get('source_owner') != 'dev' or manifest.get('recipient') != 'qa'
            or manifest.get('source_root_task_id') != root_id
            or digest({k: v for k, v in manifest.items() if k != 'bundle_sha256'}) != bundle):
        raise RuntimeError('Application bundle identity or digest is invalid')
    files = manifest.get('files')
    if not isinstance(files, list) or not files:
        raise RuntimeError('QA-verified application bundle is empty')
    destination = output / 'application'
    if destination.exists():
        raise FileExistsError('Application export already exists: ' + str(destination))
    exported = []
    seen = set()
    with tempfile.TemporaryDirectory(prefix='.application-export-', dir=output) as temp:
        staging = Path(temp) / 'application'
        staging.mkdir()
        for item in files:
            path = item.get('path')
            if not isinstance(path, str) or not path:
                raise ValueError('Invalid application artifact path')
            parts = path.split('/')
            if (any(part in ('', '.', '..') for part in parts)
                    or any(ntpath.isreserved(part) for part in parts)
                    or any(re.search(r'[\\:<>"|?*\x00-\x1f]', part) or part.endswith((' ', '.'))
                           for part in parts)
                    or PurePosixPath(path).is_absolute()
                    or path.casefold() in seen):
                raise ValueError('Unsafe or duplicate application artifact path: ' + path)
            seen.add(path.casefold())
            expected_local = manifest['workspace_path'] + '/' + path
            if item.get('local_path') != expected_local:
                raise RuntimeError('Application snapshot path does not match its manifest')
            turn = session.call_tool('qa', 'read', expected_local)
            if (turn.status != 'succeeded' or len(turn.results) != 1
                    or turn.results[0].role_id != 'qa'
                    or turn.results[0].status != 'succeeded'
                    or not isinstance(turn.results[0].stdout, str)):
                raise RuntimeError('Cannot read verified application artifact: ' + path)
            content = turn.results[0].stdout.encode('utf-8')
            if hashlib.sha256(content).hexdigest() != item.get('sha256'):
                raise RuntimeError('Verified application artifact changed: ' + path)
            target = staging.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            exported.append({'path': path, 'sha256': item['sha256']})
        os.replace(staging, destination)
    return {'directory': str(destination), 'bundle_sha256': bundle, 'files': exported}


def recover_export(output):
    output = Path(output).resolve()
    with _scenario_lock(output):
        manifest_path = output / 'manifest.json'
        results_path = output / 'results.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        results = json.loads(results_path.read_text(encoding='utf-8'))
        if (manifest.get('scenario_id') != SCENARIO_ID
                or manifest.get('scenario_status') != 'export_failed'
                or len(results) != 1 or results[0].get('status') != 'succeeded'
                or not isinstance(manifest.get('workspace_checkpoint'), dict)):
            raise ValueError('Saved experiment is not a completed task with a preserved export failure')
        trace = (output / 'task_1.trace.md').read_text(encoding='utf-8')
        events = [json.loads(block) for block in re.findall(
            r'^```json\n(.*?)\n```$', trace, re.MULTILINE | re.DOTALL)]
        root_id = results[0]['root_task_id']
        session = ExecutionSession.restore(manifest['workspace_checkpoint'], None, root_id)
        application = _export_application(events, root_id, session, output)
        results[0]['application'] = application
        _write_json(results_path, results)
        manifest['application'] = application
        manifest['scenario_status'] = 'succeeded'
        manifest['export_recovered_at'] = datetime.now(timezone.utc).isoformat()
        _write_json(manifest_path, manifest)
        print('Application exported to: ' + application['directory'], flush=True)


def run_experiment(scenario, package_info, output, timeout=300,
                   model_call_limit=400, max_task_steps=None,
                   human_timeout=3600, resume_request=None):
    output = Path(output).resolve()
    if output == Path(package_info['directory']).resolve() or (
            Path(package_info['directory']).resolve() in output.parents):
        raise ValueError('Experiment output must not be inside the task input directory')
    _configure_model_timeout(timeout, 'deepseek')
    raw_client = DeepSeekClient()
    steps = max_task_steps if max_task_steps is not None else model_call_limit
    expected = _expected_manifest(
        scenario, package_info, timeout, model_call_limit, steps,
        human_timeout, raw_client)
    if not resume_request:
        output.mkdir(parents=True, exist_ok=False)
    elif not output.is_dir():
        raise FileNotFoundError('Resume output directory does not exist: ' + str(output))

    with _scenario_lock(output):
        manifest_path = output / 'manifest.json'
        results_path = output / 'results.json'
        if resume_request:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if any(manifest.get(key) != value for key, value in expected.items()
                   if key not in ('model_calls_total', 'request_metrics')):
                raise ValueError('Saved task inputs or experiment settings changed; refusing to resume')
            results = json.loads(results_path.read_text(encoding='utf-8'))
            if (len(results) != 1 or results[0].get('status') != 'waiting'
                    or manifest.get('scenario_status') != 'waiting'
                    or not 0 <= manifest.get('model_calls_total', -1) <= model_call_limit
                    or results[0].get('model_calls_total') != manifest['model_calls_total']
                    or [item.get('request_index') for item in manifest['request_metrics']]
                       != list(range(1, manifest['model_calls_total'] + 1))):
                raise ValueError('Saved task is not a valid pending human request')
            previous_calls = manifest['model_calls_total']
            previous_metrics = manifest['request_metrics']
        else:
            manifest = {
                **expected,
                'started_at': datetime.now(timezone.utc).isoformat(),
                'scenario_status': 'running',
            }
            results = []
            previous_calls, previous_metrics = 0, []
            _write_json(manifest_path, manifest)

        log = SQLiteRunLog(output / 'runs.sqlite3')
        client = BoundedClient(
            raw_client, model_call_limit, previous_calls,
            retry_gateway_once=False, request_metrics=previous_metrics)
        workspace_factory = TeamWorkspaceFactory(scenario.roles)
        runner = HumanOrchestrator(
            client, log, execution_factory=workspace_factory,
            max_steps=steps, human_timeout=human_timeout, adapters={},
            roles=scenario.roles, software_delivery=True, web_tools=None)

        def persist(turn):
            runner.save_trace(output / 'task_1.trace.md')
            result = {
                'task_index': 1,
                'root_task_id': turn.task_id,
                'status': turn.status,
                'result': turn.results[0].content if turn.results else '',
                'trace': str(output / 'task_1.trace.md'),
                'model_calls_total': client.requests,
                'provider': 'deepseek',
                'experiment_only': True,
            }
            if results:
                results[0] = result
            else:
                results.append(result)
            _write_json(results_path, results)
            manifest['model_calls_total'] = client.requests
            manifest['request_metrics'] = client.request_metrics
            manifest['scenario_status'] = (
                'waiting' if turn.status == 'waiting' else 'running')
            _write_json(manifest_path, manifest)

        preserve_workspace = False
        try:
            if resume_request:
                if len(runner.store.pending()) != 1:
                    raise ValueError('Expected exactly one pending human request')
                pending = runner.store.get(resume_request)
                root_id = results[0]['root_task_id']
                if pending['root_id'] != root_id or pending['status'] != 'waiting':
                    raise ValueError('Resume request does not match the saved task')
                decision, answer = _ask_resume_decision(runner, resume_request)
                turn = runner.resume(resume_request, decision, answer)
            else:
                turn = runner.run(scenario.tasks[0] + '\n\n' + WEB_REQUIREMENT)

            turn = _respond_to_waiting(runner, turn, persist)
            persist(turn)
            if turn.status == 'succeeded':
                try:
                    application = _export_application(
                        runner.events, turn.task_id, workspace_factory.session, output)
                except Exception as exc:
                    preserve_workspace = True
                    manifest['scenario_status'] = 'export_failed'
                    manifest['export_error'] = '%s: %s' % (type(exc).__name__, exc)
                    if workspace_factory.session is not None:
                        manifest['workspace_checkpoint'] = workspace_factory.session.checkpoint()
                    _write_json(manifest_path, manifest)
                    raise RuntimeError(
                        'Application export failed; the Docker workspace is preserved. '
                        'See manifest.json for the error and workspace checkpoint: %s' % exc) from exc
                results[0]['application'] = application
                manifest['application'] = application
                _write_json(results_path, results)
                print('Application exported to: ' + application['directory'], flush=True)
            manifest['scenario_status'] = turn.status
            if turn.status != 'waiting':
                manifest['completed_at'] = datetime.now(timezone.utc).isoformat()
            manifest['model_calls_total'] = client.requests
            manifest['request_metrics'] = client.request_metrics
            _write_json(manifest_path, manifest)
            print('Final-test task: %s (%s); requests=%s/%s' % (
                turn.status, turn.task_id, client.requests, model_call_limit),
                flush=True)
            return turn.status == 'succeeded'
        finally:
            if not preserve_workspace and not runner.store.pending():
                workspace_factory.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=DEFAULT_INPUT,
                        help='local task package directory (default: final_test)')
    parser.add_argument('--output', type=Path, required=True,
                        help='new evidence directory; required for a new run')
    parser.add_argument('--max-model-calls', type=int, default=400)
    parser.add_argument('--max-task-steps', type=int)
    parser.add_argument('--model-timeout', type=int, default=300)
    parser.add_argument('--human-timeout', type=int, default=3600)
    parser.add_argument('--resume', metavar='REQUEST_ID',
                        help='answer one saved human request without resetting the budget')
    parser.add_argument('--recover-export', action='store_true',
                        help='export a completed task from its preserved Docker workspace; no API call')
    parser.add_argument('--dry-run', action='store_true',
                        help='validate and display task metadata without loading credentials, API or Docker')
    args = parser.parse_args(argv)
    if not 1 <= args.max_model_calls <= 400:
        parser.error('--max-model-calls must be between 1 and 400')
    if args.max_task_steps is not None and not 1 <= args.max_task_steps <= 400:
        parser.error('--max-task-steps must be between 1 and 400')
    if not 1 <= args.model_timeout <= 300:
        parser.error('--model-timeout must be between 1 and 300')
    if not 1 <= args.human_timeout <= 86400:
        parser.error('--human-timeout must be between 1 and 86400')
    if args.recover_export and (args.resume or args.dry_run):
        parser.error('--recover-export cannot be combined with --resume or --dry-run')
    try:
        if args.recover_export:
            _validate_docker()
            recover_export(args.output)
            return 0
        scenario, package_info = load_task_package(args.input)
        if args.dry_run:
            print(json.dumps({
                'title': scenario.title,
                'roles': [{'id': role.id, 'name': role.name} for role in scenario.roles],
                'task_count': len(scenario.tasks),
                'task_input_mode': 'original_task_prompt_with_web_requirement',
                'additional_requirement': WEB_REQUIREMENT,
                'software_delivery': True,
                'web_tools_enabled': False,
                'sandbox_network_enabled': False,
                'task_package': package_info,
            }, ensure_ascii=False, indent=2))
            return 0
        if not args.resume and args.output.exists():
            parser.error('Output directory already exists; preserve evidence and choose a new directory')
        load_env()
        _validate_docker()
        print('DeepSeek experiment only; not course-model results.', flush=True)
        print('The local task explicitly requires an offline application; web tools are disabled '
              'and role sandboxes have no network.', flush=True)
        try:
            succeeded = run_experiment(
                scenario, package_info, args.output, args.model_timeout,
                args.max_model_calls, args.max_task_steps,
                args.human_timeout, args.resume)
        except EOFError:
            print('Paused for human input. The pending request, original budget and '
                  'workspaces are preserved; no response or approval was supplied.',
                  flush=True)
            return 2
        return 0 if succeeded else 1
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(2, 'error: %s\n' % exc)


if __name__ == '__main__':
    sys.exit(main())
