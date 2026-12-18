"""Phase 2 A live HKGAI + Docker acceptance; no fixed plan or tool sequence."""
import argparse
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.results import validate_report, render_report


DATA_GOAL = '核对以下数据并写一段摘要：三个班报名人数分别是12、18、15人，有人声称合计48人。请核对合计与平均人数，指出声称是否正确，并给出摘要。'
TEXT_GOAL = '比较两段文字的观点并给出综合评价。文字A：大学应鼓励使用生成式AI辅助作业，以提高资料整理效率，让学生有更多时间思考。文字B：大学应限制生成式AI在作业中的使用，以保护独立思考能力并保证评价真实。指出共同关切、主要分歧及可兼容的条件。'


def require(condition, message):
    if not condition:
        raise AssertionError(message)


# Output requirements contain no expected answer; the oracle remains evaluator-only.
NUMERIC_CONTRACT = {'version': 'numeric-v1', 'metrics': {'total': '人', 'average': '人'},
                    'comparisons': ['total'], 'require_delegated_run': True}


def numeric_verification_policy(values=(12, 18, 15), require_test=False):
    # Trusted evaluator configuration, never authored by a candidate/model.
    policy = {'rules': [dict(id='checked_total', kind='numeric_equals', field='total',
                           expected=sum(values), owner='delegated'),
                      dict(id='checked_average', kind='numeric_equals', field='average',
                           expected=sum(values)/len(values), owner='delegated')]}
    if require_test:
        policy['rules'].append(dict(id='calculation_test', kind='tool_evidence', operation='test',
                                    owner='delegated', same_task_as='run'))
    return policy


def check_numeric_delivery(final, values=(12, 18, 15), claimed=48, goal=DATA_GOAL):
    result = validate_report(final['report'], final['evidence'], list(final['evidence']), goal,
                             NUMERIC_CONTRACT, final.get('role'))
    require(result['values'] == {'total': sum(values), 'average': sum(values) / len(values)},
            'Numeric delivery disagrees with independent fixture calculation')
    require(result['comparisons'][0]['claimed'] == claimed, 'Wrong original claim')
    require(final['text'] == render_report(result), 'Rendered summary was changed or contains extra claims')
    return result


def check_fixture_numbers(text, source):
    """Conservative recognizer for this Chinese fixture, not a general grader.

    Recognize explicit labelled totals/averages, including arithmetic ending in
    an equals sign and answer. Unrecognized wording requires human review.
    A quoted claim is not treated as the author's computed total.
    """
    normalized = text.replace('**', '').replace('`', '').replace('＝', '=').replace('：', ':')
    labels = {
        'total': (r'(?:正确)?(?:合计(?:人数)?|总人数|总数|总计|total|sum\(\))', 45),
        'average': (r'(?:平均(?:每班)?(?:人数|数|值)?|average|avg)', 15),
    }
    for label, (pattern, expected) in labels.items():
        values = []
        for clause in re.split(r'[，。；\n]', normalized):
            for match in re.finditer(r'(?<![A-Za-z0-9_])' + pattern + r'\s*(?:应为|应是|为|是|=|:)?\s*'
                                    r'([0-9]+(?:\.[0-9]+)?(?:\s*[+*/÷×=−-]\s*[0-9]+(?:\.[0-9]+)?)*)',
                                    clause, re.I):
                if (re.search(r'声称|宣称|原称', clause[:match.start()]) or
                        re.match(r'\s*人?[”"’\']?(?:的)?(?:说法|声称)', clause[match.end():])):
                    continue
                expression = match.group(1)
                if re.search(r'[+*/÷×−-]', expression) and '=' not in expression:
                    raise AssertionError(source + ': calculation has no explicit result; human review required')
                values.append(float(re.findall(r'[0-9]+(?:\.[0-9]+)?', expression)[-1]))
        if not values or any(value != expected for value in values):
            raise AssertionError('%s: expected explicit %s=%s without contradictory values; human review required' %
                                 (source, label, expected))


def check_fixture_summary(text):
    check_fixture_numbers(text, 'Summary')
    # Full-clause allowlist: never jump over unknown words to find "错误".
    # Negation, modality, metalinguistic claims and any other unsupported wording
    # require review, even when another clause contains a supported judgement.
    normalized = re.sub(r'\s+', '', text.replace('**', '').replace('`', ''))
    subject = (r'(?:(?:有人|原)?(?:声称|宣称)(?:的)?[“"‘\']?(?:合计(?:为)?)?48人?[”"’\']?(?:的说法)?'
               r'|[“"‘\']?合计48人?[”"’\']?(?:的?说法|的声称))')
    # Join only an immediately adjacent, complete verdict within one sentence.
    # A separate sentence, hedged verdict or unrecognized tail requires review.
    clauses = []
    for sentence in re.split(r'[。；;！？!?\n]', normalized):
        parts = re.split(r'[，,]', sentence)
        for i, part in enumerate(parts):
            if re.fullmatch(subject, part) and i + 1 < len(parts):
                following = parts[i + 1]
                if '48' in following and re.search(r'声称|宣称|说法', following):
                    continue  # Existing explicit subject/verdict, checked below.
                tail = parts[i + 1:]
                if (len(tail) not in (1, 2) or
                        re.fullmatch(r'不正确|错误|不成立|不属实', tail[0]) is None or
                        (len(tail) == 2 and re.fullmatch(
                            r'(?:相差|多算了?|高估了?|比实际多|较实际多)3人', tail[1]) is None)):
                    raise AssertionError('Summary: ambiguous separated verdict; human review required')
                merged = part + tail[0] + ('（' + tail[1] + '）' if len(tail) == 2 else '')
                parts = parts[:i] + [merged]
                break
        clauses.extend(parts)
    claims = [clause for clause in clauses
              if '48' in clause and re.search(r'声称|宣称|说法', clause)]
    direct = r'(?:(?:因此|所以|故|据此|由此可知)[：:]?|结论[：:])?' + subject + r'(?:是|为|均)?(?:不正确|错误|不成立|不属实)' + r'(?:（(?:相差|多算了?|高估了?|比实际多|较实际多)3人）|\((?:相差|多算了?|高估了?|比实际多|较实际多)3人\))?'
    # An exact report of the supplied premise is not itself a verdict. Still
    # require a direct rejection, and reject every other unsupported claim.
    premise = r'有人(?:声称|宣称)[“\"‘\']?(?:合计(?:为)?)?48人?[”\"’\']?'
    if (not any(re.fullmatch(direct, clause) for clause in claims) or
            any(re.fullmatch(direct, clause) is None and re.fullmatch(premise, clause) is None
                for clause in claims)):
        raise AssertionError('Summary: must explicitly reject the claim of 48; human review required')


def validate(data, text, require_structured=False):
    for events in (data, text):
        require(not any(e['kind'] == 'failed' for e in events), 'Task failed')
        proposals = [e for e in events if e['kind'] == 'model' and 'plan' in e['response']]
        require({e['role'] for e in proposals} == {'analyst', 'reviewer'}, 'Missing role proposals')
        require(any(e['kind'] == 'accepted' for e in events), 'Missing acceptance')
        require(any(e['kind'] == 'finished' and e['recipient'] == 'human' for e in events),
                'Missing final delivery')
    accepted = [e for e in data if e['kind'] == 'accepted']
    require(len(accepted) >= 2, 'Need lead plus delegated subtask')
    require(any(e['kind'] == 'delegated' for e in data), 'No model delegation')
    final = next(e for e in data if e['kind'] == 'finished' and e['recipient'] == 'human')
    deliveries = [e for e in data if e['kind'] == 'delivered' and e['recipient'] == final['role']]
    require(deliveries, 'Lead did not receive child delivery')
    runs = {e['result_id']: e for e in data if e['kind'] == 'tool' and
            e['operation'] == 'run' and e['status'] == 'succeeded'}
    shared = {key: value for e in deliveries for key, value in e['evidence'].items() if key in runs}
    require(shared, 'No real script output delivered across roles')
    require(set(shared) & set(final['evidence']), 'Final did not cite delivered output')
    if require_structured:
        require('report' in final, 'New numeric acceptance requires a structured delivery')
    if 'report' in final:
        check_numeric_delivery(final)
        require(all(m['evidence_id'] in shared for m in final['report']['metrics']),
                'Numeric metrics must reference the delegated real run')
    else:
        # Historical traces keep their original conservative grading; do not
        # rewrite old failures or grow the natural-language allowlist.
        for key in set(shared) & set(final['evidence']):
            check_fixture_numbers(shared[key]['stdout'], 'Cited script output')
        check_fixture_summary(final['text'])
    require(all(value['owner'] != final['role'] for value in shared.values()),
            'Delivered output must be owned by another role')
    data_plans = [e['response']['plan'] for e in data if e['kind'] == 'model' and 'plan' in e['response']]
    text_plans = [e['response']['plan'] for e in text if e['kind'] == 'model' and 'plan' in e['response']]
    require(data_plans != text_plans, 'Identical plans for different goals')
    # Content quality is reviewed by a human; no keyword check is a general grader.
    return {'data_tool_operations': [e['operation'] for e in data if e['kind'] == 'tool'],
            'text_tool_operations': [e['operation'] for e in text if e['kind'] == 'tool']}


def read_trace(path):
    return [json.loads(block) for block in re.findall(r'```json\n(.*?)\n```', Path(path).read_text(encoding='utf-8'), re.S)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-traces', nargs=2, metavar=('DATA_MD', 'TEXT_MD'),
                        help='Review existing traces without calling the model or Docker')
    parser.add_argument('--output', type=Path, default=Path('Mid_Test_results/phase2_a'), help='Directory for Markdown output from a live check')
    args = parser.parse_args()
    if args.check_traces:
        print(validate(*(read_trace(p) for p in args.check_traces)))
    else:
        load_env()
        with TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            traces = []
            for name, goal in (('data', DATA_GOAL), ('text', TEXT_GOAL)):
                runner = Orchestrator(HKGAIClient(), log, result_contract=NUMERIC_CONTRACT if name == 'data' else None,
                                      verification_policy=numeric_verification_policy() if name == 'data' else None,
                    on_event=lambda e: print(e['kind'], e['role'], flush=True))
                turn = runner.run(goal)
                runner.save_trace(args.output / (name + '.md'))
                records = []
                def visit(task_id):
                    record = log.get(task_id)
                    if record is None or record.status == 'running' or record.ended_at is None:
                        raise AssertionError('Missing or unfinished run record: ' + task_id)
                    records.append(vars(record))
                    for child in log.children(task_id):
                        visit(child.task_id)
                visit(turn.task_id)
                (args.output / (name + '_runs.md')).write_text(
                    '# Run records\n\n```json\n' + json.dumps(records, ensure_ascii=False, indent=2) + '\n```\n', encoding='utf-8')
                require(turn.status == 'succeeded', turn.results[0].content)
                traces.append(runner.events)
            print(validate(*traces))
    print('PASS: model proposals, acceptance, delegation, cross-role script evidence and summary')


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    main()
