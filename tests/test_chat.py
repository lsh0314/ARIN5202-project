import unittest
from copy import deepcopy

from multiagent.chat import ChatSession
from multiagent.hkgai import ModelError


class RecordingClient:
    def __init__(self, fail_first=False):
        self.calls = []
        self.fail_first = fail_first

    def complete(self, messages):
        self.calls.append(deepcopy(messages))
        if self.fail_first and len(self.calls) == 1:
            raise ModelError('模拟网络故障')
        return '测试回答 %d' % len(self.calls)


class RoutingTests(unittest.TestCase):
    def test_private_never_enters_other_role_or_group_requests(self):
        client = RecordingClient()
        session = ChatSession(client)
        session.send('ANALYST_PRIVATE_83', 'analyst')
        session.send('REVIEWER_PRIVATE_27', 'reviewer')
        session.send('GROUP_PUBLIC_19')
        session.send('继续私聊', 'analyst')
        self.assertEqual(len(client.calls), 5)
        for i in (1, 2, 3):
            self.assertNotIn('ANALYST_PRIVATE_83', str(client.calls[i]))
        for i in (0, 2, 3, 4):
            self.assertNotIn('REVIEWER_PRIVATE_27', str(client.calls[i]))
        self.assertIn('ANALYST_PRIVATE_83', str(client.calls[4]))
        self.assertNotIn('GROUP_PUBLIC_19', str(client.calls[4]))
        for i in (2, 3):
            self.assertIn('GROUP_PUBLIC_19', str(client.calls[i]))

    def test_chat_passes_language_policy_and_original_user_text(self):
        for persistent in (False, True):
            client = RecordingClient()
            session = ChatSession(client, persistent=persistent)
            for message in ('Summarize the findings.', '请用中文总结。'):
                session.send(message)
                for request in client.calls[-2:]:
                    system = request[0]['content']
                    self.assertIn("match the language of the user's task", system)
                    self.assertIn('Default to English', system)
                    self.assertNotRegex(system, r'[\u3400-\u9fff]')
                    self.assertEqual(request[-1]['content'], message)

    def test_group_transcript_shared_next_turn_with_attribution(self):
        client = RecordingClient()
        session = ChatSession(client)
        first = session.send('第一轮')
        second = session.send('第二轮')
        for request in client.calls[2:]:
            self.assertIn('[Group reply from analyst]', str(request))
            self.assertIn('[Group reply from reviewer]', str(request))
            self.assertIn('测试回答 1', str(request))
            self.assertIn('测试回答 2', str(request))
        self.assertEqual(client.calls[0][1:], client.calls[1][1:])
        self.assertNotEqual(first.task_id, second.task_id)
        ids = {first.task_id, second.task_id}
        for turn in (first, second):
            self.assertEqual(turn.recipients, ('analyst', 'reviewer'))
            for result in turn.results:
                self.assertEqual(result.parent_task_id, turn.task_id)
                self.assertNotIn(result.task_id, ids)
                ids.add(result.task_id)

    def test_one_failure_does_not_prevent_other_role_reply(self):
        client = RecordingClient(fail_first=True)
        session = ChatSession(client)
        turn = session.send('hello')
        self.assertEqual([r.status for r in turn.results], ['failed', 'succeeded'])
        self.assertEqual(turn.status, 'failed')
        session.send('next')
        self.assertNotIn('模拟网络故障', str(client.calls[2:]))

    def test_invalid_input_never_calls_model(self):
        client = RecordingClient()
        session = ChatSession(client)
        for message, target in [(' ', None), ('hi', 'unknown')]:
            with self.assertRaises(ValueError):
                session.send(message, target)
        self.assertEqual(client.calls, [])


if __name__ == '__main__':
    unittest.main()
