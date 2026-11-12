"""Phase-three B real network/Git acceptance. Explicit decisions only.

start performs no remote writes. approve performs the previewed remote write.
Use distinct output directories for the rejected and approved runs.
"""
import argparse
import json
import sqlite3
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.github_tools import GitPushAdapter
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.human import HumanStateError
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.webtools import WebTools
from multiagent.runtime import configure_utf8_stdio
from scripts.phase3_audit import (REQUIRED_PAGE, REQUIRED_QUERY, audit_publication, read_json, read_ledger,
                                 review_template, save_json, validate_final_delivery,
                                 validate_review, validate_sources, verify_remote)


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
        receipts = [item['critical_result'] for item in history if 'critical_result' in item]
        if receipts:
            return json.dumps({'action': 'finish', 'text': 'Published approved summary: ' + receipts[-1]['url'],
                               'evidence_ids': context['available_evidence_ids']})
        calls = [item['action'] for item in history if 'action' in item]
        if not calls:
            return json.dumps({'action': 'tool', 'operation': 'search', 'path': REQUIRED_QUERY, 'content': None})
        if len(calls) == 1:
            return json.dumps({'action': 'tool', 'operation': 'fetch', 'path': REQUIRED_PAGE, 'content': None})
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('decision', choices=['start', 'reject', 'approve', 'repeat', 'audit'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repository', default='lsh0314/ARIN5202-project')
    parser.add_argument('--branch', default='mybranch/phase3-b-acceptance')
    parser.add_argument('--live', action='store_true', help='Use actual HKGAI decisions (uses course quota)')
    args = parser.parse_args(argv)
    configure_utf8_stdio()
    state_file = args.output / 'acceptance.json'
    if args.decision == 'audit':
        try:
            state = read_json(state_file)
            adapter = GitPushAdapter(state['repository'], state['branch'])
            result = audit_publication(args.output, adapter)
        except (ValueError, RuntimeError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
            if args.output.is_dir():
                save_json(args.output / 'audit.json',
                          {'status': 'failed', 'error': '%s: %s' % (type(exc).__name__, exc)})
            raise
        save_json(args.output / 'audit.json', result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    load_env()
    if args.decision == 'start':
        require(not args.output.exists(), 'Choose a new output directory to preserve all evidence')
        args.output.mkdir(parents=True)
        state = {'repository': args.repository, 'branch': args.branch, 'live': args.live}
        save_json(state_file, state)
    else:
        state = read_json(state_file)
    if args.decision == 'approve':
        validate_review(state, read_json(args.output / 'sources.json'),
                        read_json(args.output / 'source-review.json'))
        row = read_ledger(args.output, state)
        require(row['status'] == 'waiting', 'Approval is no longer waiting; do not retry writes')
        validate_sources(row, read_json(args.output / 'sources.json'))
    if args.decision == 'repeat':
        row = read_ledger(args.output, state)
        require(row['status'] == 'completed' and row['response'] is not None
                and json.loads(row['response'])['decision'] == 'approve',
                'repeat requires a completed approval; it cannot provide the first approval')
    adapter = GitPushAdapter(state['repository'], state['branch'])
    log = SQLiteRunLog(args.output / 'runs.sqlite3')
    client = HKGAIClient() if state['live'] and args.decision in ('start', 'approve') else ControlledClient()
    runner = HumanOrchestrator(client, log, human_timeout=3600, adapters={'github_push': adapter},
        web_tools=WebTools(), on_event=lambda event: print(event['kind'], event['role'], flush=True))
    ref = 'refs/heads/' + state['branch']
    if args.decision == 'start':
        state['before'] = adapter.refs().get(ref)
        save_json(state_file, state)
        goal = ('Acceptance requires a successful tool operation search with query Git version control, '
                'followed by a successful tool operation fetch for https://git-scm.com/about. '
                'Directly fetching a known URL does not satisfy the search requirement. Write a concise '
                'Markdown summary of its origin and license, based ONLY on the actual retrieved page. '
                'Do not add creator names, dates or other outside knowledge even when labeled inference. '
                'Omit irrelevant page navigation/footer facts. If the page does not identify a creator, say unknown. '
                'Cite actual fetched '
                'source URLs. Prepare github_push of the full summary to phase3-summary.md in the configured '
                'test branch. Request approval. After a successful push report the actual commit URL and finish. '
                'Do not execute another push. If delegating review, include the full draft and source text '
                'in the delegated goal; never replace required inputs with ellipses or placeholders.')
        try:
            turn = runner.run(goal)
        finally:
            save_json(args.output / 'start-events.json', runner.events)
            fetched = [json.loads(event['stdout']) for event in runner.events
                       if event['kind'] == 'tool' and event['status'] == 'succeeded'
                       and event['operation'] == 'fetch']
            save_json(args.output / 'sources.json', fetched)
            if runner.events:
                runner.save_trace(args.output / 'start.md')
        require(turn.status == 'waiting', 'Expected approval wait: ' + str(turn))
        pending = runner.store.pending()
        if len(pending) != 1 or pending[0]['kind'] != 'approve':
            save_json(args.output / 'unexpected_pending.json', pending)
            raise RuntimeError('Not a push approval: see unexpected_pending.json and start.md. '
                               'Acceptance has NOT passed; do not run approve for this directory.')
        payload = json.loads(pending[0]['payload'])
        require(payload['action']['operation'] == 'github_push', 'Unexpected critical operation')
        state.update(request=pending[0]['request_id'], root=turn.task_id, payload=payload)
        save_json(state_file, state)
        require(adapter.refs().get(ref) == state['before'], 'Remote changed before approval')
        validate_sources(read_ledger(args.output, state), fetched)
        require(fetched, 'No retrieved source evidence')
        save_json(args.output / 'source-review.json', review_template(state, fetched))
        require(any(page['url'] in payload['action']['content'] for page in fetched),
                'Summary must cite an actually retrieved URL')
        print(json.dumps(payload['prepared'], ensure_ascii=False, indent=2))
        print('PASS: searched, retrieved, previewed and waiting; remote unchanged. '
              'Publication is NOT yet accepted. Independently review every substantive claim in '
              'source-review.json against sources.json before approve; unsupported claims must be rejected.')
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
    try:
        turn = runner.resume(state['request'], args.decision)
    finally:
        if runner.events:
            save_json(args.output / 'execution-events.json', runner.events)
        writes = [event for event in runner.events if event['kind'] == 'critical_executed']
        if len(writes) == 1:
            save_json(args.output / 'receipt.json', writes[0]['result'])
    runner.save_trace(args.output / (args.decision + '.md'))
    if args.decision == 'reject':
        require(turn.status == 'rejected', str(turn))
        require(adapter.refs().get(ref) == state['before'], 'Remote changed after rejection')
        print('PASS: rejection leaves remote branch unchanged')
        return
    require(turn.status == 'succeeded', 'Approval flow did not complete: ' + str(turn))
    require(len(writes) == 1, 'Expected one actual push')
    receipt = writes[0]['result']
    verify_remote(adapter, state, receipt)
    validate_final_delivery(runner.events, receipt)
    save_json(args.output / 'audit.json', audit_publication(args.output, adapter))
    print('PASS: approved once; remote commit contains approved document')
    print(receipt['url'])


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        print('Acceptance failed: %s: %s. No automatic retry or approval; inspect retained evidence.'
              % (type(exc).__name__, exc), file=sys.stderr)
        raise SystemExit(1)
