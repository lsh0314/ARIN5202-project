"""Compare native and losslessly compressed checkpoints; no model API or Docker."""
import argparse
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from multiagent.chat import ROLES, TaskResult, Turn
from multiagent.evaluation import _write_report
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from scripts.verify_mid_test_controlled import ScriptedClient, _negotiation


class FixtureExecution:
    """Only records trusted fixture results; never executes generated source."""
    def __init__(self, run_log, root_task_id):
        self.log, self.root_task_id = run_log, root_task_id

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def call_tool(self, role, operation, path, content):
        task = str(uuid4())
        self.log.start(task, self.root_task_id, role, kind='tool')
        self.log.finish(task, 'succeeded')
        stdout = 'fixture=1\n' if operation == 'run' else ''
        result = TaskResult(task, self.root_task_id, role, (role,), 'task', 'succeeded',
                            'exit_code=0\nstdout:\n' + stdout, stdout=stdout)
        return Turn(self.root_task_id, (role,), 'task', 'succeeded', (result,))


def _uncompressed_saver(connection, **_kwargs):
    return SqliteSaver(connection, serde=JsonPlusSerializer())


def _sample(directory):
    source = 'bounded fixture text\n' * 600
    actions = _negotiation(ROLES, 'analyst') + [
        {'accept': True, 'reason': 'Ready.'}]
    actions += [{'action': 'tool', 'operation': 'create', 'path': 'file_%s.txt' % index,
                 'content': source} for index in range(8)]
    actions += [
        {'action': 'tool', 'operation': 'run', 'path': 'check.py', 'content': None},
        lambda context: {
            'action': 'finish', 'text': 'Fixture completed.',
            'evidence_ids': [context['history'][-1]['result_id']]}]
    log = SQLiteRunLog(directory / 'runs.sqlite3')
    runner = Orchestrator(ScriptedClient(actions), log, FixtureExecution, max_steps=32)
    started = time.perf_counter()
    turn = runner.run('Create bounded fixture files and report the real fixture run.')
    elapsed = time.perf_counter() - started
    if turn.status != 'succeeded':
        raise RuntimeError('Benchmark fixture failed: ' + turn.results[0].content)
    with runner._graph() as graph:
        state = graph.get_state(runner._config(turn.task_id)).values['snapshot']
    creates = [event for event in state['events']
               if event['kind'] == 'model' and event['response'].get('operation') == 'create']
    if (runner.steps != 16 or len(creates) != 8
            or any(event['response']['content'] != source for event in creates)
            or state['result']['status'] != 'succeeded'):
        raise RuntimeError('Benchmark checkpoint lost source, state or expected steps: '
                           'steps=%s, creates=%s, status=%s' %
                           (runner.steps, len(creates), state['result']['status']))
    return {'seconds': elapsed, 'database_bytes': log.path.stat().st_size,
            'model_steps': runner.steps}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True,
                        help='new local evidence directory')
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args(argv)
    if not 3 <= args.repeats <= 20:
        parser.error('--repeats must be between 3 and 20')
    output = args.output.resolve()
    if output.exists():
        parser.error('Evidence output already exists: ' + str(output))
    output.mkdir(parents=True)
    results = {'uncompressed': [], 'compressed': []}
    with tempfile.TemporaryDirectory(prefix='arin-checkpoint-benchmark-') as temp:
        for index in range(args.repeats + 1):
            modes = tuple(results) if index % 2 == 0 else tuple(reversed(results))
            for mode in modes:
                directory = Path(temp) / ('%s-%s' % (mode, index))
                if mode == 'uncompressed':
                    with patch('multiagent.graph_runtime.SqliteSaver',
                               side_effect=_uncompressed_saver):
                        sample = _sample(directory)
                else:
                    sample = _sample(directory)
                if index:
                    results[mode].append(sample)
    report = {
        'mode': 'controlled_checkpoint_benchmark', 'live_model_test': False,
        'docker_test': False, 'python_version': platform.python_version(),
        'platform': platform.system(), 'warmup_pairs': 1, 'repeats': args.repeats,
        'workload': ('Two roles, eight 12600-character creates, one fixture run, '
                     '16 model steps including requirement extraction.'),
        'results': {
            mode: {'samples': samples,
                   'median_seconds': statistics.median(item['seconds'] for item in samples),
                   'median_database_bytes': statistics.median(
                       item['database_bytes'] for item in samples)}
            for mode, samples in results.items()},
    }
    _write_report(output / 'report.json', report)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
