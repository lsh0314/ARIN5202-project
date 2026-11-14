"""Live HKGAI regression for user constraints. No GitHub writes; keeps all attempts."""
import argparse
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.hkgai import HKGAIClient, load_env
from multiagent.evaluation import evaluate_file
from multiagent.runtime import configure_utf8_stdio


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--original', action='store_true', help='Use the unchanged original C fixture')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    load_env()
    client = HKGAIClient()
    os.environ['ARIN5202_RUN_DB'] = str(args.output / 'runs.sqlite3')
    original = Path(__file__).resolve().parents[1] / 'tests/fixtures/evaluation_live.json'
    if args.original:
        batch = json.loads(original.read_text(encoding='utf-8'))
    else:
        batch = {'version':1, 'cases':[
            {'id':'different_numbers',
             'goal':'Calculate the total and average of 7, 9, 11. You must delegate the calculation to the other role with all inputs. That role must run Python and deliver actual JSON stdout with total and average. Final answer must include this exact sentence: total=27; average=9; the claim total=30 is wrong. Select the delegated run evidence. No remote writes.',
             'expected_answer_contains':['total=27; average=9; the claim total=30 is wrong'],
             'verification_policy':{'rules':[
                 {'id':'total','kind':'numeric_equals','field':'total','expected':27,'owner':'delegated'},
                 {'id':'average','kind':'numeric_equals','field':'average','expected':9,'owner':'delegated'}]},
             'role_expectations':{r:{'verification_policy':{'rules':[
                 {'id':'total','kind':'numeric_equals','field':'total','expected':27},
                 {'id':'average','kind':'numeric_equals','field':'average','expected':9}]}}
                 for r in ('analyst','reviewer')}},
            {'id':'different_text',
             'goal':'请另一角色独立复核以下两份声明，然后汇总：甲说“展厅周二开放”，乙说“展厅周二和周四开放”。只根据原文作答，不运行代码、不请求外部写入。子角色和最终回答都必须逐字包含以下三句：两者均提及周二。只有乙明确提及周四。甲未说明周四是否开放。',
             'expected_answer_contains':['两者均提及周二。','只有乙明确提及周四。','甲未说明周四是否开放。'],
             'role_expectations':{r:{'expected_answer_contains':['两者均提及周二。','只有乙明确提及周四。','甲未说明周四是否开放。']} for r in ('analyst','reviewer')}},
            {'id':'direct_no_delegation',
             'goal':'Answer directly. Do not delegate, run tools, or request approval. Your final answer must contain exactly this phrase: Ready for the next step.',
             'expected_answer_contains':['Ready for the next step.']}
        ]}
    cases = args.output / 'cases.json'
    cases.write_text(json.dumps(batch,ensure_ascii=False,indent=2),encoding='utf-8')
    return evaluate_file(cases,args.output/'report.json',client,timeout=3600)


if __name__ == '__main__':
    raise SystemExit(main())
