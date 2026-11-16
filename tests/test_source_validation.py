import json
import tempfile
import unittest
from pathlib import Path
from multiagent.orchestrator import Orchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ScriptedClient, FakeExecution, negotiation, ACCEPT, FINISH

BAD = "with open('input.txt', encoding='utf-8') as f: nums=[int(line.strip()) for line in f if line.strip()] print('input=', nums) total=sum(nums) average=total/len(nums) print('total=', total) print('average=', average) assert total==6, 'total should be 6' assert average==2, 'average should be 2' print('ALL ASSERTIONS PASSED' n)"

class SourceValidationTests(unittest.TestCase):
    def run_actions(self, actions, budget=32):
        with tempfile.TemporaryDirectory() as d:
            log=SQLiteRunLog(Path(d)/'runs.sqlite3')
            class Client(ScriptedClient):
                def complete_structured(self,messages,schema=None):
                    if len(self.requests)==6:self.retry_schema=schema
                    return self.complete(messages)
            client=Client(negotiation()+[ACCEPT]+actions)
            runner=Orchestrator(client,log,FakeExecution,max_steps=budget)
            result=runner.run('生成脚本')
            return result,runner,client

    def test_observed_invalid_source_is_rejected_then_corrected_lines_written_once(self):
        bad=dict(action='tool',operation='create',path='test.py',content=BAD)
        good=dict(action='tool',operation='create',path='test.py',lines=['nums = [1, 2, 3]','assert sum(nums) == 6','print(sum(nums))',''])
        result,runner,client=self.run_actions([bad,good,FINISH])
        self.assertEqual(result.status,'succeeded',result.results)
        self.assertEqual(runner.execution.calls,[('analyst','create','test.py','\n'.join(good['lines']))])
        self.assertEqual(client.retry_schema['properties']['lines']['type'],'array')
        self.assertNotIn('content',client.retry_schema['properties'])
        self.assertIn('line=1',next(e['error'] for e in runner.events if e['kind']=='invalid_response'))

    def test_persistent_invalid_source_is_never_written_or_executed(self):
        bad=dict(action='tool',operation='create',path='test.py',content=BAD)
        result,runner,client=self.run_actions([bad,bad,bad])
        self.assertEqual(result.status,'failed')
        self.assertEqual(runner.execution.calls,[])
        self.assertEqual(len(client.requests),8)

    def test_syntax_error_after_protocol_repair_gets_one_bounded_correction(self):
        extra=dict(action='tool',operation='create',path='test.py',
                   content='print("ok")\n',content_encoding=None)
        malformed=dict(action='tool',operation='create',path='test.py',
                       lines=['def broken(:'])
        corrected=dict(action='tool',operation='create',path='test.py',
                       lines=['print("ok")'])
        result,runner,client=self.run_actions([extra,malformed,corrected,FINISH])
        self.assertEqual(result.status,'succeeded',result.results)
        self.assertEqual(runner.execution.calls,[('analyst','create','test.py','print("ok")')])
        invalid=[event for event in runner.events if event['kind']=='invalid_response']
        self.assertEqual(len(invalid),2)
        self.assertIn('line=1',invalid[1]['error'])
        self.assertEqual(len(client.requests),9)

    def test_extra_fields_and_invalid_syntax_are_corrected_in_the_same_retry(self):
        bad=dict(action='tool',operation='create',path='test.py',content=BAD,content_note=None)
        good=dict(action='tool',operation='create',path='test.py',lines=['print(6)'])
        result,runner,client=self.run_actions([bad,good,FINISH])
        self.assertEqual(result.status,'succeeded',result.results)
        self.assertEqual(client.retry_schema['properties']['lines']['type'],'array')
        self.assertEqual(runner.execution.calls,[('analyst','create','test.py','print(6)')])

    def test_lines_do_not_silently_repair_or_execute_source(self):
        for lines in (['print(1)\nprint(2)'],['if True:','print(1)'],['return 1'],[1]):
            with self.subTest(lines=lines):
                bad=dict(action='tool',operation='create',path='test.py',lines=lines)
                result,runner,_=self.run_actions([bad,bad])
                self.assertEqual(result.status,'failed')
                self.assertEqual(runner.execution.calls,[])

    def test_valid_source_is_preserved_and_compilation_has_no_side_effect(self):
        content='raise RuntimeError("must not execute during validation")\n'
        action=dict(action='tool',operation='create',path='test.py',content=content)
        result,runner,_=self.run_actions([action,FINISH])
        self.assertEqual(result.status,'succeeded')
        self.assertEqual(runner.execution.calls[0][-1],content)

    def test_lines_cannot_bypass_path_or_mix_payloads(self):
        for bad in (dict(action='tool',operation='create',path='../x.py',lines=['pass']),
                    dict(action='tool',operation='create',path='x.py',lines=['pass'],content='pass'),
                    dict(action='tool',operation='read',path='x.py',lines=[])):
            result,runner,_=self.run_actions([bad,bad])
            self.assertEqual(result.status,'failed')
            self.assertEqual(runner.execution.calls,[])

if __name__=='__main__':unittest.main()
