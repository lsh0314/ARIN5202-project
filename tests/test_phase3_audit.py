import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from multiagent.human import canonical, digest
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.webtools import WebTools
from scripts.phase3_audit import (audit_publication, content_hash, read_ledger,
                                 review_template, save_json, validate_final_delivery,
                                 validate_review, validate_sources, verify_remote)
from scripts.verify_phase3 import main as acceptance_main
import test_external_tools
from test_human import DurableExecution
from test_orchestrator import ACCEPT, FINISH, ScriptedClient, negotiation


class PublicationAuditTests(unittest.TestCase):
    setUp = test_external_tools.GitAdapterTests.setUp

    def prepare(self, retrieval='valid'):
        self.content = '# Summary\r\nGit is free software.\r\nSource: https://example.org/about\r\n'
        self.sources = [{'url': 'https://example.org/about', 'text': 'Git is free software.',
                         'sha256': 'a' * 64, 'retrieved_at': '2026-11-12T00:00:00+00:00',
                         'truncated': False}]

        class FixtureWeb(WebTools):
            description = 'Fixture public source'
            def call(inner, operation, path):
                return self.sources[0]

        search = {'action': 'tool', 'operation': 'search',
                  'path': 'Git version control', 'content': None}
        fetch = {'action': 'tool', 'operation': 'fetch',
                 'path': 'https://git-scm.com/about', 'content': None}
        retrieval_actions = {
            'valid': [search, fetch],
            'missing_search': [fetch],
            'wrong_order': [fetch, search],
            'wrong_query': [{**search, 'path': 'unrelated'}, fetch],
            'wrong_page': [search, {**fetch, 'path': 'https://example.org/about'}],
        }[retrieval]
        client = ScriptedClient(negotiation() + [ACCEPT, *retrieval_actions,
            {'action': 'critical', 'operation': 'github_push', 'target': 'summary.md',
             'content': self.content}])
        runner = HumanOrchestrator(client, self.log, DurableExecution,
                                   adapters={'github_push': self.adapter}, web_tools=FixtureWeb())
        turn = runner.run('Publish only supported facts')
        self.assertEqual(turn.status, 'waiting', turn.results)
        row = runner.store.pending()[0]
        self.state = {'repository': self.adapter.repository, 'branch': self.adapter.branch,
                      'live': False,
                      'before': None, 'root': turn.task_id, 'request': row['request_id'],
                      'payload': json.loads(row['payload'])}
        self.review = review_template(self.state, self.sources)
        self.review.update(reviewer='independent test reviewer', all_claims_reviewed=True,
                           claims=[{'claim': 'Git is free software.', 'source_url': self.sources[0]['url'],
                                    'source_quote': 'Git is free software.', 'verdict': 'supported'}])
        return runner

    def publish(self):
        self.prepare()
        runner = HumanOrchestrator(ScriptedClient([FINISH]), self.log, DurableExecution,
                                   adapters={'github_push': self.adapter})
        turn = runner.resume(self.state['request'], 'approve')
        self.assertEqual(turn.status, 'succeeded')
        self.events = runner.events
        self.receipt = next(e['result'] for e in runner.events if e['kind'] == 'critical_executed')
        self.write_evidence()

    def write_evidence(self):
        for name, value in [('acceptance', self.state), ('sources', self.sources),
                            ('source-review', self.review), ('receipt', self.receipt),
                            ('execution-events', self.events)]:
            save_json(self.directory / (name + '.json'), value)

    def test_unreviewed_template_and_unsupported_claim_are_rejected(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, 'reviewer'):
            validate_review(self.state, self.sources, review_template(self.state, self.sources))
        self.review['claims'][0]['verdict'] = 'unsupported'
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            validate_review(self.state, self.sources, self.review)

    def test_quote_and_review_bindings_fail_closed(self):
        self.prepare()
        for mutation, message in [
                (lambda r: r.update(content_sha256='0' * 64), 'document'),
                (lambda r: r.update(sources_digest='0' * 64), 'snapshots'),
                (lambda r: r['claims'][0].update(source_quote='A named creator'), 'quote'),
                (lambda r: r['claims'][0].update(source_url='https://other.example'), 'not fetched'),
                (lambda r: r.update(all_claims_reviewed=False), 'all substantive')]:
            review = copy.deepcopy(self.review)
            mutation(review)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate_review(self.state, self.sources, review)

    def test_real_local_git_audit_is_readonly_and_preserves_crlf(self):
        self.publish()
        before = self.adapter.refs()
        with patch.object(HumanOrchestrator, 'resume', side_effect=AssertionError('Must not resume')), \
                patch.object(self.adapter, 'execute', side_effect=AssertionError('Must not write')):
            result = audit_publication(self.directory, self.adapter)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['remote']['content_sha256'], content_hash(self.content))
        self.assertEqual(self.adapter.refs(), before)
        self.assertEqual(read_ledger(self.directory, self.state)['status'], 'completed')

    def test_receipt_mismatch_never_reaches_network(self):
        self.publish()
        for key in ('repository', 'branch', 'path', 'parent', 'content_sha256', 'url'):
            receipt = {**self.receipt, key: 'wrong'}
            with self.subTest(key=key), patch.object(self.adapter, 'refs') as refs, \
                    self.assertRaises(ValueError):
                verify_remote(self.adapter, self.state, receipt)
            refs.assert_not_called()

    def test_actual_parent_must_match_not_just_claimed_receipt(self):
        self.publish()
        altered = copy.deepcopy(self.state)
        altered['payload']['prepared']['parent_commit'] = '0' * 40
        receipt = {**self.receipt, 'parent': '0' * 40}
        with self.assertRaisesRegex(ValueError, 'Actual commit parent'):
            verify_remote(self.adapter, altered, receipt)

    def test_missing_database_does_not_create_one(self):
        state = {'request': 'missing'}
        missing = self.directory / 'absent'
        with self.assertRaisesRegex(ValueError, 'missing'):
            read_ledger(missing, state)
        self.assertFalse(missing.exists())

    def test_rejected_or_changed_approval_cannot_pass_audit(self):
        self.publish()
        with self.log._transaction() as c:
            c.execute("UPDATE human_requests SET response=? WHERE request_id=?",
                      (canonical({'decision': 'reject', 'answer': None}), self.state['request']))
        with self.assertRaisesRegex(ValueError, 'explicit approval'):
            audit_publication(self.directory, self.adapter)

    def test_changed_sources_cannot_be_substituted_even_with_new_review(self):
        self.publish()
        self.sources[0]['text'] += ' A later changed page.'
        self.review['sources_digest'] = digest(self.sources)
        self.write_evidence()
        with self.assertRaisesRegex(ValueError, 'original approval checkpoint'):
            audit_publication(self.directory, self.adapter)

    def test_changed_execution_receipt_is_rejected(self):
        self.publish()
        for event in self.events:
            if event['kind'] == 'critical_executed':
                event['result'] = {**event['result'], 'url': 'https://example.org/fake'}
        save_json(self.directory / 'execution-events.json', self.events)
        with self.assertRaisesRegex(ValueError, 'receipt/event'):
            audit_publication(self.directory, self.adapter)

    def test_explicit_bare_repository_config_is_supported(self):
        original = self.adapter._git
        with patch.object(self.adapter, '_git',
                          side_effect=lambda *a, **kw: original(
                              '-c', 'safe.bareRepository=explicit', *a, **kw)):
            self.publish()
            self.assertEqual(audit_publication(self.directory, self.adapter)['status'], 'passed')

    def test_audit_cli_never_loads_env_model_or_runner(self):
        self.publish()
        with patch('scripts.verify_phase3.load_env') as env, \
                patch('scripts.verify_phase3.HKGAIClient') as client, \
                patch('scripts.verify_phase3.HumanOrchestrator') as runner, \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                redirect_stdout(io.StringIO()):
            acceptance_main(['audit', '--output', str(self.directory)])
        env.assert_not_called()
        client.assert_not_called()
        runner.assert_not_called()
        self.assertTrue((self.directory / 'audit.json').is_file())

    def test_approve_without_review_cannot_initialize_model_or_resume(self):
        self.prepare()
        save_json(self.directory / 'acceptance.json', self.state)
        save_json(self.directory / 'sources.json', self.sources)
        save_json(self.directory / 'source-review.json', review_template(self.state, self.sources))
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.HKGAIClient') as client, \
                patch('scripts.verify_phase3.HumanOrchestrator') as runner, \
                self.assertRaisesRegex(ValueError, 'reviewer'):
            acceptance_main(['approve', '--output', str(self.directory)])
        client.assert_not_called()
        runner.assert_not_called()
        self.assertNotIn('refs/heads/' + self.adapter.branch, self.adapter.refs())

    def test_failed_reaudit_replaces_old_success_report(self):
        self.publish()
        save_json(self.directory / 'audit.json', {'status': 'passed'})
        self.adapter._git('update-ref', 'refs/heads/' + self.adapter.branch,
                          self.base, cwd=self.remote)
        with patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                self.assertRaisesRegex(ValueError, 'Remote head'):
            acceptance_main(['audit', '--output', str(self.directory)])
        report = json.loads((self.directory / 'audit.json').read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'failed')
        self.assertIn('Remote head', report['error'])

    def test_receipt_survives_failure_after_successful_push(self):
        self.prepare()
        for name, value in [('acceptance', self.state), ('sources', self.sources),
                            ('source-review', self.review)]:
            save_json(self.directory / (name + '.json'), value)

        class PostWriteFailure(HumanOrchestrator):
            def resume(inner, *args, **kwargs):
                super().resume(*args, **kwargs)
                raise RuntimeError('post-write failure')

        runner = PostWriteFailure(ScriptedClient([FINISH]), self.log, DurableExecution,
                                  adapters={'github_push': self.adapter})
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                patch('scripts.verify_phase3.HumanOrchestrator', return_value=runner), \
                self.assertRaisesRegex(RuntimeError, 'post-write'):
            acceptance_main(['approve', '--output', str(self.directory)])
        self.assertTrue((self.directory / 'receipt.json').is_file())
        self.assertTrue((self.directory / 'execution-events.json').is_file())
        self.assertFalse((self.directory / 'audit.json').exists())
        self.assertEqual(audit_publication(self.directory, self.adapter)['status'], 'passed')

    def test_invalid_later_resume_does_not_erase_original_events(self):
        self.publish()
        original = (self.directory / 'execution-events.json').read_bytes()
        runner = HumanOrchestrator(ScriptedClient([]), self.log, DurableExecution,
                                   adapters={'github_push': self.adapter})
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                patch('scripts.verify_phase3.HumanOrchestrator', return_value=runner), \
                self.assertRaises(ValueError):
            acceptance_main(['reject', '--output', str(self.directory)])
        self.assertEqual((self.directory / 'execution-events.json').read_bytes(), original)

    def test_repeat_cannot_be_used_as_first_approval(self):
        self.prepare()
        save_json(self.directory / 'acceptance.json', self.state)
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                patch('scripts.verify_phase3.HumanOrchestrator') as runner, \
                self.assertRaisesRegex(RuntimeError, 'completed approval'):
            acceptance_main(['repeat', '--output', str(self.directory)])
        runner.assert_not_called()
        self.assertEqual(read_ledger(self.directory, self.state)['status'], 'waiting')
        self.assertNotIn('refs/heads/' + self.adapter.branch, self.adapter.refs())

    def test_repeat_after_completed_approval_keeps_remote_unchanged(self):
        self.publish()
        before = self.adapter.refs()
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                redirect_stdout(io.StringIO()):
            acceptance_main(['repeat', '--output', str(self.directory)])
        self.assertEqual(self.adapter.refs(), before)

    def test_start_crash_preserves_events_and_sources(self):
        source = {'url': 'https://example.org/about', 'text': 'A source.',
                  'sha256': 'a' * 64}

        class CrashedRunner:
            events = [{'kind': 'tool', 'operation': 'fetch', 'status': 'succeeded',
                       'stdout': json.dumps(source)}]

            def run(inner, goal):
                raise RuntimeError('preview failed')

            def save_trace(inner, path):
                path.write_text('retained trace', encoding='utf-8')

        output = self.directory / 'failed-start'
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                patch('scripts.verify_phase3.HumanOrchestrator', return_value=CrashedRunner()), \
                self.assertRaisesRegex(RuntimeError, 'preview failed'):
            acceptance_main(['start', '--output', str(output),
                             '--repository', self.adapter.repository, '--branch', self.adapter.branch])
        self.assertEqual(json.loads((output / 'sources.json').read_text(encoding='utf-8')), [source])
        self.assertTrue((output / 'start-events.json').is_file())
        self.assertTrue((output / 'start.md').is_file())
        state = json.loads((output / 'acceptance.json').read_text(encoding='utf-8'))
        self.assertIn('before', state)

    def test_required_search_and_fetch_are_checked_before_approval(self):
        self.prepare(retrieval='missing_search')
        for name, value in [('acceptance', self.state), ('sources', self.sources),
                            ('source-review', self.review)]:
            save_json(self.directory / (name + '.json'), value)
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.HumanOrchestrator') as runner, \
                self.assertRaisesRegex(ValueError, 'search.*fetch'):
            acceptance_main(['approve', '--output', str(self.directory)])
        runner.assert_not_called()
        self.assertEqual(read_ledger(self.directory, self.state)['status'], 'waiting')

    def test_retrieval_order_query_and_page_are_not_interchangeable(self):
        self.prepare()
        row = read_ledger(self.directory, self.state)
        original = json.loads(row['checkpoint'])
        tools = [e for e in original['events'] if e['kind'] == 'tool']
        for mutation in ('wrong_order', 'wrong_query', 'wrong_page', 'failed_search'):
            events = copy.deepcopy(tools)
            if mutation == 'wrong_order':
                events.reverse()
            elif mutation == 'wrong_query':
                events[0]['path'] = 'another query'
            elif mutation == 'wrong_page':
                events[1]['path'] = 'https://another.example'
            else:
                events[0]['status'] = 'failed'
            checkpoint = {**original, 'events': events}
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, 'search.*fetch'):
                validate_sources({**row, 'checkpoint': canonical(checkpoint)}, self.sources)

    def test_malformed_review_and_sources_raise_clear_validation_errors(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, 'review.*object'):
            validate_review(self.state, self.sources, [])
        malformed = [{**self.sources[0], 'text': None}]
        review = {**self.review, 'sources_digest': digest(malformed)}
        with self.assertRaisesRegex(ValueError, 'source snapshot'):
            validate_review(self.state, malformed, review)

    def run_script_workflow(self, decision):
        output = self.directory / 'script-workflow'
        page = {
            'url': 'https://git-scm.com/about',
            'text': ('Git was created to support Linux kernel development, with speed as a design goal. '
                     'The official overview identifies Git as free software under GPLv2.'),
            'sha256': 'b' * 64, 'retrieved_at': '2026-11-12T00:00:00+00:00',
            'truncated': False,
        }

        class FixtureWeb(WebTools):
            def call(inner, operation, path):
                if operation == 'search':
                    return {'sources': [{'url': page['url'], 'title': 'Git'}]}
                return page

        def make_runner(client, log, **kwargs):
            return HumanOrchestrator(client, log, DurableExecution, **kwargs)

        before = self.adapter.refs()
        with patch('scripts.verify_phase3.load_env'), \
                patch('scripts.verify_phase3.GitPushAdapter', return_value=self.adapter), \
                patch('scripts.verify_phase3.WebTools', FixtureWeb), \
                patch('scripts.verify_phase3.HumanOrchestrator', side_effect=make_runner), \
                patch('scripts.verify_phase3.HKGAIClient') as provider, \
                redirect_stdout(io.StringIO()):
            acceptance_main(['start', '--output', str(output),
                             '--repository', self.adapter.repository, '--branch', self.adapter.branch])
            self.assertEqual(self.adapter.refs(), before)
            review = json.loads((output / 'source-review.json').read_text(encoding='utf-8'))
            self.assertFalse(review['all_claims_reviewed'])
            if decision == 'approve':
                with self.assertRaisesRegex(ValueError, 'reviewer'):
                    acceptance_main(['approve', '--output', str(output)])
                self.assertEqual(self.adapter.refs(), before)
                # This is an offline test attestation, not a real human review.
                review.update(reviewer='offline fixture reviewer', all_claims_reviewed=True,
                              claims=[{'claim': page['text'], 'source_url': page['url'],
                                       'source_quote': page['text'], 'verdict': 'supported'}])
                save_json(output / 'source-review.json', review)
            acceptance_main([decision, '--output', str(output)])
            if decision == 'approve':
                acceptance_main(['repeat', '--output', str(output)])
                acceptance_main(['audit', '--output', str(output)])
            provider.assert_not_called()
        return output, before

    def test_complete_script_approve_repeat_audit_reports_actual_commit(self):
        output, before = self.run_script_workflow('approve')
        receipt = json.loads((output / 'receipt.json').read_text(encoding='utf-8'))
        report = json.loads((output / 'audit.json').read_text(encoding='utf-8'))
        events = json.loads((output / 'execution-events.json').read_text(encoding='utf-8'))
        self.assertEqual(report['status'], 'passed')
        self.assertNotEqual(self.adapter.refs(), before)
        final = next(e for e in events if e['kind'] == 'finished' and e['recipient'] == 'human')
        self.assertIn(receipt['url'], final['text'])
        self.assertEqual(report['remote']['commit'], receipt['commit'])

    def test_complete_script_reject_keeps_remote_and_creates_no_receipt(self):
        output, before = self.run_script_workflow('reject')
        self.assertEqual(self.adapter.refs(), before)
        self.assertFalse((output / 'receipt.json').exists())
        self.assertFalse((output / 'audit.json').exists())
        self.assertTrue((output / 'reject.md').is_file())

    def test_only_final_human_delivery_can_report_the_receipt_url(self):
        receipt = {'url': 'https://github.com/team/project/commit/' + 'a' * 40}
        cases = [
            [],
            [{'kind': 'finished', 'recipient': 'analyst', 'text': receipt['url']}],
            [{'kind': 'finished', 'recipient': 'human', 'text': 'Published.'}],
            [{'kind': 'finished', 'recipient': 'human', 'text': receipt['url']},
             {'kind': 'finished', 'recipient': 'human', 'text': 'Omitted in final answer.'}],
            [{'kind': 'critical_executed', 'recipient': 'human', 'text': receipt['url']}],
        ]
        for events in cases:
            with self.subTest(events=events), self.assertRaisesRegex(ValueError, 'Final human delivery'):
                validate_final_delivery(events, receipt)
        validate_final_delivery(
            [{'kind': 'finished', 'recipient': 'human', 'text': 'Published: ' + receipt['url']}], receipt)
