"""Build the reviewed, shareable Mid_Test snapshot; never export databases or credentials."""
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'Mid_Test_results/_archive'
OUT = ARCHIVE / 'midtest_shared'
BASE = ARCHIVE / 'protocol_repair_20261115_01'


def main():
    OUT.mkdir(exist_ok=False)
    secrets = []
    for env in ROOT.glob('.env*'):
        if env.name == '.env.example' or not env.is_file():
            continue
        for line in env.read_text().splitlines():
            if '=' not in line or line.lstrip().startswith('#'):
                continue
            key, value = line.split('=', 1)
            value = value.strip().strip('\"\'')
            if re.search(r'KEY|TOKEN|SECRET|PASSWORD', key, re.I) and len(value) >= 8:
                secrets.append(value)
    entries = []

    def clean(s):
        s = s.replace(str(ROOT), '<REPO>').replace(str(Path.home()), '<HOME>')
        for secret in secrets:
            s = s.replace(secret, '[REDACTED_SECRET]')
        s = re.sub(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/-]{16,}', r'\1[REDACTED_SECRET]', s)
        return s

    def write(source, dest, text=None):
        data = source.read_bytes()
        target = OUT / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix in ('.jpg', '.png') and text is None:
            target.write_bytes(data)
        else:
            target.write_text(clean(text if text is not None else data.decode()), encoding='utf-8')
        entries.append(dict(source=str(source.relative_to(ROOT)), destination=dest,
                            source_sha256=hashlib.sha256(data).hexdigest(),
                            shared_sha256=hashlib.sha256(target.read_bytes()).hexdigest()))

    def events(source, dest):
        if source.suffix == '.json':
            values = json.loads(source.read_text())
        else:
            raw = source.read_text()
            values = [json.loads(x) for x in re.findall(r'^```json\n(.*?)\n```$', raw, re.M | re.S)]
            expected = re.search(r'trace-events: (\d+)', raw)
            assert expected and len(values) == int(expected[1]), source
        compact = []
        for event in values:
            e = dict(event)
            # Completed deliveries repeat entire evidence bodies already present in tool events.
            if isinstance(e.get('evidence'), dict):
                e['evidence_ids'] = list(e.pop('evidence'))
            if e.get('kind') == 'tool' and 'output' in e:
                e.pop('stdout', None)  # output includes stdout and stderr verbatim
            compact.append(json.dumps(e, ensure_ascii=False, separators=(',', ':')))
        write(source, dest, '\n'.join(compact) + '\n')

    for name in ['REPORT.md', 'summary.json', 'original_failure_audit.json',
                 'original_failed_rows_preserved.json', 'investment_preserved.json',
                 'offline_finish_final.log', 'retry_finish_final.log', 'finish_optimized.log']:
        write(BASE / name, 'repair/' + name)
    for name in ['docker_finish', 'legacy_docker_final']:
        write(BASE / name / 'report.json', 'repair/' + name + '/report.json')
    for name in ['software_task1', 'software_task2', 'software_task2_answer', 'software_task2_retry', 'news_task2']:
        p = BASE / name
        for filename in ['report.json', 'result.json', 'browser_check.json', 'quality_check.json',
                         'live_reconnect_check.json', 'delegated_answer_authority.json',
                         'dashboard_verified.jpg', 'browser_verified.jpg']:
            if (p / filename).is_file():
                write(p / filename, name + '/' + filename)
        events(p / 'events.json', name + '/events.jsonl')
        if (p / 'export').exists():
            for f in (p / 'export').iterdir():
                if f.is_file():
                    write(f, name + '/export/' + f.name)
        index = []
        for f in sorted((p / 'requests').glob('*.json')):
            d = json.loads(f.read_text())
            index.append(dict(id=f.stem, **{k:d[k] for k in
                ['started_at', 'duration_seconds', 'model', 'error'] if k in d},
                original_sha256=hashlib.sha256(f.read_bytes()).hexdigest()))
        write(p / 'manifest.json', name + '/request_index.json', json.dumps(index, ensure_ascii=False, indent=2))

    traces = [
        ('software_original_failure', 'scenario1', '7b6c917d-46a8-41fe-ad9b-665b246afa00'),
        ('news_original_failure', 'scenario2', '7192f273-6e9e-4952-bbf0-016253536acf'),
        ('news_task1', 'scenario2', 'e19550c3-4cb2-480c-b018-4e4a2c517bd3')]
    for name, scenario, rid in traces:
        p = ARCHIVE / 'mid_test_first_20261115' / scenario
        events(p / 'team/traces' / (rid + '.md'), name + '/events.jsonl')
        write(p / 'report.json', name + '/report.json')
        if name == 'news_task1':
            for f in (p / 'export_task1').iterdir():
                if f.is_file():
                    write(f, name + '/export/' + f.name)
    investment = ARCHIVE / 'mid_investment_retry_20261115_01/scenario3/team'
    for name, rid in [('investment_task1', '6281cc68-3bea-45c2-9822-bb3334cf1bb0'),
                      ('investment_task2_connection_failure', '733f490e-351f-442b-a602-cb305cc24ec4')]:
        events(investment / 'traces' / (rid + '.md'), name + '/events.jsonl')
    p = ARCHIVE / 'mid_investment_task2_reconnect_20261115_01'
    events(p / 'events.json', 'investment_task2/events.jsonl')
    for filename in ['REPORT.md', 'report.json', 'result.json']:
        write(p / filename, 'investment_task2/' + filename)
    for f in (p / 'export').iterdir():
        if f.is_file():
            write(f, 'investment_task2/export/' + f.name)
    (OUT / 'manifest.json').write_text(json.dumps(entries, ensure_ascii=False, indent=2))
    for f in OUT.rglob('*'):
        if f.is_file():
            assert f.suffix not in ('.db', '.sqlite3', '.key', '.pem', '.tar', '.zip')
            data = f.read_bytes()
            assert not any(s.encode() in data for s in secrets), f
    print('Shared files:', len(entries), 'bytes:', sum(f.stat().st_size for f in OUT.rglob('*') if f.is_file()))


if __name__ == '__main__':
    main()
