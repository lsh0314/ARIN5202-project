"""Controlled real-Docker proof of reject/repair/accept; no model claims."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog

class RepairClient:
    def __init__(self):
        def tool(operation, content=None):
            return dict(action='tool',operation=operation,path='cost.py',content=content)
        def finish(context):
            return dict(action='finish',text='Current calculated cost',evidence_ids=[context['available_evidence_ids'][-1]])
        self.actions=iter([dict(lead='analyst',plan='Delegate computation')] * 2 +
            [dict(lead='analyst',reason='Coordinate and check')] * 2 +
            [dict(accept=True,reason='Input available'),
             dict(action='delegate',to='reviewer',goal='Calculate the cost from supplied inputs'),
             dict(accept=True,reason='Input available'),tool('create','print("cost=9")'),tool('run'),finish,
             tool('update','print("cost=7.25")'),tool('test'),tool('run'),finish,finish])
    def complete(self,messages):
        action=next(self.actions)
        return json.dumps(action(json.loads(messages[1]['content'])) if callable(action) else action)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    db=args.output/'runs.sqlite3'
    if db.exists():parser.error('Use a new evidence directory')
    policy={'scope':'all','rules':[dict(id='cost',kind='numeric_equals',field='cost',expected=7.25)]}
    runner=Orchestrator(RepairClient(),SQLiteRunLog(db),verification_policy=policy)
    turn=runner.run('Calculate cost from 3.5 and 3.75 and deliver the real output')
    runner.save_trace(args.output/'trace.md')
    checks=[e for e in runner.events if e['kind']=='verification']
    passed=(turn.status=='succeeded' and [e['status'] for e in checks]==['rejected','passed','passed']
        and sum(e['kind']=='delivered' for e in runner.events)==1
        and sum(e['kind']=='tool' and e['operation']=='run' for e in runner.events)==2)
    (args.output/'result.json').write_text(json.dumps(dict(root=turn.task_id,passed=passed,
        mode='controlled_real_docker',model_calls=0),indent=2))
    if not passed:raise AssertionError(str(turn))
    print('PASS: rejected child proposal, real Docker repair/test/run, single delivery',turn.task_id)

if __name__=='__main__':main()
