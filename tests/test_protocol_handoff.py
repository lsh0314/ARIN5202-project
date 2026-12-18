"""Regressions for capability handoff and malformed retrieval actions."""
import json
import unittest
from unittest.mock import Mock

import test_teams
from test_teams import tool, finish, negotiation
from test_orchestrator import ACCEPT, FINISH, FakeExecution
from multiagent.orchestrator import Orchestrator, ACTION_PROTOCOL, _tool_response_schema
from multiagent.webtools import WebTools


class HandoffTests(unittest.TestCase):
    setUp = test_teams.TeamTests.setUp
    execute = test_teams.TeamTests.execute

    def test_missing_capability_corrected_before_child_creation(self):
        def missing(c):
            return dict(action='delegate', to='qa', goal='Read ' + c['available_artifacts'][0]['id'])
        def corrected(c):
            return dict(missing(c), artifact_ids=[c['available_artifacts'][0]['id']])
        def copy(c):
            return tool('import_artifact', next(iter(c['received_artifacts'])), 'copy.txt')
        _, runner, client = self.execute([
            tool('create', 'private.txt', 'selected only'), tool('publish', 'private.txt'),
            missing, corrected, ACCEPT, copy, tool('read', 'copy.txt'), finish, finish])
        self.assertEqual(sum(e['kind'] == 'delegated' for e in runner.events), 1)
        invalid = [e for e in runner.events if e['kind'] == 'invalid_response']
        self.assertEqual(len(invalid), 1)
        self.assertIn('artifact_ids', invalid[0]['error'])
        self.assertTrue(any(e.get('stdout') == 'selected only' for e in runner.events if e['kind'] == 'tool'))
        self.assertIn('Exact action:', str(client.requests))

    def test_repeated_missing_authorization_fails_without_child(self):
        def missing(c):
            return dict(action='delegate', to='qa', goal='Read ' + c['available_artifacts'][0]['id'])
        from test_orchestrator import ScriptedClient
        client = ScriptedClient(negotiation() + [ACCEPT, tool('create', 'p.txt', 'private'),
            tool('publish', 'p.txt'), missing, missing, missing])
        turn, runner = self.team.execute(client, goal='Review selected file')
        self.assertEqual(turn.status, 'failed')
        self.assertFalse(any(e['kind'] == 'delegated' for e in runner.events))
        self.assertIn('artifact_ids', turn.results[0].content)

    def test_other_role_cannot_import_undelivered_snapshot(self):
        secret = []
        def delegate(c):
            secret.append(c['available_artifacts'][0]['id'])
            return dict(action='delegate', to='qa', goal='Independent work')
        def unauthorized(c):
            self.assertEqual(c['available_artifacts'], [])
            return tool('import_artifact', secret[0], 'stolen.txt')
        _, runner, _ = self.execute([tool('create', 'p.txt', 'private'), tool('publish', 'p.txt'),
            delegate, ACCEPT, unauthorized, FINISH, finish])
        self.assertTrue(any(e['kind'] == 'invalid_response' and 'not explicitly delivered' in e['error'] for e in runner.events))
        self.assertFalse(any(e['kind'] == 'artifact_imported' for e in runner.events))

    def test_null_report_is_regenerated_as_text_not_silently_delivered(self):
        def bad(c):
            return dict(action='finish', text='OLD INVALID RESPONSE', report=None,
                        evidence_ids=c['available_evidence_ids'])
        def good(c):
            return dict(action='finish', text='Regenerated complete delivery',
                        evidence_ids=c['available_evidence_ids'])
        _, runner, _ = self.execute([tool('create','p.txt','actual artifact'),
                                    tool('publish','p.txt'),bad,good])
        delivered=next(e for e in runner.events if e['kind']=='finished' and e['recipient']=='human')
        self.assertEqual(delivered['text'],'Regenerated complete delivery')
        self.assertEqual(len(self.team.artifacts()),1)
        retries=[e for e in runner.events if e['kind']=='model_request'
                 and (e.get('schema') or {}).get('properties',{}).get('action',{}).get('enum')==['finish']]
        self.assertEqual(retries[-1]['schema']['required'],['action','text','evidence_ids'])
        self.assertFalse(any(e['kind']=='response_normalized' for e in runner.events))

    def test_null_report_does_not_authorize_unknown_evidence(self):
        from test_orchestrator import ScriptedClient
        bad=dict(action='finish',text='invalid',report=None,evidence_ids=['unauthorized'])
        c=ScriptedClient(negotiation()+[ACCEPT,bad,bad])
        turn,runner=self.team.execute(c,goal='Deliver')
        self.assertEqual(turn.status,'failed')
        self.assertFalse(any(e['kind']=='finished' for e in runner.events))
        self.assertEqual(self.team.artifacts(),{})

    def test_real_text_and_report_are_not_projected_away(self):
        from test_orchestrator import ScriptedClient
        bad=dict(action='finish',text='real text',report={'version':'numeric-v1'},evidence_ids=[])
        c=ScriptedClient(negotiation()+[ACCEPT,bad,bad])
        turn,runner=self.team.execute(c,goal='Deliver')
        self.assertEqual(turn.status,'failed')
        requests=[e for e in runner.events if e['kind']=='model_request']
        self.assertIsNone(requests[-1]['schema'])

    def test_extra_delegate_fields_preserve_explicit_selection_in_retry_schema(self):
        def bad(c):
            return dict(action='delegate', to='qa', goal='Review', artifact_ids=[c['available_artifacts'][0]['id']], content=None)
        def good(c):
            v=bad(c);del v['content'];return v
        _, runner, _ = self.execute([tool('create','p.txt','private'),tool('publish','p.txt'),bad,good,ACCEPT,finish,finish])
        retries=[e for e in runner.events if e['kind']=='model_request' and (e.get('schema') or {}).get('properties', {}).get('action', {}).get('enum') == ['delegate']]
        schema=retries[-1]['schema']
        self.assertIn('artifact_ids',schema['required'])
        delegated=next(e for e in runner.events if e['kind']=='delegated')
        self.assertEqual(len(delegated['artifact_ids']),1)


class RetrievalProtocolTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from multiagent.runlog import SQLiteRunLog
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.log=SQLiteRunLog(Path(self.temp.name)/'runs.sqlite3')

    def test_invalid_run_search_reasks_without_execution(self):
        bad=dict(action='tool',operation='run',path='search',content=None,note='placeholder')
        good=tool('search','academic writing detector reliability')
        client=Mock(spec=['complete']);client.complete.side_effect=[json.dumps(bad),json.dumps(good)]
        runner=Orchestrator(client,self.log,FakeExecution,web_tools=WebTools('bing'))
        result=runner.ask('analyst','fixture',ACTION_PROTOCOL,{},
            validator=lambda v:runner.validate_action(v,'analyst',0,(),{}))
        self.assertEqual(result,good)
        correction=client.complete.call_args.args[0][-1]['content']
        self.assertIn('run/test can only execute existing .py',correction)
        self.assertIn('"operation":"search"',correction)
        self.assertEqual(runner.steps,2)
        self.assertFalse(any(e['kind']=='tool' for e in runner.events))

    def test_boundaries_and_schema_content(self):
        runner=Orchestrator(None,self.log,FakeExecution,web_tools=WebTools())
        for action in [tool('run','search'),tool('test','https://example.org'),
                       tool('search','query','code'),tool('fetch','http://example.org'),tool('run','x.js')]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                runner.validate_action(action,'analyst',0,(),{})
        for action in [tool('search','query'),tool('fetch','https://example.org'),tool('run','x.py'),tool('test','x.py')]:
            runner.validate_action(action,'analyst',0,(),{})
        self.assertEqual(_tool_response_schema('import_artifact')['properties']['content']['type'],'string')
        self.assertEqual(_tool_response_schema('fetch')['properties']['content']['type'],'null')
        self.assertIn('pattern',_tool_response_schema('run')['properties']['path'])
