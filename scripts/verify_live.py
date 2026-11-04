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
    private = session.send('私聊验收标记为 %s。请只回复：私聊已收到。' % marker, 'analyst')
    print('private:', private.status, private.task_id, flush=True)
    public = '群聊验收：请用一句话说明你的角色，不要调用工具。'
    group = session.send(public)
    print('group:', group.status, group.task_id, flush=True)
    if private.status != 'succeeded' or group.status != 'succeeded':
        for result in private.results + group.results:
            if result.status != 'succeeded':
                print(result.role_id, result.content)
        return 1
    assert len(client.requests) == 3
    assert marker in str(client.requests[0])
    for request in client.requests[1:]:
        assert marker not in str(request), 'Private input leaked to group'
        assert any(message['content'] == public for message in request)
    assert group.recipients == ('analyst', 'reviewer')
    for result in private.results + group.results:
        print('%s | %s | %s' % (result.channel, result.role_id, result.content))
    print('PASS: live private + group; both recipients; private marker absent from both group requests.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
