import subprocess
import sys
import unittest
from unittest.mock import patch
from multiagent.sandbox import ExecutionSession


class SandboxTests(unittest.TestCase):
    def test_docker_text_round_trip_is_utf8_independent_of_host_locale(self):
        run = subprocess.run
        text = '\u8f93\u5165\u6570\u636e\uff1a12 18 15\n'
        worker = (
            'import sys\n'
            'data = sys.stdin.buffer.read()\n'
            'sys.stdout.buffer.write(data)\n'
            'sys.stderr.buffer.write("\\u6838\\u5bf9\\u5b8c\\u6210".encode("utf-8"))\n'
        )

        def local_worker(args, **kwargs):
            self.assertEqual(args, ['docker', 'run', 'fixture'])
            kwargs.setdefault('encoding', 'ascii')
            return run([sys.executable, '-B', '-c', worker], **kwargs)

        with patch('multiagent.sandbox.subprocess.run', side_effect=local_worker):
            result = ExecutionSession()._docker(['run', 'fixture'], input=text)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, text)
        self.assertEqual(result.stderr, '\u6838\u5bf9\u5b8c\u6210')

    def session(self):
        s = ExecutionSession()
        s.volumes = {r: 'test-' + r for r in s.roles}
        return s

    def test_reject_before_execution(self):
        s = self.session()
        with patch.object(s, '_docker') as docker:
            for source, role in [('', None), ('print(1)', 'unknown')]:
                with self.assertRaises(ValueError):
                    s.send(source, role)
            docker.assert_not_called()

    def test_group_security_and_task_contract(self):
        s = self.session()
        with patch.object(s, '_docker', return_value=subprocess.CompletedProcess([], 0, 'ok', '')) as docker:
            turn = s.send('print(1)')
        self.assertEqual(turn.status, 'succeeded')
        runs = [call.args[0] for call in docker.call_args_list if call.args[0][0] == 'run']
        self.assertEqual(len(runs), 2)
        for args in runs:
            for flag in ['--network=none', '--read-only', '--cap-drop=ALL', '--user=65534:65534']:
                self.assertIn(flag, args)
            self.assertIn('PYTHONIOENCODING=utf-8', args)
            self.assertFalse(any('type=bind' in x for x in args))
        self.assertNotEqual(runs[0][runs[0].index('--mount')+1], runs[1][runs[1].index('--mount')+1])
        self.assertEqual(len({r.task_id for r in turn.results}), 2)
        self.assertTrue(all(r.parent_task_id == turn.task_id for r in turn.results))

    def test_timeout_cleans_container_and_continues(self):
        s = self.session()
        ok = subprocess.CompletedProcess([], 0, '', '')
        with patch.object(s, '_docker', side_effect=[subprocess.TimeoutExpired('docker', 1), ok, ok, ok]) as docker:
            turn = s.send('pass')
        self.assertEqual([r.status for r in turn.results], ['failed', 'succeeded'])
        self.assertEqual(docker.call_args_list[1].args[0][:2], ['rm', '-f'])
