"""Test-only dependency injection; all commands execute the production CLI.

No course credentials, network, or production adapter is loaded. --docker only
changes the workspace implementation; model responses remain controlled.
"""
import argparse
from contextlib import ExitStack
from functools import partial
import json
import os
import re
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from multiagent import __main__ as cli
from scripts.verify_human import FixtureArtifact
from test_human import DurableExecution


class Client:
    def __init__(self, phase, directory):
        self.phase, self.directory = phase, directory
        self.index = 0

    def received_marker(self, context):
        deliveries = [h for h in context['history'] if 'delegated_task' in h]
        if len(deliveries) != 1:
            raise ValueError('Expected actual child delivery before proceeding')
        item = deliveries[0]
        if (item['sender'] != 'reviewer' or not item['delegated_task']
                or item['delegated_task'] == context['task_id'] or item['evidence'] != {}):
            raise ValueError('Wrong delivery sender/task/evidence')
        match = re.fullmatch(r'Marker (\w+) independently reviewed\.', item['text'])
        if match is None:
            raise ValueError('Missing child review content')
        return match[1]

    def complete(self, messages):
        with (self.directory / (self.phase + '-requests.jsonl')).open('a', encoding='utf-8') as out:
            out.write(json.dumps(messages, ensure_ascii=False) + '\n')
        if self.phase == 'chat':
            return 'Controlled reply to: ' + messages[-1]['content']
        context = json.loads(messages[1]['content'])
        if self.phase == 'answer':
            if context['human_answers'] != [{'question': 'Which label should the reviewed artifact use?', 'answer': 'demo'}]:
                raise ValueError('Missing restored human answer')
            action = dict(action='critical', operation='fixture_overwrite',
                          target='protected.txt', content='Reviewed marker: %s; label: %s' % (
                              self.received_marker(context), context['human_answers'][-1]['answer']))
        elif self.phase == 'finish':
            receipts = [item['critical_result'] for item in context['history'] if 'critical_result' in item]
            if len(receipts) != 1:
                raise ValueError('Expected exactly one real adapter receipt')
            action = dict(action='finish', text=receipts[0]['written'], evidence_ids=[])
        elif self.phase == 'start':
            actions = ([dict(lead='analyst', plan='Delegate independent review')] * 2
                       + [dict(lead='analyst', reason='Coordinate review')] * 2
                       + [dict(accept=True, reason='Inputs provided'),
                          dict(action='delegate', to='reviewer', goal='Review the original marker.'),
                          dict(accept=True, reason='Original shared input is available'),
                          dict(action='finish', text='Marker green independently reviewed.', evidence_ids=[]),
                          dict(action='clarify', question='Which label should the reviewed artifact use?')])
            action = actions[self.index]
            if self.index in (6, 7) and 'marker: green' not in context['shared_task_input']['text']:
                raise ValueError('Delegation lost original input')
            if self.index == 7:
                marker = re.search(r'marker: (\w+)', context['shared_task_input']['text'])[1]
                action['text'] = 'Marker %s independently reviewed.' % marker
            if self.index == 8:
                self.received_marker(context)
            self.index += 1
        else:
            raise ValueError('This command must not invoke a model')
        return json.dumps(action)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--phase', choices=['chat', 'start', 'answer', 'finish', 'none'], required=True)
    parser.add_argument('--docker', action='store_true')
    args, rest = parser.parse_known_args()
    if rest[:1] == ['--']:
        rest = rest[1:]
    directory = args.output.resolve()
    if not directory.is_dir():
        parser.error('The parent harness must create an isolated output directory')
    with (directory / 'processes.jsonl').open('a', encoding='utf-8') as out:
        out.write(json.dumps({'pid': os.getpid(), 'phase': args.phase,
                              'optimization': sys.flags.optimize, 'argv': sys.argv}) + '\n')
    client = Client(args.phase, directory)
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {'ARIN5202_RUN_DB': str(directory / 'runs.sqlite3')}))
        stack.enter_context(patch.object(cli, 'load_env', return_value=None))
        stack.enter_context(patch.object(cli, 'HKGAIClient', return_value=client))
        stack.enter_context(patch.object(cli, 'configured_adapters', return_value={
            'fixture_overwrite': FixtureArtifact(directory)}))
        if not args.docker:
            stack.enter_context(patch.object(cli, 'HumanOrchestrator',
                partial(cli.HumanOrchestrator, execution_factory=DurableExecution)))
        return cli.main(rest)


if __name__ == '__main__':
    raise SystemExit(main())
