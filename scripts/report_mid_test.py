"""Read-only first-run report: process metrics and separate human quality notes."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.team import Team


def collect(output):
    cases=[]
    for scenario in (1,2,3):
        scene=output/('scenario%d'%scenario)
        team=Team(scene/'team') if (scene/'team/runs.sqlite3').exists() else None
        reports={x['task_id']:x for x in team.report()['tasks']} if team else {}
        for number in (1,2):
            marker=scene/('task%d-start.json'%number)
            value=json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {}
            root=value.get('task_id')
            item=dict(scenario=scenario, task=number, status='not_started', task_id=root,
                      model_requests=0, delegations=0, tool_executions=0, elapsed_seconds=None,
                      quality='not assessed; no completed delivery')
            if root in reports:
                item.update(reports[root])
            elif team and team.data['active'] and number == len(team.data['tasks']):
                # Start command is still running; do not invent a final result.
                root=team.data['active'];item.update(reports.get(root,{}))
            if item['status']=='not_started' and number==2:
                item['failure']='Task 1 has not been completed and reviewed; dependency not advanced'
            quality=scene/('quality_task%d.json'%number)
            if quality.exists():
                item['quality']=json.loads(quality.read_text(encoding='utf-8'))
            item['database']=str((scene/'team/runs.sqlite3').resolve())
            item['export_directory']=str((scene/('export_task%d'%number)).resolve()) if (scene/('export_task%d'%number)).exists() else None
            cases.append(item)
    return dict(not_course_grade=True, cases=cases)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--report', type=Path, required=True)
    a=p.parse_args()
    if a.report.exists():
        raise ValueError('Choose a new report path; preserve earlier snapshots')
    data=collect(a.output)
    a.report.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(a.report)

if __name__=='__main__':main()
