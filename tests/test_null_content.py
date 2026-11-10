"""Only an unambiguous null placeholder may accompany a lines write."""
import json
import tempfile
import unittest
from pathlib import Path
from multiagent.orchestrator import Orchestrator
from multiagent.human_orchestrator import HumanOrchestrator
from multiagent.runlog import SQLiteRunLog
from test_orchestrator import ScriptedClient,FakeExecution,negotiation,ACCEPT,FINISH

OBSERVED=json.loads((Path(__file__).parent/'fixtures/lines_null_content.json').read_text())
GOOD=dict(action='tool',operation='create',path='new.py',lines=['print("new")'],content=None)

class NullContentTests(unittest.TestCase):
    def run_case(self,actions,human=False,budget=32):
        class RawClient(ScriptedClient):
            def complete(self,messages):
                self.requests.append(messages)
                action=next(self.actions)
                return action if isinstance(action,str) else json.dumps(action)
        with tempfile.TemporaryDirectory() as d:
            client=RawClient(negotiation()+[ACCEPT]+actions)
            runner=(HumanOrchestrator if human else Orchestrator)(client,SQLiteRunLog(Path(d)/'runs.sqlite3'),FakeExecution,max_steps=budget)
            turn=runner.run('Write a Python script')
            return turn,runner,client

    def test_both_observed_raw_responses_write_exact_lines_once_without_retry(self):
        for raw in OBSERVED:
            for human in (False,True):
                with self.subTest(human=human,raw=raw[:80]):
                    turn,runner,client=self.run_case([raw,FINISH],human)
                    self.assertEqual(turn.status,'succeeded',turn.results)
                    action=json.loads(raw)
                    self.assertEqual(runner.execution.calls,[('analyst','create',action['path'],'\n'.join(action['lines']))])
                    self.assertEqual(len(client.requests),7)
                    event=next(e for e in runner.events if e['kind']=='response_normalized')
                    self.assertEqual(event['response'],raw)
                    self.assertNotIn('content',event['normalized'])
                    self.assertFalse(any(e['kind']=='invalid_response' for e in runner.events))

    def test_create_update_empty_and_whitespace_lines_are_preserved(self):
        for op in ('create','update'):
            for lines in ([],[''],['  ','']):
                turn,runner,_=self.run_case([dict(GOOD,operation=op,path='note.txt',lines=lines),FINISH])
                self.assertEqual(turn.status,'succeeded',turn.results)
                self.assertEqual(runner.execution.calls[0][-1],'\n'.join(lines))

    def test_conflicting_payload_values_are_never_discarded(self):
        for content in ('','print("other")',False,0,[],{}):
            bad=dict(GOOD,content=content)
            turn,runner,_=self.run_case([bad,bad])
            self.assertEqual(turn.status,'failed')
            self.assertEqual(runner.execution.calls,[])
            self.assertFalse(any(e['kind']=='response_normalized' for e in runner.events))

    def test_duplicate_keys_unknown_fields_and_nonwrite_operations_still_fail(self):
        raw=json.dumps(GOOD)
        bads=[raw[:-1]+',"content":null}',raw[:-1]+',"lines":["pass"]}',
              dict(GOOD,content_note=None),dict(GOOD,role='reviewer'),
              *[dict(GOOD,operation=op) for op in ('read','run','test','delete')],
              dict(action='delegate',to='reviewer',goal='x',lines=['pass'],content=None)]
        for bad in bads:
            turn,runner,_=self.run_case([bad,bad])
            self.assertEqual(turn.status,'failed')
            self.assertEqual(runner.execution.calls,[])
            self.assertFalse(any(e['kind']=='delegated' for e in runner.events))

    def test_invalid_lines_syntax_paths_and_sizes_still_fail_before_write(self):
        bads=[dict(GOOD,lines=x) for x in (None,'pass',[1],['x\ny'],['return 1'],['if True:','pass'],['x'*24001])]
        bads += [dict(GOOD,path='../x.py'),dict(GOOD,path='x.sh')]
        for bad in bads:
            turn,runner,_=self.run_case([bad,bad])
            self.assertEqual(turn.status,'failed')
            self.assertEqual(runner.execution.calls,[])

    def test_normalization_cannot_reexecute_same_write_or_extend_budget(self):
        turn,runner,_=self.run_case([GOOD,GOOD,GOOD])
        self.assertEqual(turn.status,'failed')
        self.assertEqual(len(runner.execution.calls),1)
        turn,runner,client=self.run_case([GOOD,FINISH],budget=6)
        self.assertEqual(turn.status,'failed')
        self.assertEqual(len(client.requests),6)
        self.assertEqual(len(runner.execution.calls),1)

if __name__=='__main__':unittest.main()
