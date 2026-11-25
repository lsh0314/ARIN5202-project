"""Adversarial checks of the acceptance oracle, not production bug claims."""
from contextlib import redirect_stderr
import gc
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch

from scripts import verify_phase4_a as h


class Phase4AuditRegression(unittest.TestCase):
    def setUp(self):
        # Exercise the legacy Windows text default on every platform. Explicit
        # UTF-8 remains untouched; an omitted encoding must not silently pass
        # merely because the developer's machine defaults to UTF-8.
        original_open = Path.open
        def legacy_open(path, mode='r', buffering=-1, encoding=None, errors=None, newline=None):
            if 'b' not in mode and encoding in (None, 'locale'):
                encoding = 'cp1252'
            return original_open(path, mode, buffering, encoding, errors, newline)
        patcher = patch.object(Path, 'open', legacy_open)
        patcher.start()
        self.addCleanup(patcher.stop)

    @classmethod
    def setUpClass(cls):
        cls.unexpected_failure = False
        cls.seed = Path(tempfile.mkdtemp(prefix='arin-phase4-seed-'))
        try:
            cls.report = h.run_suite(cls.seed / 'suite')
        except Exception:
            print('Seed failure evidence: ' + str(cls.seed), file=sys.stderr)
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.unexpected_failure:
            print('Seed failure evidence retained: ' + str(cls.seed), file=sys.stderr)
        else:
            shutil.rmtree(cls.seed)

    def run(self, result=None):
        try:
            return super().run(result)
        except BaseException:
            type(self).unexpected_failure = True
            raise

    def doCleanups(self):
        # unittest includes test, subtest and cleanup failures in this outcome,
        # including when pytest supplies the result object.
        succeeded = super().doCleanups()
        if not succeeded:
            type(self).unexpected_failure = True
        return succeeded

    def copied(self, directory, decision='approve'):
        target = directory / decision
        shutil.copytree(self.seed / 'suite' / decision, target)
        return target, self.report['cases'][decision]['root']

    def mutate_events(self, directory, root, edit):
        path = directory / 'traces' / (root + '.md')
        events = h.read_trace(path)
        edit(events)
        path.write_text('\n'.join('```json\n' + json.dumps(e) + '\n```' for e in events), encoding='utf-8')

    def test_missing_acceptance_and_wrong_delivery_are_rejected(self):
        for fault in ('accepted', 'recipient', 'order'):
            with self.subTest(fault=fault), h.retained_evidence() as d:
                directory, root = self.copied(d)
                def edit(events):
                    if fault == 'accepted':
                        events[:] = [e for e in events if e['kind'] != 'accepted']
                    elif fault == 'recipient':
                        next(e for e in events if e['kind'] == 'delivered')['recipient'] = 'reviewer'
                    else:
                        item = next(e for e in events if e['kind'] == 'delivered')
                        events.remove(item); events.insert(0, item)
                self.mutate_events(directory, root, edit)
                with self.assertRaisesRegex(RuntimeError, 'Expected one accepted|Event binding mismatch|Accept/delegate/finish/deliver order'):
                    h.validate_task(directory, root, 'approve')

    def test_parent_missing_or_wrong_delivery_is_rejected(self):
        for field in ('missing', 'sender', 'delegated_task', 'text'):
            with self.subTest(field=field), h.retained_evidence() as d:
                directory, root = self.copied(d)
                path = directory / 'answer-requests.jsonl'
                rows = h.read_jsonl(path); context = json.loads(rows[0][1]['content'])
                item = next(x for x in context['history'] if 'delegated_task' in x)
                if field == 'missing':
                    context['history'].remove(item)
                else:
                    item[field] = 'wrong'
                rows[0][1]['content'] = json.dumps(context)
                path.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
                with self.assertRaisesRegex(RuntimeError, 'Parent did not receive exact child delivery'):
                    h.validate_task(directory, root, 'approve')

    def test_child_database_identity_and_terminal_state_are_checked(self):
        for field, value in [('owner', 'analyst'), ('parent_task_id', 'wrong'),
                             ('status', 'failed'), ('kind', 'tool')]:
            with self.subTest(field=field), h.retained_evidence() as d:
                directory, root = self.copied(d)
                with h.closing(sqlite3.connect(directory / 'runs.sqlite3')) as connection:
                    connection.execute('UPDATE task_runs SET '+field+"=? WHERE owner='reviewer'", (value,))
                    connection.commit()
                with self.assertRaisesRegex(RuntimeError, 'Task tree/type/owner/status mismatch'):
                    h.validate_task(directory, root, 'approve')

    def test_request_bindings_and_nonterminal_records_are_checked(self):
        for mutation in ('request', 'running', 'orphan'):
            with self.subTest(mutation=mutation), h.retained_evidence() as d:
                directory, root = self.copied(d)
                with h.closing(sqlite3.connect(directory / 'runs.sqlite3')) as c:
                    if mutation == 'request':
                        c.execute("UPDATE human_requests SET role='reviewer' WHERE kind='approve'")
                    elif mutation == 'running':
                        c.execute("UPDATE task_runs SET status='running' WHERE owner='reviewer'")
                    else:
                        c.execute("INSERT INTO task_runs(task_id,parent_task_id,owner,started_at,status,kind) VALUES('orphan',?,'reviewer','now','waiting','role')", (root,))
                    c.commit()
                with self.assertRaisesRegex(RuntimeError, 'Human request task/role mismatch|Task tree/type/owner/status mismatch|Unexpected/orphan task records'):
                    h.validate_task(directory, root, 'approve')

    def test_chat_identity_and_display_negative_cases(self):
        for fault in ('swap_private', 'duplicate_group', 'display'):
            with self.subTest(fault=fault), h.retained_evidence() as d:
                directory = d / 'chat'; shutil.copytree(self.seed / 'suite/chat', directory)
                path = directory / 'chat-requests.jsonl'; rows = h.read_jsonl(path)
                if fault == 'swap_private':
                    rows[0][0], rows[-1][0] = rows[-1][0], rows[0][0]
                elif fault == 'duplicate_group':
                    rows[2][0] = rows[1][0]
                else:
                    log = directory / 'chat.log'
                    log.write_text(log.read_text(encoding='utf-8').replace('[analyst |', '[reviewer |'), encoding='utf-8')
                path.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
                with self.assertRaisesRegex(RuntimeError, 'Chat role/channel mismatch|CLI displayed wrong chat recipient'):
                    h.validate_chat(directory)

    def test_live_fault_injections_cannot_report_pass(self):
        # Patches exist only in disposable test processes, never in runtime files.
        faults = {
            'private_swap': """
from multiagent.chat import ChatSession
old=ChatSession.send
def wrong(self,text,target=None,**kw):
    return old(self,text,{'analyst':'reviewer','reviewer':'analyst'}.get(target,target),**kw)
ChatSession.send=wrong
""",
            'duplicate_group': """
from multiagent.chat import ChatSession
old=ChatSession.send
def wrong(self,text,target=None,**kw):
    if target is None: self.roles['reviewer']=self.roles['analyst']
    return old(self,text,target,**kw)
ChatSession.send=wrong
""",
            'lost_delivery': """
from multiagent.orchestrator import Orchestrator
old=Orchestrator.event
def wrong(self,kind,task_id,role,**details):
    if kind=='accepted': return
    if kind=='delivered':
        self.state['frames'][-1]['context']['history']=[]
        details['recipient']='reviewer'
    return old(self,kind,task_id,role,**details)
Orchestrator.event=wrong
""",
            'bad_child': """
from multiagent.runlog import SQLiteRunLog
old=SQLiteRunLog.finish
def wrong(self,task_id,status,error=None):
    old(self,task_id,status,error)
    if self.get(task_id).owner=='reviewer':
        with self._transaction() as c:
            c.execute("UPDATE task_runs SET status='failed',owner='analyst',parent_task_id=(SELECT task_id FROM task_runs WHERE kind='root') WHERE task_id=?",(task_id,))
SQLiteRunLog.finish=wrong
"""}
        for name, fault in faults.items():
            with self.subTest(fault=name), h.retained_evidence() as d:
                driver = d / 'fault.py'
                driver.write_text('import sys,runpy\nsys.path.insert(0,' + repr(str(h.ROOT)) + ')\n' +
                                  fault + '\nrunpy.run_path(' + repr(str(h.DRIVER)) + ',run_name="__main__")', encoding='utf-8')
                reason = ('Chat role/channel mismatch' if name in ('private_swap', 'duplicate_group') else
                          'Task tree/type/owner/status mismatch' if name == 'bad_child' else
                          'start: expected exit 2, got 1')
                with patch.object(h, 'DRIVER', driver), self.assertRaisesRegex(RuntimeError, reason):
                    h.run_suite(d / 'suite')
                self.assertEqual(json.loads((d/'suite/report.json').read_text(encoding='utf-8'))['status'], 'failed')
                if name == 'lost_delivery':
                    self.assertIn('Expected actual child delivery before proceeding',
                                  (d/'suite/approve/start.log').read_text(encoding='utf-8'))

    def test_replay_corruption_is_checked_for_both_decisions(self):
        original = h.invoke
        reasons = {'tasks': 'Replay changed database', 'requests': 'Human request status mismatch',
                   'events': 'Terminal trace order mismatch', 'artifact': 'Artifact or write count mismatch',
                   'writes': 'Artifact or write count mismatch'}
        for decision in ('approve', 'reject'):
            for obj, reason in reasons.items():
                with self.subTest(decision=decision, evidence=obj), h.retained_evidence() as d:
                    applied = []
                    def corrupt(directory, label, *args, **kwargs):
                        result = original(directory, label, *args, **kwargs)
                        if label == 'replay':
                            if obj in ('tasks', 'requests'):
                                with h.closing(sqlite3.connect(directory/'runs.sqlite3')) as c:
                                    c.execute("UPDATE task_runs SET error='injected' WHERE kind='root'" if obj == 'tasks'
                                              else "UPDATE human_requests SET status='waiting' WHERE kind='approve'")
                                    c.commit()
                            elif obj == 'events':
                                path = next((directory/'traces').glob('*.md'))
                                with path.open('a', encoding='utf-8') as out:
                                    out.write('\n```json\n'+json.dumps(dict(kind='injected', role='orchestrator',task_id='wrong'))+'\n```\n')
                            elif obj == 'artifact': (directory/'protected.txt').write_text('corrupted', encoding='utf-8')
                            else: (directory/'protected.writes').write_text('executed\nexecuted\n', encoding='utf-8')
                            applied.append(obj)
                        return result
                    with patch.object(h, 'invoke', corrupt), self.assertRaisesRegex(RuntimeError, reason):
                        h.task_case(d/'case', decision, False)
                    self.assertEqual(applied, [obj])

    def test_output_before_timeout_is_retained(self):
        with h.retained_evidence() as d:
            command = [sys.executable, '-u', '-c',
                       'import time,sys;print("BEFORE_TIMEOUT",flush=True);print("ERR_TIMEOUT",file=sys.stderr,flush=True);time.sleep(5)']
            with self.assertRaises(subprocess.TimeoutExpired):
                h.run_command(d, 'timeout', command, timeout=0.5)
            self.assertIn('BEFORE_TIMEOUT', (d/'timeout.log').read_text(encoding='utf-8').splitlines())
            self.assertIn('ERR_TIMEOUT', (d/'timeout.log').read_text(encoding='utf-8').splitlines())
            self.assertEqual((d/'timeout.exit').read_text(encoding='utf-8'), 'TIMEOUT')
            self.assertEqual(json.loads((d/'timeout.result.json').read_text(encoding='utf-8')), {'status':'timeout','returncode':None})
            self.assertEqual(json.loads((d/'timeout.command.json').read_text(encoding='utf-8'))['argv'], command)

    def test_unittest_failure_keeps_report_and_original_exception(self):
        import test_phase4_cli as test_module
        saved = []
        def broken(output):
            output.mkdir(); saved.append(output)
            (output/'report.json').write_text('{"status":"failed"}', encoding='utf-8')
            (output/'runs.sqlite3').write_bytes(b'preserved evidence')
            raise RuntimeError('original injected exception')
        stderr = io.StringIO()
        with patch.object(test_module, 'run_suite', broken), redirect_stderr(stderr):
            result = unittest.TestResult()
            test_module.Phase4CLIRegression('test_real_cli_processes_route_delegate_pause_and_enforce_decisions').run(result)
        try:
            self.assertEqual(len(result.errors), 1)
            self.assertIn('original injected exception', result.errors[0][1])
            self.assertIn(str(saved[0].parent), stderr.getvalue())
            self.assertEqual(json.loads((saved[0]/'report.json').read_text(encoding='utf-8'))['status'], 'failed')
            self.assertEqual((saved[0]/'runs.sqlite3').read_bytes(), b'preserved evidence')
        except BaseException:
            if saved: print('Injected failure evidence retained: ' + str(saved[0].parent), file=sys.stderr)
            raise
        else:
            if saved: shutil.rmtree(saved[0].parent)  # This injected test's own evidence only.

    def test_report_write_error_does_not_replace_original_failure(self):
        with h.retained_evidence() as d:
            original = Path.write_text
            def denied(path, *args, **kwargs):
                if path.name == 'report.json': raise OSError('secondary report error')
                return original(path, *args, **kwargs)
            with patch.object(h, 'chat_case', side_effect=RuntimeError('original failure')), patch.object(Path,'write_text',denied):
                with self.assertRaisesRegex(RuntimeError, 'original failure') as caught:
                    h.run_suite(d/'suite')
                self.assertTrue(any('secondary report error' in note for note in caught.exception.__notes__))

    def test_sqlite_connections_close_even_on_query_error(self):
        original = sqlite3.connect
        opened = []
        class Tracked(sqlite3.Connection):
            closed = False
            fail = False
            def close(self):
                self.closed = True
                return super().close()
            def execute(self, *args, **kwargs):
                if self.fail: raise sqlite3.OperationalError('injected query error')
                return super().execute(*args, **kwargs)
        def connect(*args, **kwargs):
            c = original(*args, **kwargs, factory=Tracked);opened.append(c);return c
        with patch.object(h.sqlite3, 'connect', connect):
            h.snapshot(self.seed/'suite/approve', self.report['cases']['approve']['root'])
            with self.assertRaises(RuntimeError): h.waiting(self.seed/'suite/approve','clarify')
            Tracked.fail = True
            with self.assertRaises(sqlite3.OperationalError): h.waiting(self.seed/'suite/approve','clarify')
        self.assertTrue(opened and all(c.closed for c in opened))
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', ResourceWarning)
            opened.clear(); gc.collect()
        self.assertFalse([w for w in caught if issubclass(w.category,ResourceWarning)])

    def test_terminal_events_are_complete_and_consistent(self):
        cases = [('reject', f) for f in ('missing', 'duplicate', 'identity', 'task', 'order', 'failed', 'timed_out')]
        cases += [('approve', f) for f in ('failed', 'timed_out', 'rejected', 'extra_finished')]
        for decision, fault in cases:
            with self.subTest(decision=decision, fault=fault), h.retained_evidence() as d:
                directory, root = self.copied(d, decision)
                def edit(events):
                    if fault in ('failed', 'timed_out') or decision == 'approve':
                        kind = 'finished' if fault == 'extra_finished' else fault
                        events.append(dict(kind=kind, task_id=root, role='orchestrator'))
                    else:
                        item = next(e for e in events if e['kind'] == 'rejected')
                        if fault == 'missing': events.remove(item)
                        elif fault == 'duplicate': events.append(dict(item))
                        elif fault == 'identity': item['role'] = 'analyst'
                        elif fault == 'task': item['task_id'] = 'wrong-root'
                        elif fault == 'order': events.remove(item); events.insert(0, item)
                self.mutate_events(directory, root, edit)
                with self.assertRaisesRegex(RuntimeError, 'Terminal trace'):
                    h.validate_task(directory, root, decision)

    def test_unrelated_question_process_is_rejected(self):
        with h.retained_evidence() as d:
            driver = d / 'question.py'
            driver.write_text('import sys,runpy,json\nfrom pathlib import Path\nsys.path[:0]=' +
                repr([str(h.ROOT), str(h.ROOT / 'tests')]) + '\nns=runpy.run_path(' + repr(str(h.DRIVER)) +
                ',run_name="fixture")\nClient=ns["Client"]\nold=Client.complete\n'
                'def wrong(self,messages):\n'
                ' raw=old(self,messages)\n'
                ' if self.phase=="chat":return raw\n'
                ' action=json.loads(raw)\n'
                ' if action.get("action")=="clarify":\n'
                '  action["question"]="Unrelated question: choose a pizza topping."\n'
                '  (self.directory/"question-injected.json").write_text(json.dumps(action),encoding="utf-8")\n'
                ' return json.dumps(action)\n'
                'Client.complete=wrong\nraise SystemExit(ns["main"]())\n', encoding='utf-8')
            with patch.object(h, 'DRIVER', driver), self.assertRaisesRegex(RuntimeError, 'Clarification question'):
                h.run_suite(d / 'suite')
            directory = d / 'suite/approve'
            row = h.waiting(directory, 'clarify')
            self.assertEqual(json.loads(row['payload'])['question'], 'Unrelated question: choose a pizza topping.')
            self.assertTrue((directory / 'question-injected.json').exists())
            self.assertEqual(json.loads((d / 'suite/report.json').read_text(encoding='utf-8'))['status'], 'failed')
            self.assertEqual((directory / 'protected.txt').read_text(encoding='utf-8'), 'original')
            self.assertFalse((directory / 'protected.writes').exists())

    def test_shared_seed_lifecycle_retains_unexpected_failures(self):
        # A real suite invokes setUpClass, test, tearDownClass; expected injected
        # failures are inspected here and do not fail the outer regression.
        for mode in ('error', 'assertion', 'success'):
            with self.subTest(mode=mode):
                class Probe(Phase4AuditRegression):
                    def probe(self):
                        if mode == 'error':
                            with patch.object(h, 'snapshot', side_effect=RuntimeError('unexpected snapshot failure')):
                                self.test_sqlite_connections_close_even_on_query_error()
                        elif mode == 'assertion':
                            self.fail('unexpected assertion failure')
                        else:
                            h.snapshot(self.seed/'suite/approve', self.report['cases']['approve']['root'])
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    result = unittest.TestResult()
                    unittest.TestSuite([Probe('probe')]).run(result)
                try:
                    if mode == 'success':
                        self.assertTrue(result.wasSuccessful())
                        self.assertFalse(Probe.seed.exists())
                    else:
                        failures = result.errors if mode == 'error' else result.failures
                        self.assertEqual(len(failures), 1)
                        self.assertIn('unexpected ' + ('snapshot' if mode == 'error' else 'assertion') + ' failure', failures[0][1])
                        self.assertEqual(len(result.errors) + len(result.failures), 1)
                        self.assertIn(str(Probe.seed), stderr.getvalue())
                        self.assertEqual(json.loads((Probe.seed/'suite/report.json').read_text(encoding='utf-8'))['status'], 'passed')
                        state = h.snapshot(Probe.seed/'suite/approve', Probe.report['cases']['approve']['root'])
                        self.assertTrue(state['tasks'] and state['events'] and state['requests'])
                except BaseException:
                    print('Lifecycle evidence: ' + str(Probe.seed), file=sys.stderr)
                    raise
                else:
                    if Probe.seed.exists(): shutil.rmtree(Probe.seed)

    def test_clarification_checkpoint_and_resumed_question_match(self):
        from multiagent.human import digest
        for fault in ('checkpoint', 'question', 'answer', 'request_id'):
            with self.subTest(fault=fault), h.retained_evidence() as d:
                directory, root = self.copied(d)
                if fault == 'checkpoint':
                    with h.closing(sqlite3.connect(directory/'runs.sqlite3')) as c:
                        value = json.loads(c.execute("SELECT checkpoint FROM human_requests WHERE kind='clarify'").fetchone()[0])
                        value['frames'][-1]['pending']['question'] = 'wrong'
                        c.execute("UPDATE human_requests SET checkpoint=?,checkpoint_digest=? WHERE kind='clarify'",
                                  (json.dumps(value), digest(value))); c.commit()
                else:
                    path = directory/'answer-requests.jsonl'
                    rows = h.read_jsonl(path); context = json.loads(rows[0][1]['content'])
                    if fault == 'request_id':
                        next(x for x in context['history'] if 'human_clarification' in x)['request_id'] = 'wrong'
                    else: context['human_answers'][0][fault] = 'wrong'
                    rows[0][1]['content'] = json.dumps(context)
                    path.write_text('\n'.join(json.dumps(x) for x in rows), encoding='utf-8')
                with self.assertRaisesRegex(RuntimeError, 'Clarification question'):
                    h.validate_task(directory, root, 'approve')
