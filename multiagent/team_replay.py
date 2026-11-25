"""Replay a reviewed midtest_shared scenario without opening a live team."""
import argparse
import json
from pathlib import Path

from .chat import Role
from .team_display import TeamDisplay


def replay(directory, stream=None):
    report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
    roles = [Role(**r) for r in report['configuration']['roles']]
    view = TeamDisplay(roles, stream=stream, historical=True)
    published = {}
    root = final = None
    with (directory / 'events.jsonl').open(encoding='utf-8') as log:
        for line in log:
            event = json.loads(line)
            if event['kind'] == 'tool' and event['operation'] == 'publish' and event['status'] == 'succeeded':
                published[event['result_id']] = {'artifact': {'path': event['path']}}
            elif event['kind'] == 'delivered':
                event['evidence'] = {i: published[i] for i in event['evidence_ids'] if i in published}
            view.event(event)
            if event['kind'] == 'started':
                root, final = event['task_id'], None
            elif event['kind'] == 'finished' and event['recipient'] == 'human':
                final = event
    if final and any(t['task_id'] == root and t['status'] == 'succeeded' for t in report['tasks']):
        manifest = directory / 'export/artifact-manifest.json'
        exports = json.loads(manifest.read_text(encoding='utf-8')) if manifest.exists() else {}
        if exports.get('team_id') == report['team_id']:
            published.update({a['id']: {'artifact': a} for a in exports['artifacts']})
        view.delivery(final, [published[i]['artifact']['path'] for i in final['evidence_ids'] if i in published])
    view.write('END OF HISTORICAL REPLAY')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    replay(parser.parse_args().directory)
