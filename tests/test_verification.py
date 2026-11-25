"""Independent completion checks and bounded repair in the actual graph."""
import json
import tempfile
import unittest
from pathlib import Path
from test_orchestrator import ScriptedClient, FakeExecution, negotiation, ACCEPT, FINISH
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog

POLICY={'rules':[{'id':'deliverable','kind':'text_contains','value':'ready'}]}

class VerificationTests(unittest.TestCase):
    def run_case(self, actions, policy=POLICY, max_steps=32):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        log=SQLiteRunLog(Path(directory.name)/'runs.sqlite3')
        client=ScriptedClient(negotiation()+[ACCEPT]+actions)
        runner=Orchestrator(client,log,FakeExecution,max_steps=max_steps,verification_policy=policy)
        return runner.run('Produce the requested deliverable'),runner,client,log

    def test_rejected_proposal_repairs_before_only_one_completion(self):
        turn,runner,client,log=self.run_case([FINISH,dict(action='finish',text='ready',evidence_ids=[])])
        self.assertEqual(turn.status,'succeeded',turn.results)
        self.assertEqual([e['status'] for e in runner.events if e['kind']=='verification'],['rejected','passed'])
        self.assertEqual(sum(e['kind']=='finished' for e in runner.events),1)
        self.assertIn('verification_feedback',client.requests[-1][1]['content'])
        self.assertNotIn('"value": "ready"',client.requests[-1][1]['content'])
        self.assertEqual(runner.steps,7)

    def test_persistent_rejection_exhausts_original_budget_no_tools(self):
        turn,runner,_,_=self.run_case([FINISH]*3,max_steps=8)
        self.assertEqual(turn.status,'failed')
        self.assertEqual(runner.steps,8)
        self.assertFalse(any(e['kind']=='finished' for e in runner.events))
        self.assertFalse(FakeExecution.instances[-1].calls)
        self.assertTrue(FakeExecution.instances[-1].closed)

    def test_no_policy_does_not_claim_independent_success(self):
        turn,runner,_,_=self.run_case([FINISH],policy=None)
        self.assertEqual(turn.status,'succeeded')
        self.assertEqual([e['status'] for e in runner.events if e['kind']=='verification'],['unverified'])
        self.assertIn('not independently verified',turn.results[0].content)

    def test_model_cannot_replace_trusted_rules(self):
        bad=dict(FINISH,verification_policy={'rules':[]})
        turn,runner,_,_=self.run_case([bad,dict(action='finish',text='ready',evidence_ids=[])])
        self.assertEqual(turn.status,'succeeded')
        self.assertEqual(sum(e['kind']=='invalid_response' for e in runner.events),1)

    def test_policy_survives_restart_without_supplied_policy(self):
        from test_human import DurableExecution
        from multiagent.human_orchestrator import HumanOrchestrator
        with tempfile.TemporaryDirectory() as d:
            log=SQLiteRunLog(Path(d)/'runs.sqlite3')
            initial=HumanOrchestrator(ScriptedClient(negotiation()+[ACCEPT,{'action':'clarify','question':'scope?'}]),log,DurableExecution,verification_policy=POLICY)
            waiting=initial.run('Create deliverable')
            request=initial.store.pending()[0]['request_id']
            resumed=HumanOrchestrator(ScriptedClient([FINISH,dict(action='finish',text='ready',evidence_ids=[])]),log,DurableExecution)
            turn=resumed.resume(request,'answer','confirmed')
            self.assertEqual(turn.task_id,waiting.task_id)
            self.assertEqual(turn.status,'succeeded',turn.results)
            self.assertEqual([e['status'] for e in resumed.events if e['kind']=='verification'],['rejected','passed'])

    def test_numeric_repair_uses_real_new_run_and_no_fixed_fixture(self):
        from test_memory import LocalExecution
        def tool(op,content=None):return dict(action='tool',operation=op,path='price.py',content=content)
        def propose(c):return dict(action='finish',text='Calculation delivered',evidence_ids=[c['available_evidence_ids'][-1]])
        policy={'rules':[dict(id='price',kind='numeric_equals',field='cost',expected=7.25)]}
        with tempfile.TemporaryDirectory() as d:
            log=SQLiteRunLog(Path(d)/'runs.sqlite3')
            client=ScriptedClient(negotiation()+[ACCEPT,tool('create','print("cost=9")'),tool('run'),propose,
                tool('update','print("cost=7.25")'),tool('run'),propose])
            runner=Orchestrator(client,log,LocalExecution,verification_policy=policy)
            turn=runner.run('Compute cost from supplied prices')
            self.assertEqual(turn.status,'succeeded',turn.results)
            self.assertEqual([e['status'] for e in runner.events if e['kind']=='verification'],['rejected','passed'])
            self.assertEqual(sum(e['kind']=='tool' and e['operation']=='run' for e in runner.events),2)
            self.assertEqual(sum(e['kind']=='finished' for e in runner.events),1)

    def test_child_proposal_not_delivered_before_checks_pass(self):
        policy=dict(POLICY,scope='all')
        actions=[dict(action='delegate',to='reviewer',goal='Provide ready note'),ACCEPT,FINISH,
                 dict(action='finish',text='ready',evidence_ids=[]),dict(action='finish',text='ready',evidence_ids=[])]
        turn,runner,_,_=self.run_case(actions,policy=policy)
        self.assertEqual(turn.status,'succeeded',turn.results)
        self.assertEqual([e['status'] for e in runner.events if e['kind']=='verification'],['rejected','passed','passed'])
        self.assertEqual(sum(e['kind']=='delivered' for e in runner.events),1)

    def test_checker_uses_only_selected_evidence_and_rejects_wrong_type(self):
        from multiagent.verification import normalize_policy,check_delivery
        policy=normalize_policy({'rules':[dict(id='cost',kind='numeric_equals',field='cost',expected=12.5,owner='delegated')]})
        for evidence in ({},{'x':dict(owner='analyst',operation='run',path='x.py',stdout='cost=12.5')},
                         {'x':dict(owner='reviewer',operation='test',path='x.py',stdout='cost=12.5')},
                         {'x':dict(owner='reviewer',operation='run',path='x.py',stdout='{"cost":true}')},
                         {'x':dict(owner='reviewer',operation='run',path='x.py',stdout='cost=11')}):
            result=check_delivery(policy,dict(role='analyst',text='I passed',evidence=evidence))
            self.assertEqual(result['status'],'rejected')
        evidence={'x':dict(owner='reviewer',operation='run',path='x.py',stdout='cost=12.5')}
        self.assertEqual(check_delivery(policy,dict(role='analyst',text='',evidence=evidence))['status'],'passed')

    def test_invalid_or_empty_policy_fails_before_model_or_tools(self):
        from multiagent.verification import normalize_policy
        for raw in ({'rules':[]},{'rules':[dict(id='x',kind='execute',command='unsafe')]},
                    {'rules':[dict(id='x',kind='numeric_equals',field='cost',expected=True)]},
                    {'rules':POLICY['rules']*2}):
            with self.assertRaises(ValueError):normalize_policy(raw)

    def test_verifier_error_is_fatal_not_a_passing_verdict(self):
        from unittest.mock import patch
        with patch('multiagent.graph_runtime.check_delivery',side_effect=RuntimeError('checker unavailable')):
            turn,runner,_,_=self.run_case([FINISH])
        self.assertEqual(turn.status,'failed')
        self.assertFalse(any(e['kind']=='finished' for e in runner.events))

    def test_cli_loads_policy_and_refuses_resume_override(self):
        from unittest.mock import patch
        from multiagent.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            filename=Path(d)/'policy.json';filename.write_text(json.dumps(POLICY))
            with patch('multiagent.__main__.load_env'),patch('multiagent.__main__.HKGAIClient'),patch('multiagent.__main__.run_task',return_value=0) as run:
                self.assertEqual(main(['--task','Produce ready','--verification-policy',str(filename)]),0)
                self.assertEqual(run.call_args.kwargs['verification_policy']['rules'][0]['value'],'ready')
                with self.assertRaises(SystemExit):main(['--answer','request','--response','ok','--verification-policy',str(filename)])

    def test_joint_policy_rejects_run_without_test_and_other_task_test(self):
        from scripts.verify_delegation import numeric_verification_policy
        from multiagent.verification import normalize_policy,check_delivery
        policy=normalize_policy(numeric_verification_policy((2,4,6),require_test=True))
        proposal=dict(role='analyst',text='done',evidence={
            'run':dict(owner='reviewer',operation='run',path='x.py',stdout='total=12\naverage=4')},
            source_tasks={'run':'calculation'})
        self.assertEqual(check_delivery(policy,proposal)['status'],'rejected')
        proposal['evidence']['test']=dict(owner='reviewer',operation='test',path='test_x.py',stdout='OK')
        proposal['source_tasks']['test']='unrelated-task'
        self.assertEqual(check_delivery(policy,proposal)['status'],'rejected')
        proposal['source_tasks']['test']='calculation'
        self.assertEqual(check_delivery(policy,proposal)['status'],'passed')

if __name__=='__main__':unittest.main()
