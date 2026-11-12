"""Read-only checks of phase-three publication evidence and human source review."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from multiagent.evaluation import _read_json, _write_report
from multiagent.human import canonical, digest

REQUIRED_QUERY = 'Git version control'
REQUIRED_PAGE = 'https://git-scm.com/about'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return _read_json(path)


def save_json(path, value):
    _write_report(Path(path), value)


def content_hash(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def review_template(state, sources):
    return {
        'content_sha256': content_hash(state['payload']['action']['content']),
        'sources_digest': digest(sources),
        'reviewer': '',
        'all_claims_reviewed': False,
        'claims': [],
    }


def validate_review(state, sources, review):
    require(isinstance(review, dict), 'Source review must be a JSON object')
    require(isinstance(sources, list) and sources, 'Original fetched source snapshots are required')
    for page in sources:
        require(isinstance(page, dict)
                and isinstance(page.get('url'), str) and page['url'].strip()
                and isinstance(page.get('text'), str) and page['text'].strip(),
                'Invalid source snapshot: nonempty URL and source text are required')
    require(review.get('content_sha256') == content_hash(state['payload']['action']['content']),
            'Source review does not match the approved document')
    require(review.get('sources_digest') == digest(sources), 'Source snapshots changed since review')
    require(isinstance(review.get('reviewer'), str) and review['reviewer'].strip(),
            'An independent human reviewer must be identified')
    require(review.get('all_claims_reviewed') is True, 'Human review of all substantive claims is required')
    claims = review.get('claims')
    require(isinstance(claims, list) and claims, 'Source review must list the reviewed claims')
    for claim in claims:
        require(isinstance(claim, dict), 'Invalid reviewed claim')
        text, quote = claim.get('claim'), claim.get('source_quote')
        require(isinstance(text, str) and text.strip()
                and text in state['payload']['action']['content'], 'Reviewed claim is not in the document')
        require(claim.get('verdict') == 'supported', 'Unsupported or unverified claim blocks publication')
        pages = [page for page in sources if page['url'] == claim.get('source_url')]
        require(pages, 'Claim cites a source that was not fetched')
        require(claim['source_url'] in state['payload']['action']['content'],
                'Reviewed source URL is not cited in the document')
        require(isinstance(quote, str) and quote.strip()
                and any(' '.join(quote.split()) in ' '.join(page['text'].split()) for page in pages),
                'Claim quote is absent from the saved source text')
    # Quotation presence cannot establish entailment or completeness. Those are
    # explicitly attested by the independent human, not inferred by this code.


def read_ledger(output, state):
    db = (Path(output) / 'runs.sqlite3').resolve()
    require(db.is_file(), 'Original approval database is missing; authorization is unverified')
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute('SELECT * FROM human_requests WHERE request_id=?',
                                 (state['request'],)).fetchone()
    require(row is not None, 'Original approval request is missing')
    row = dict(row)
    require(row['root_id'] == state['root'] and row['kind'] == 'approve',
            'Approval request belongs to a different task or operation')
    require(canonical(json.loads(row['payload'])) == canonical(state['payload']),
            'Approval payload differs from the original ledger')
    binding = {key: row[key] for key in ('root_id', 'task_id', 'role', 'kind')}
    binding['payload'] = state['payload']
    require(digest(binding) == row['binding'], 'Approval binding is invalid')
    require(digest(json.loads(row['checkpoint'])) == row['checkpoint_digest'],
            'Approval checkpoint digest is invalid')
    return row


def validate_retrieval(events):
    searched = False
    for event in events:
        if event.get('kind') != 'tool' or event.get('status') != 'succeeded':
            continue
        if event.get('operation') == 'search' and event.get('path') == REQUIRED_QUERY:
            searched = True
        if searched and event.get('operation') == 'fetch' and event.get('path') == REQUIRED_PAGE:
            return
    raise ValueError('Required successful search must precede the specified fetch: '
                     + REQUIRED_QUERY + ' -> ' + REQUIRED_PAGE)


def validate_sources(row, sources):
    checkpoint = json.loads(row['checkpoint'])
    require(checkpoint['root_id'] == row['root_id'], 'Approval checkpoint belongs to a different root')
    fetched = [json.loads(event['stdout']) for event in checkpoint['events']
               if event['kind'] == 'tool' and event['status'] == 'succeeded'
               and event['operation'] == 'fetch']
    require(digest(fetched) == digest(sources), 'Saved sources differ from the original approval checkpoint')
    validate_retrieval(checkpoint['events'])


def validate_receipt(state, receipt):
    action, prepared = state['payload']['action'], state['payload']['prepared']
    require(action['operation'] == 'github_push', 'Expected a GitHub publication approval')
    expected = {
        'repository': state['repository'], 'branch': state['branch'],
        'path': action['target'], 'content_sha256': content_hash(action['content']),
    }
    require(prepared['content'] == action['content'], 'Prepared document differs from approval')
    require(prepared['expected_old_commit'] == state['before'], 'Approved remote precondition changed')
    if state['before'] is not None:
        require(prepared['parent_commit'] == state['before'],
                'Approved parent differs from the old branch head')
    for key, value in expected.items():
        require(prepared[key] == value and receipt[key] == value, 'Receipt/approval mismatch: ' + key)
    require(receipt['parent'] == prepared['parent_commit'], 'Receipt parent differs from approval')
    require(re.fullmatch(r'[0-9a-f]{40}', receipt['commit']) is not None, 'Invalid receipt commit')
    require(receipt['url'] == 'https://github.com/' + state['repository'] + '/commit/' + receipt['commit'],
            'Receipt commit URL does not match the actual repository and commit')


def verify_remote(adapter, state, receipt):
    validate_receipt(state, receipt)
    require(adapter.repository == state['repository'] and adapter.branch == state['branch'],
            'Audit adapter does not match the approved target')
    ref = 'refs/heads/' + state['branch']
    require(adapter.refs().get(ref) == receipt['commit'], 'Remote head differs from the execution receipt')
    with TemporaryDirectory(prefix='arin-audit-') as directory:
        adapter._git('init', '--bare', directory)
        adapter._git('fetch', '--no-tags', '--depth=1', adapter.remote, receipt['commit'], cwd=directory)
        header = adapter._git('cat-file', '-p', receipt['commit'], cwd=directory).split('\n\n', 1)[0]
        parents = [line[7:] for line in header.splitlines() if line.startswith('parent ')]
        require(parents == [receipt['parent']], 'Actual commit parent differs from the receipt')
        actual = adapter._git('show', receipt['commit'] + ':' + receipt['path'],
                              cwd=directory, preserve_output=True)
    require(actual == state['payload']['action']['content'], 'Remote document differs from approval')
    require(content_hash(actual) == receipt['content_sha256'], 'Remote document hash differs from receipt')
    return {'commit': receipt['commit'], 'parent': parents[0], 'path': receipt['path'],
            'content_sha256': content_hash(actual)}


def validate_final_delivery(events, receipt):
    final = [event for event in events
             if event.get('kind') == 'finished' and event.get('recipient') == 'human']
    require(final and isinstance(final[-1].get('text'), str)
            and receipt['url'] in final[-1]['text'],
            'Final human delivery must include the actual execution receipt commit URL')


def audit_publication(output, adapter):
    output = Path(output)
    state = read_json(output / 'acceptance.json')
    receipt = read_json(output / 'receipt.json')
    sources = read_json(output / 'sources.json')
    review = read_json(output / 'source-review.json')
    validate_review(state, sources, review)
    row = read_ledger(output, state)
    require(row['status'] == 'completed' and json.loads(row['response'])['decision'] == 'approve',
            'The original request was not completed with an explicit approval')
    validate_sources(row, sources)
    events = read_json(output / 'execution-events.json')
    writes = [event for event in events if event['kind'] == 'critical_executed']
    require(len(writes) == 1, 'Expected exactly one execution receipt in original events')
    event = writes[0]
    require(event['request_id'] == state['request'] and event['task_id'] == row['task_id']
            and event['role'] == row['role'], 'Execution event does not match the approval request')
    require(canonical(event['payload']) == canonical(state['payload'])
            and canonical(event['result']) == canonical(receipt), 'Execution receipt/event binding mismatch')
    db = (output / 'runs.sqlite3').resolve()
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as connection:
        tool = connection.execute(
            'SELECT parent_task_id,owner,status,kind FROM task_runs WHERE task_id=?',
            (event['result_id'],)).fetchone()
    require(tool == (row['task_id'], row['role'], 'succeeded', 'tool'),
            'Execution event lacks a matching successful tool record')
    actual = verify_remote(adapter, state, receipt)
    return {'status': 'passed', 'scope': 'publication_and_source_review_only',
            'request_id': state['request'], 'remote': actual,
            'source_support': 'independent_human_review_with_saved_quotes',
            'limitations': ['Local records are not cryptographically signed proof of human identity.',
                            'Quote matching does not automatically prove semantic entailment.',
                            'Saved source text is not the original HTTP response bytes.']}
