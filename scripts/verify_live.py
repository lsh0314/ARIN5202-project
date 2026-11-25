"""Explicit live acceptance: three paid/limited HKGAI calls, synthetic inputs only."""
import sys
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from multiagent.chat import ChatSession
from multiagent.hkgai import HKGAIClient, load_env


class RecordingClient:
    def __init__(self, client):
        self.client = client
        self.requests = []

    def complete(self, messages):
        self.requests.append(deepcopy(messages))
        return self.client.complete(messages)


def main():
    load_env()
    client = RecordingClient(HKGAIClient())
    session = ChatSession(client)
    marker = 'PRIVATE_ACCEPTANCE_74192'
    private = session.send('Private check marker: %s. Reply only with "Private message received."' % marker, 'analyst')
    print('private:', private.status, private.task_id, flush=True)
    public = 'Group chat check: describe your role in one sentence without calling tools.'
    group = session.send(public)
    print('group:', group.status, group.task_id, flush=True)
    if private.status != 'succeeded' or group.status != 'succeeded':
        for result in private.results + group.results:
            if result.status != 'succeeded':
                print(result.role_id, result.content)
        return 1
    if len(client.requests) != 3:
        raise AssertionError('Expected exactly three live requests')
    if marker not in str(client.requests[0]):
        raise AssertionError('Private request did not contain its marker')
    for request in client.requests[1:]:
        if marker in str(request):
            raise AssertionError('Private input leaked to group')
        if not any(message['content'] == public for message in request):
            raise AssertionError('Group request did not contain the public input')
    if group.recipients != ('analyst', 'reviewer'):
        raise AssertionError('Group did not address both roles')
    for result in private.results + group.results:
        print('%s | %s | %s' % (result.channel, result.role_id, result.content))
    print('PASS: live private + group; both recipients; private marker absent from both group requests.')
    return 0


if __name__ == '__main__':
    from multiagent.runtime import configure_utf8_stdio
    configure_utf8_stdio()
    sys.exit(main())
