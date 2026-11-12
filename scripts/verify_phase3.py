"""Phase-three B real network/Git acceptance. Explicit decisions only.

start performs no remote writes. approve performs the previewed remote write.
Use distinct output directories for the rejected and approved runs.
"""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.github_tools import GitPushAdapter
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.human import HumanStateError
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.webtools import WebTools
from multiagent.runtime import configure_utf8_stdio


class ControlledClient:
    """Deterministic orchestration, but real search, fetch, Docker and Git."""
    def complete(self, messages):
        context = json.loads(messages[1]['content'])
        if 'history' not in context:
            if 'proposals' not in context:
                return json.dumps({'lead': 'analyst', 'plan': 'Retrieve and publish a sourced summary'})
            return json.dumps({'lead': 'analyst', 'reason': 'Research role'})
        if 'available_evidence_ids' not in context:
            return json.dumps({'accept': True, 'reason': 'Tools and target are provided'})
        history = context['history']
        if any('critical_result' in item for item in history):
            return json.dumps({'action': 'finish', 'text': 'Published approved summary.',
                               'evidence_ids': context['available_evidence_ids']})
        calls = [item['action'] for item in history if 'action' in item]
        if not calls:
            return json.dumps({'action': 'tool', 'operation': 'search', 'path': 'Git version control', 'content': None})
        if len(calls) == 1:
            return json.dumps({'action': 'tool', 'operation': 'fetch', 'path': 'https://git-scm.com/about', 'content': None})
        body = json.loads(history[-1]['output'])
        content = ('# Git research acceptance\n\n'
                   'Git was created to support Linux kernel development, with speed as a design goal. '
                   'The official overview identifies Git as free software under GPLv2.\n\n'
                   'Source: ' + body['url'] + '\n\n'
                   'Retrieved: ' + body['retrieved_at'] + '\n'
                   'Source SHA-256: ' + body['sha256'] + '\n')
        return json.dumps({'action': 'critical', 'operation': 'github_push',
                           'target': 'phase3-summary.md', 'content': content})


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('decision', choices=['start', 'reject', 'approve', 'repeat'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repository', default='lsh0314/ARIN5202-project')
    parser.add_argument('--branch', default='mybranch/phase3-b-acceptance')
    parser.add_argument('--live', action='store_true', help='Use actual HKGAI decisions (uses course quota)')
    args = parser.parse_args()
    configure_utf8_stdio()
    load_env()
    state_file = args.output / 'acceptance.json'
    if args.decision == 'start':
        require(not args.output.exists(), 'Choose a new output directory to preserve all evidence')
        args.output.mkdir(parents=True)
        state = {'repository': args.repository, 'branch': args.branch, 'live': args.live}
        state_file.write_text(json.dumps(state, indent=2), encoding='utf-8')
    else:
        state = json.loads(state_file.read_text(encoding='utf-8'))
    adapter = GitPushAdapter(state['repository'], state['branch'])
    log = SQLiteRunLog(args.output / 'runs.sqlite3')
    client = HKGAIClient() if state['live'] and args.decision in ('start', 'approve') else ControlledClient()
    runner = HumanOrchestrator(client, log, human_timeout=3600, adapters={'github_push': adapter},
        web_tools=WebTools(), on_event=lambda event: print(event['kind'], event['role'], flush=True))
    ref = 'refs/heads/' + state['branch']
    if args.decision == 'start':
        state['before'] = adapter.refs().get(ref)
        goal = ('Acceptance requires a successful tool operation search with query Git version control, '
                'followed by a successful tool operation fetch for https://git-scm.com/about. '
                'Directly fetching a known URL does not satisfy the search requirement. Write a concise '
                'Markdown summary of its origin and license, based on the actual retrieved page. Cite actual fetched '
                'source URLs. Prepare github_push of the full summary to phase3-summary.md in the configured '
                'test branch. Request approval. After a successful push report the actual commit URL and finish. '
                'Do not execute another push. If delegating review, include the full draft and source text '
                'in the delegated goal; never replace required inputs with ellipses or placeholders.')
        turn = runner.run(goal)
        runner.save_trace(args.output / 'start.md')
        require(turn.status == 'waiting', 'Expected approval wait: ' + str(turn))
        pending = runner.store.pending()
        if len(pending) != 1 or pending[0]['kind'] != 'approve':
            (args.output / 'unexpected_pending.json').write_text(
                json.dumps(pending, ensure_ascii=False, indent=2), encoding='utf-8')
            raise RuntimeError('Not a push approval: see unexpected_pending.json and start.md. '
                               'Acceptance has NOT passed; do not run approve for this directory.')
        payload = json.loads(pending[0]['payload'])
        require(payload['action']['operation'] == 'github_push', 'Unexpected critical operation')
        state.update(request=pending[0]['request_id'], root=turn.task_id, payload=payload)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        require(adapter.refs().get(ref) == state['before'], 'Remote changed before approval')
        tools = [event for event in runner.events if event['kind'] == 'tool' and event['status'] == 'succeeded']
        require(any(event['operation'] == 'search' for event in tools), 'No real search evidence')
        fetched = [json.loads(event['stdout']) for event in tools if event['operation'] == 'fetch']
        require(fetched, 'No retrieved source evidence')
        require(any(page['url'] in payload['action']['content'] for page in fetched),
                'Summary must cite an actually retrieved URL')
        print(json.dumps(payload['prepared'], ensure_ascii=False, indent=2))
        print('PASS: searched, retrieved, previewed and waiting; remote unchanged')
        return
    if args.decision == 'repeat':
        before = adapter.refs().get(ref)
        try:
            runner.resume(state['request'], 'approve')
        except HumanStateError:
            require(adapter.refs().get(ref) == before, 'Remote changed on repeated approval')
            print('PASS: repeated approval refused; remote unchanged')
            return
        raise RuntimeError('Repeated approval was not refused')
    turn = runner.resume(state['request'], args.decision)
    runner.save_trace(args.output / (args.decision + '.md'))
    if args.decision == 'reject':
        require(turn.status == 'rejected', str(turn))
        require(adapter.refs().get(ref) == state['before'], 'Remote changed after rejection')
        print('PASS: rejection leaves remote branch unchanged')
        return
    require(turn.status == 'succeeded', 'Approval flow did not complete: ' + str(turn))
    writes = [event for event in runner.events if event['kind'] == 'critical_executed']
    require(len(writes) == 1, 'Expected one actual push')
    receipt = writes[0]['result']
    require(adapter.refs().get(ref) == receipt['commit'], 'Remote head does not match actual push receipt')
    with TemporaryDirectory(prefix='arin-verify-') as directory:
        adapter._git('init', '--bare', directory)
        adapter._git('fetch', '--depth=1', adapter.remote, receipt['commit'], cwd=directory)
        actual = adapter._git('show', receipt['commit'] + ':' + receipt['path'], cwd=directory, preserve_output=True)
        require(actual == state['payload']['action']['content'], 'Remote document differs from approval')
    (args.output / 'receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print('PASS: approved once; remote commit contains approved document')
    print(receipt['url'])


if __name__ == '__main__':
    main()
