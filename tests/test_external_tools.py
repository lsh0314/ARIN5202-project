import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from multiagent.github_tools import GitPushAdapter
from multiagent.human import HumanStateError
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from multiagent.webtools import WebTools, RetrievalError, public_endpoint, download
from test_human import DurableExecution
from test_orchestrator import ScriptedClient, negotiation, ACCEPT, FINISH


class WebTests(unittest.TestCase):
    def test_private_dns_and_mixed_answers_are_rejected(self):
        for addresses in [['127.0.0.1'], ['169.254.169.254'], ['::1'], ['1.1.1.1', '10.0.0.1']]:
            records = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in addresses]
            with patch('socket.getaddrinfo', return_value=records), self.assertRaises(RetrievalError):
                public_endpoint('https://example.org')
        for url in ['file:///etc/passwd', 'http://example.org', 'https://u:p@example.org', 'https://example.org:22']:
            with self.assertRaises(RetrievalError):
                public_endpoint(url)

    def test_redirect_revalidates_private_destination(self):
        from unittest.mock import MagicMock
        conn = MagicMock()
        conn.getresponse.return_value.status = 302
        conn.getresponse.return_value.getheader.return_value = 'https://127.0.0.1/secret'
        with patch('multiagent.webtools.PinnedHTTPS', return_value=conn), patch(
                'multiagent.webtools.public_endpoint',
                side_effect=[('example.org', '1.1.1.1', '/'), RetrievalError('private')]):
            with self.assertRaises(RetrievalError):
                download('https://example.org')
        conn.close.assert_called_once()

    def test_search_and_fetch_keep_source_provenance(self):
        web = WebTools()
        data = {'query': {'search': [{'title': 'Example', 'pageid': 12, 'snippet': '<b>fact</b>'}]}}
        with patch('multiagent.webtools.download', return_value=('url', 'application/json', json.dumps(data).encode())):
            result = web.call('search', 'example')
        self.assertEqual(result['sources'][0]['url'], 'https://en.wikipedia.org/?curid=12')
        with patch('multiagent.webtools.download', return_value=('https://example.org/final', 'text/html',
                b'<title>Title</title><script>bad()</script><p>Evidence</p>')):
            result = web.call('fetch', 'https://example.org')
        self.assertEqual(result['url'], 'https://example.org/final')
        self.assertIn('Evidence', result['text'])
        self.assertNotIn('bad()', result['text'])
        self.assertEqual(len(result['sha256']), 64)


class LocalGitAdapter(GitPushAdapter):
    """Only tests permit local bare remotes. Production accepts GitHub SSH only."""
    def _git(self, *args, **kwargs):
        return super()._git('-c', 'protocol.file.allow=always', *args, **kwargs)


class GitTransportDiagnosticsTests(unittest.TestCase):
    def test_transport_errors_are_actionable_without_raw_diagnostics(self):
        adapter = GitPushAdapter('team/project', 'test/research')
        cases = [
            ('Host key verification failed.', 'SSH host key verification failed'),
            ('Permission denied (publickey).', 'SSH public-key authentication failed'),
            ('Could not resolve hostname github.com', 'Remote host name resolution failed'),
            ('Connection timed out', 'Remote connection timed out'),
            ('Connection refused', 'Remote connection was refused'),
            ('An unknown failure', 'verify host authentication and remote state'),
        ]
        for diagnostic, expected in cases:
            result = subprocess.CompletedProcess(
                ['git'], 128, stdout=b'', stderr=(diagnostic + '\nPRIVATE_DIAGNOSTIC').encode())
            with self.subTest(diagnostic=diagnostic), \
                    patch('multiagent.github_tools.subprocess.run', return_value=result) as run, \
                    self.assertRaises(RuntimeError) as caught:
                adapter.refs()
            message = str(caught.exception)
            self.assertIn(expected, message)
            self.assertNotIn('PRIVATE_DIAGNOSTIC', message)
            self.assertIn('No automatic retry', message)
            self.assertEqual(run.call_count, 1)
            self.assertIn('BatchMode=yes', run.call_args.kwargs['env']['GIT_SSH_COMMAND'])
            self.assertNotIn('StrictHostKeyChecking=no', run.call_args.kwargs['env']['GIT_SSH_COMMAND'])

    def test_push_authentication_error_still_warns_about_unknown_remote_outcome(self):
        adapter = GitPushAdapter('team/project', 'test/research')
        result = subprocess.CompletedProcess(['git'], 128, b'', b'Connection timed out')
        with patch('multiagent.github_tools.subprocess.run', return_value=result), \
                self.assertRaises(RuntimeError) as caught:
            adapter._git('push', '--atomic', 'unused')
        self.assertIn('Remote outcome may be unknown', str(caught.exception))


class GitAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.remote = self.directory / 'remote.git'
        self.adapter = LocalGitAdapter('team/project', 'test/research')
        self.adapter.remote = str(self.remote)
        git = self.adapter._git
        git('init', '--bare', str(self.remote))
        tree = git('mktree', cwd=self.remote, data='')
        commit = git('commit-tree', tree, cwd=self.remote, data='Initial\n')
        git('update-ref', 'refs/heads/main', commit, cwd=self.remote)
        self.base = commit
        self.log = SQLiteRunLog(self.directory / 'runs.sqlite3')

    def runner(self, actions):
        return HumanOrchestrator(ScriptedClient(actions), self.log, DurableExecution,
                                 adapters={'github_push': self.adapter})

    def waiting(self):
        runner = self.runner(negotiation() + [ACCEPT,
            {'action': 'critical', 'operation': 'github_push', 'target': 'summary.md',
             'content': '# Summary\nSource: https://example.org\n'}])
        turn = runner.run('Research and publish')
        self.assertEqual(turn.status, 'waiting', turn.results)
        return runner.store.pending()[0]['request_id']

    def test_prepare_is_readonly_reject_keeps_remote_unchanged(self):
        before = self.adapter.refs()
        request = self.waiting()
        self.assertEqual(self.adapter.refs(), before)
        self.assertEqual(self.runner([]).resume(request, 'reject').status, 'rejected')
        self.assertEqual(self.adapter.refs(), before)

    def test_approve_creates_real_commit_and_repeat_is_rejected(self):
        request = self.waiting()
        self.assertEqual(self.runner([FINISH]).resume(request, 'approve').status, 'succeeded')
        commit = self.adapter.refs()['refs/heads/test/research']
        self.assertEqual(self.adapter._git('show', commit + ':summary.md', cwd=self.remote),
                         '# Summary\nSource: https://example.org')
        self.assertEqual(self.adapter._git('rev-parse', commit + '^', cwd=self.remote), self.base)
        with self.assertRaises(HumanStateError):
            self.runner([]).resume(request, 'approve')
        self.assertEqual(self.adapter.refs()['refs/heads/test/research'], commit)

    def test_changed_remote_requests_fresh_approval(self):
        request = self.waiting()
        self.adapter._git('update-ref', 'refs/heads/test/research', self.base, cwd=self.remote)
        turn = self.runner([]).resume(request, 'approve')
        self.assertEqual(turn.status, 'waiting', turn.results)
        self.assertEqual(self.adapter.refs()['refs/heads/test/research'], self.base)

    def test_remote_race_at_push_is_rejected_atomically(self):
        prepared = self.adapter.prepare('analyst', 'summary.md', 'approved', None)
        original = self.adapter._git

        def racing(*args, **kwargs):
            if args[0] == 'push':
                original('update-ref', 'refs/heads/test/research', self.base, cwd=self.remote)
            return original(*args, **kwargs)

        with patch.object(self.adapter, '_git', side_effect=racing), self.assertRaises(RuntimeError):
            self.adapter.execute('analyst', 'summary.md', 'approved', prepared, None)
        self.assertEqual(self.adapter.refs()['refs/heads/test/research'], self.base)

    def test_existing_branch_race_preserves_other_commit(self):
        original = self.adapter._git
        original('update-ref', 'refs/heads/test/research', self.base, cwd=self.remote)
        prepared = self.adapter.prepare('analyst', 'summary.md', 'approved', None)
        tree = original('rev-parse', self.base + '^{tree}', cwd=self.remote)
        other = original('commit-tree', tree, '-p', self.base, cwd=self.remote, data='Teammate\n')

        def racing(*args, **kwargs):
            if args[0] == 'push':
                original('update-ref', 'refs/heads/test/research', other, cwd=self.remote)
            return original(*args, **kwargs)

        with patch.object(self.adapter, '_git', side_effect=racing), self.assertRaises(RuntimeError):
            self.adapter.execute('analyst', 'summary.md', 'approved', prepared, None)
        self.assertEqual(self.adapter.refs()['refs/heads/test/research'], other)

    def test_content_binding_and_path_checks(self):
        for path in ['../x.md', '/x.md', '.git/config.txt', 'nested/../x.md', 'code.py']:
            with self.assertRaises(ValueError):
                self.adapter.prepare('analyst', path, 'text', None)
        prepared = self.adapter.prepare('analyst', 'summary.md', 'approved', None)
        with self.assertRaises(ValueError):
            self.adapter.execute('analyst', 'summary.md', 'changed', prepared, None)
        with self.assertRaises(ValueError):
            GitPushAdapter('team/project', 'main')

    def test_expired_and_unapproved_gateway_calls_do_not_push(self):
        from datetime import datetime, timedelta, timezone
        request = self.waiting()
        runner = self.runner([])
        row = runner.store.get(request)
        with self.assertRaises(HumanStateError):
            runner.gateway.execute(request, row['root_id'], row['task_id'], row['role'],
                                   json.loads(row['payload']), None)
        self.log.clock = lambda: datetime.now(timezone.utc) + timedelta(days=2)
        self.assertEqual(runner.resume(request, 'approve').status, 'timed_out')
        self.assertNotIn('refs/heads/test/research', self.adapter.refs())


class WebWiringTests(unittest.TestCase):
    def test_logged_search_evidence_delivered_to_model_and_human(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            web = WebTools()
            actions = negotiation() + [ACCEPT,
                {'action': 'tool', 'operation': 'search', 'path': 'Python', 'content': None},
                lambda ctx: {'action': 'finish', 'text': 'Source: https://example.org',
                             'evidence_ids': ctx['available_evidence_ids']}]
            runner = HumanOrchestrator(ScriptedClient(actions), log, DurableExecution, web_tools=web)
            with patch.object(web, 'call', return_value={'sources': [{'url': 'https://example.org'}]}):
                turn = runner.run('Find a source')
            self.assertEqual(turn.status, 'succeeded', turn.results)
            event = next(e for e in runner.events if e['kind'] == 'tool')
            self.assertEqual(log.get(event['result_id']).owner, 'analyst')
            self.assertEqual(event['operation'], 'search')
