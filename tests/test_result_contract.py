"""Evidence-based numeric delivery, not recognition of fixture prose."""
import copy
import unittest


class NumericContractTests(unittest.TestCase):
    def test_arbitrary_metric_names_units_and_fractional_values(self):
        from multiagent.results import validate_report, render_report
        report={'version':'numeric-v1',
                'metrics':[dict(name='cost',field='amount',evidence_id='actual',unit='元')],
                'comparisons':[dict(metric='cost',claimed=10,source_quote='预算10元')]}
        evidence={'actual':dict(owner='analyst',operation='run',stdout='{"amount":12.5}')}
        contract={'metrics':{'cost':'元'},'comparisons':['cost']}
        result=validate_report(report,evidence,['actual'],'核对预算10元',contract)
        self.assertEqual(result['values'],{'cost':12.5})
        self.assertEqual(result['comparisons'][0]['difference'],-2.5)
        self.assertIn('低于实际 2.5 元',render_report(result))

    def report(self, total=78, average=26, claimed=80):
        from multiagent.results import validate_report, render_report
        data = {'version':'numeric-v1', 'metrics':[
            {'name':'total','evidence_id':'run-1','field':'total','unit':'人'},
            {'name':'average','evidence_id':'run-1','field':'average','unit':'人'}],
            'comparisons':[{'metric':'total','claimed':claimed,'source_quote':str(claimed)}]}
        evidence = {'run-1':{'owner':'reviewer','operation':'run','stdout':f'total={total}\naverage={average}\n','path':'calc.py'}}
        goal=f'核对人数，原声称{claimed}人'
        return data, evidence, goal, validate_report, render_report

    def test_numeric_values_are_read_from_real_evidence_and_not_fixed_fixture(self):
        for total, avg, claim in ((78,26,80),(12,4,10),(0,0,0),(-6,-2,-3)):
            with self.subTest(total=total):
                data,evidence,goal,validate,render=self.report(total,avg,claim)
                validated=validate(data,evidence,['run-1'],goal)
                self.assertEqual(validated['values'],{'total':total,'average':avg})
                check=validated['comparisons'][0]
                self.assertEqual(check['matches'],total==claim)
                self.assertEqual(check['difference'],claim-total)
                self.assertIn(str(total),render(validated))

    def test_no_model_verdict_or_free_text_can_contradict_rendered_result(self):
        data,evidence,goal,validate,_=self.report()
        for field in ('text','verdict','difference'):
            bad=copy.deepcopy(data);bad['comparisons'][0][field]='错误判断'
            with self.assertRaises(ValueError):validate(bad,evidence,['run-1'],goal)
        bad=copy.deepcopy(data);bad['text']='总数999，原声称正确'
        with self.assertRaises(ValueError):validate(bad,evidence,['run-1'],goal)

    def test_missing_foreign_or_unselected_evidence_and_fake_source_are_rejected(self):
        data,evidence,goal,validate,_=self.report()
        for selected in ([],['other']):
            with self.assertRaises(ValueError):validate(data,evidence,selected,goal)
        with self.assertRaises(ValueError):validate(data,{},['run-1'],goal)
        data['comparisons'][0]['source_quote']='不存在的原文'
        with self.assertRaises(ValueError):validate(data,evidence,['run-1'],goal)

    def test_machine_evidence_is_unambiguous_finite_and_numeric(self):
        data,evidence,goal,validate,_=self.report()
        for stdout in ('{"total":78,"total":80,"average":26}',
                       'total=78\ntotal=80\naverage=26',
                       '{"total":true,"average":26}',
                       '{"total":NaN,"average":26}',
                       '合计78人，平均26人',
                       '{"total":"78","average":26}'):
            with self.subTest(stdout=stdout):
                evidence['run-1']['stdout']=stdout
                with self.assertRaises(ValueError):validate(data,evidence,['run-1'],goal)
        evidence['run-1']['stdout']='{"total":78,"average":26}'
        self.assertEqual(validate(data,evidence,['run-1'],goal)['values']['total'],78)

    def test_duplicate_metrics_and_unknown_comparisons_are_rejected(self):
        data,evidence,goal,validate,_=self.report()
        data['metrics'].append(copy.deepcopy(data['metrics'][0]))
        with self.assertRaises(ValueError):validate(data,evidence,['run-1'],goal)
        data['metrics'].pop();data['comparisons'][0]['metric']='unknown'
        with self.assertRaises(ValueError):validate(data,evidence,['run-1'],goal)

    def test_independent_oracle_rejects_wrong_values_claims_and_modified_prose(self):
        from scripts.verify_delegation import check_numeric_delivery
        data,evidence,goal,validate,render=self.report()
        final={'role':'analyst','report':data,'evidence':evidence,'text':render(validate(data,evidence,['run-1'],goal))}
        check_numeric_delivery(final,(13,26,39),80,goal)
        for stdout in ('total=26\naverage=78','total=79\naverage=26'):
            wrong=copy.deepcopy(final);wrong['evidence']['run-1']['stdout']=stdout
            wrong['text']=render(validate(data,wrong['evidence'],['run-1'],goal))
            with self.assertRaises(AssertionError):check_numeric_delivery(wrong,(13,26,39),80,goal)
        for prose in ('合计26人，平均78人，声称80人正确。',
                      final['text']+'\n但原声称没有错误。',
                      final['text']+'\n可能不正确。'):
            wrong=copy.deepcopy(final);wrong['text']=prose
            with self.assertRaises(AssertionError):check_numeric_delivery(wrong,(13,26,39),80,goal)
        wrong=copy.deepcopy(final);wrong['report']['comparisons'][0]['claimed']=78
        with self.assertRaises(ValueError):check_numeric_delivery(wrong,(13,26,39),80,goal)

    def test_graph_numeric_delivery_uses_actual_delegated_run_and_keeps_isolation_probe(self):
        import tempfile
        from pathlib import Path
        from scripts.verify_phase2 import NumericJointClient, run_data_acceptance, validate_joint
        from scripts.verify_delegation import NUMERIC_CONTRACT, check_numeric_delivery, numeric_verification_policy
        from multiagent.runlog import SQLiteRunLog
        from test_memory import LocalExecution
        with tempfile.TemporaryDirectory() as d:
            log=SQLiteRunLog(Path(d)/'runs.sqlite3')
            turn,runner=run_data_acceptance(NumericJointClient(),log,LocalExecution,result_contract=NUMERIC_CONTRACT, verification_policy=numeric_verification_policy(require_test=True))
            self.assertEqual(turn.status,'succeeded',turn.results)
            final=validate_joint(runner.events,log)
            self.assertEqual(check_numeric_delivery(final)['values'],{'total':45,'average':15})
            probes=[e for e in runner.events if e['kind']=='isolation_probe']
            self.assertTrue(probes)
            self.assertTrue(all(e['status']=='failed' for e in probes))

    def test_contract_survives_restart_and_rejects_plain_finish_before_delivery(self):
        import tempfile
        from pathlib import Path
        from dataclasses import replace
        from multiagent.human_orchestrator import HumanOrchestrator
        from multiagent.runlog import SQLiteRunLog
        from test_human import DurableExecution
        from test_orchestrator import ScriptedClient, negotiation, ACCEPT, FINISH
        class NumericExecution(DurableExecution):
            def call_tool(self,*args):
                turn=super().call_tool(*args)
                result=replace(turn.results[0],stdout='total=78\naverage=26\n',content='total=78\naverage=26\n')
                return replace(turn,results=(result,))
        contract={'metrics':{'total':'人','average':'人'},'comparisons':['total']}
        with tempfile.TemporaryDirectory() as d:
            log=SQLiteRunLog(Path(d)/'runs.sqlite3')
            first=HumanOrchestrator(ScriptedClient(negotiation()+[ACCEPT,
                dict(action='tool',operation='run',path='calc.py',content=None),
                dict(action='clarify',question='确认范围？')]),log,NumericExecution,result_contract=contract)
            paused=first.run('核对人数，原声称80人')
            self.assertEqual(paused.status,'waiting')
            request=first.store.pending()[0]['request_id']
            def complete(context):
                data,*_=self.report()
                source=context['available_evidence_ids'][0]
                for metric in data['metrics']:metric['evidence_id']=source
                return dict(action='finish',report=data,evidence_ids=[source])
            resumed=HumanOrchestrator(ScriptedClient([FINISH,complete]),log,NumericExecution)
            turn=resumed.resume(request,'answer','确认')
            self.assertEqual(turn.status,'succeeded',turn.results)
            self.assertEqual(turn.task_id,paused.task_id)
            self.assertEqual(sum(e['kind']=='invalid_response' for e in resumed.events),1)
            self.assertIn('78',turn.results[0].content)

if __name__=='__main__':unittest.main()
