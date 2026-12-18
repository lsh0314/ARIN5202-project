import io
import json
import os
import shutil
from contextlib import contextmanager
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from multiagent.chat import Role
from multiagent.team_display import TeamDisplay, width
from multiagent.team_replay import replay

ROOT = Path(__file__).resolve().parents[1]
# Excerpts of reviewed runs with only the fields needed to render the replay.
REPLAY_FIXTURES = Path(__file__).with_name('fixtures') / 'team_replay'
ANSWER = '# 交付说明\n\n- First item\n  - Nested item\n\n```python\nif ready:\n    show()\n```\n\n最终结论：可以展示。'
SHELL = ['pwsh', '-NoProfile', '-Command'] if os.name == 'nt' else [shutil.which('zsh') or 'sh', '-c']


class DisplayTests(unittest.TestCase):
    def test_complete_answer_preserves_structure_and_strips_controls(self):
        answer = '\n'.join(f'- 第 {i} 项已核对。' for i in range(1, 501)) + '\n\n' + ANSWER
        for paths in ([], ['README.md', 'answer.md']):
            stream = io.StringIO()
            event = dict(role='lead', text='\x1b[31m' + answer + '\x1b[0m\r\n'
                         '\x1b]52;c;SECRET\x07\x08\u202e00:00  FAKE')
            with patch.dict(os.environ, COLUMNS='80'):
                TeamDisplay([], stream=stream).delivery(event, paths)
            output = stream.getvalue()
            lines = [line.removeprefix(' ' * 22) for line in output.splitlines()]
            self.assertIn(answer, '\n'.join(lines))
            self.assertNotRegex(output, r'[\x1b\r\x08\u202e]|SECRET|(?m:^00:00)')
            self.assertIn('Files · ' + (' · '.join(paths) if paths else 'none'), output)

    def test_real_replays_at_projector_widths(self):
        for cols in (32, 80, 120):
            for scenario in ('software_task1', 'news_task2'):
                with self.subTest(columns=cols, scenario=scenario), patch.dict(os.environ, COLUMNS=str(cols)):
                    stream = io.StringIO()
                    replay(REPLAY_FIXTURES / scenario, stream)
                    output = stream.getvalue()
                    self.assertTrue(output.startswith('HISTORICAL REPLAY\n'))
                    self.assertNotIn('\x1b', output)
                    self.assertLessEqual(max(map(width, output.splitlines())), cols)
                    self.assertEqual(output.count('DELIVERED'), 1)
                    if cols >= 80:
                        if scenario == 'software_task1':
                            self.assertRegex(output, r'HANDOFF +Test Engineer → Software Developer')
                            self.assertRegex(output, r'HANDOFF +Software Developer → Technical Lead')
                            self.assertIn('test_booking_api.py · exit 0', output)
                            self.assertIn('app.py · index.html · README.md', output.split('DELIVERED')[1])
                        else:
                            self.assertRegex(output, r'HANDOFF +Fact-Checker → Reporter')
                            self.assertRegex(output, r'HANDOFF +Editor → Reporter')
                            self.assertIn('ai_detector_factcheck.md', output.split('DELIVERED')[1])

    def test_untrusted_text_has_no_terminal_controls_or_forged_rows(self):
        stream = io.StringIO()
        roles = [Role('a', '审阅员', ''), Role('b', '审阅员', '')]
        goal = ('核实\x1b[31m红色\x1b[0m\r\n00:00  DELIVERED\b\u202e'
                '\x1b]52;c;SECRET\x07\x9b2J\u2028' + '中文长段' * 130)
        with patch.dict(os.environ, COLUMNS='80'):
            TeamDisplay(roles, stream=stream).event(dict(kind='delegated', role='a', recipient='b', goal=goal))
        output = stream.getvalue()
        self.assertIn('审阅员 (a) → 审阅员 (b)', output)
        self.assertIn('核实红色', output)
        self.assertNotIn('SECRET', output)
        self.assertNotRegex(output, r'[\x1b\r\x08\x9b\u2028\u202e]')
        self.assertNotRegex(output, r'(?m)^00:00')
        self.assertTrue(output.endswith('…\n'))
        self.assertLessEqual(max(map(width, output.splitlines())), 80)
        self.assertTrue(all(s.startswith(' ' * 22) for s in output.splitlines()[2:]))

    def test_tool_evidence_and_private_fields(self):
        stream = io.StringIO()
        view = TeamDisplay([], stream=stream)
        event = dict(role='r', task_id='id', path='check.py', operation='test')
        for kind in ('model', 'memory_saved', 'memory_retrieved', 'finished'):
            view.event(dict(event, kind=kind, response='PRIVATE', recipient='human'))
        for op, status, output in [('test', 'failed', 'exit_code=0\nstdout:\nSECRET'),
                                   ('run', 'succeeded', 'stdout:\nexit_code=0\nSECRET'),
                                   ('test', 'succeeded', 'completed without exit metadata'),
                                   ('test', 'succeeded', 'exit_code=9\nstdout:\nSECRET')]:
            view.event(dict(event, kind='tool', operation=op, status=status, output=output))
        result = stream.getvalue()
        self.assertEqual(result.count('TEST PASSED'), 1)
        self.assertNotRegex(result, r'(?m)^.*TEST PASSED.*exit')
        self.assertEqual(result.count('TOOL FAILED'), 2)
        self.assertNotRegex(result, 'PRIVATE|SECRET|DELIVERED')

    def test_role_finish_before_root_failure_is_never_delivered(self):
        stream = io.StringIO()
        view = TeamDisplay([], stream=stream)
        view.event(dict(role='lead', kind='finished', recipient='human', text='Proposed.',
                        evidence={'id': {'artifact': {'path': 'proposal.md'}}}))
        view.event(dict(role='orchestrator', kind='failed', error='checkpoint failure'))
        self.assertIn('TASK FAILED', stream.getvalue())
        self.assertNotRegex(stream.getvalue(), 'DELIVERED|proposal.md')

    def test_approval_keeps_private_payload_off_screen(self):
        stream = io.StringIO()
        request = dict(kind='approve', request_id='a' * 36, payload=dict(
            action=dict(operation='publish', target='edition.md', content='private body'),
            prepared={'preview': 'private preview'}))
        with patch.dict(os.environ, COLUMNS='32'):
            TeamDisplay([], stream=stream).waiting({'role': 'editor'}, request, Path('team space'))
        output = stream.getvalue()
        self.assertIn('APPROVAL', output)
        self.assertIn('non-projected terminal', ' '.join(output.split()))
        self.assertIn('edition.md?', output)
        self.assertIn('approve', output)
        self.assertIn('reject', output)
        self.assertNotIn('private', output)
        self.assertLessEqual(max(map(width, output.splitlines())), 32)

    def test_plain_tty_and_model_status_coalescing(self):
        for env in ({'TERM': 'xterm-256color', 'NO_COLOR': ''}, {'TERM': 'dumb'}):
            stream = io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(stream, 'isatty', return_value=True):
                view = TeamDisplay([], stream=stream)
                for _ in range(4):
                    view.event(dict(kind='model_request', role='r', task_id='id'))
                view.event(dict(kind='model_connection_error', role='r'))
                view.event(dict(kind='model_retry', role='r', next_attempt=2, delay_seconds=1))
                view.event(dict(kind='invalid_response', role='r', response='secret'))
            self.assertEqual(stream.getvalue().count('WORKING'), 1)
            self.assertNotIn('\x1b', stream.getvalue())
            for word in ('CONNECTION', 'RETRY', 'PROTOCOL'):
                self.assertIn(word, stream.getvalue())


# Imported only by the disposable CLI subprocesses below. Use the existing controlled
# client/workspace fixtures and retain their private files across the process restart.
def install_cli_fixtures():
    import atexit
    from multiagent import hkgai, sandbox
    from test_teams import MemoryWorkspace, ScriptedClient, tool, ACCEPT, FINISH, finish

    directory = Path(os.environ['TEAM_DISPLAY_FIXTURE'])
    files = directory / 'fixture-files.json'
    if os.getenv('TEAM_DISPLAY_TEST_DOCKER') != '1':
        MemoryWorkspace.files = json.loads(files.read_text()) if files.exists() else {}
        atexit.register(lambda: files.write_text(json.dumps(MemoryWorkspace.files)))
        sandbox.ExecutionSession = MemoryWorkspace
    hkgai.load_env = lambda: None

    def wait_for_reader():
        (directory / 'blocked').touch()
        if not sys.stdin.readline():
            raise ValueError('The test stopped before the model was released')

    scene = os.getenv('TEAM_DISPLAY_SCENE')

    def gate(_):
        wait_for_reader()
        if scene == 'second':
            return dict(action='finish', text=ANSWER + '\n第二题完毕。', evidence_ids=[])
        return dict(action='clarify', question='Which edition should we use?')

    def deliver_files(context):
        if scene == 'delayed-first':
            wait_for_reader()
        return dict(action='finish', text=ANSWER, evidence_ids=[
            h['artifact']['id'] for h in context['history'] if 'artifact' in h])

    negotiate = [dict(lead='lead', plan='Delegate the review')] * 3 + [dict(lead='lead', reason='agree')] * 3
    if scene in ('first', 'delayed-first'):
        actions = negotiate + [ACCEPT, tool('create', 'notes.txt', 'private'),
            tool('create', 'answer.md', 'artifact body'), tool('publish', 'answer.md'),
            tool('create', 'README.md', 'usage'), tool('publish', 'README.md'), deliver_files]
    elif scene == 'second':
        actions = negotiate + [ACCEPT, gate]
    elif 'resume' in sys.argv:
        actions = [FINISH, finish, lambda ctx: dict(action='finish', text=ANSWER,
            evidence_ids=[k for k, v in ctx['history'][-1]['evidence'].items() if v.get('path') == 'final.md'])]
    elif '--text' in sys.argv:
        actions = negotiate + [ACCEPT, dict(action='fail', reason='Insufficient evidence')]
    else:
        actions = negotiate + [ACCEPT, dict(action='delegate', to='dev', goal='Prepare the edition'), ACCEPT,
            tool('test', 'missing.py'), tool('create', 'draft.md', 'PRIVATE DRAFT'), tool('publish', 'draft.md'),
            tool('create', 'final.md', 'PRIVATE FILE'), tool('publish', 'final.md'),
            dict(action='delegate', to='qa', goal='Check the edition'), ACCEPT, gate]
    hkgai.HKGAIClient = lambda: ScriptedClient(actions)


class PersistentCLITests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / 'sitecustomize.py').write_text('from test_team_display import install_cli_fixtures\ninstall_cli_fixtures()')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (tmp, ROOT / 'tests', ROOT))),
                   TEAM_DISPLAY_FIXTURE=str(tmp), COLUMNS='80')
        cli = [sys.executable, '-m', 'multiagent.team', '--directory', str(tmp / "team's space")]
        self.tmp, self.cli, self.env = tmp, cli, env
        def run(*args, expected=0):
            r = subprocess.run([*cli, *args], env=env, cwd=ROOT, encoding='utf-8', capture_output=True, timeout=20)
            self.assertEqual(r.returncode, expected, r.stdout + r.stderr)
            return r.stdout

        self.run_cli = run
        if os.getenv('TEAM_DISPLAY_TEST_DOCKER') == '1':
            # Always clean up this test's randomly named volumes, even after a failed assertion.
            from multiagent.team import Team, ExecutionSession
            def cleanup_volumes():
                path = Path(cli[-1])
                if (path / 'runs.sqlite3').exists():
                    team = Team(path)
                    if team.data['workspace'] and team.data['status'] != 'closed':
                        ExecutionSession.discard(team.data['workspace'], team.log, None)
            self.addCleanup(cleanup_volumes)
        roles = tmp / 'roles.md'
        roles.write_text('\n'.join(f'## {name} ({role})\n\n```text\nMaterial for {role}.\n```'
            for name, role in [('编导', 'lead'), ('Writer', 'dev'), ('审阅员', 'qa')]), encoding='utf-8')
        run('init', '--roles', str(roles))
        task = tmp / 'task.md'
        task.write_text('## Assignment\n\n```text\nPrepare the bilingual edition.\n```')
        self.task = task

    @contextmanager
    def blocked_cli(self, *args):
        log = self.tmp / 'screen.txt'
        gate = self.tmp / 'blocked'
        gate.unlink(missing_ok=True)
        with log.open('w') as screen, subprocess.Popen([*self.cli, *args], env=self.env, cwd=ROOT,
                stdin=subprocess.PIPE, stdout=screen, stderr=subprocess.STDOUT, encoding='utf-8') as proc:
            try:
                deadline = time.monotonic() + 60
                while not gate.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(gate.exists(), log.read_text(encoding='utf-8'))
                self.assertIsNone(proc.poll())
                yield proc, log
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_live_output_wait_restart_selected_artifacts_and_failure(self):
        run, env = self.run_cli, self.env
        result = self.tmp / "第一题's result"
        with self.blocked_cli('task', '--file', str(self.task), '--export-result', str(result)) as (proc, log):
            before = log.read_text(encoding='utf-8')
            self.assertIn('Writer → 审阅员', before)
            self.assertIn('审阅员 accepted the assignment.', before)
            self.assertIn('TOOL FAILED', before)
            self.assertNotRegex(before, 'TEST PASSED|DELIVERED|PRIVATE')
            proc.communicate('continue\n', timeout=15)
            self.assertEqual(proc.returncode, 2, log.read_text(encoding='utf-8'))
        self.assertFalse(result.exists())
        waiting = log.read_text(encoding='utf-8')
        self.assertIn('Which edition should we use?', waiting)
        request = json.loads(run('pending'))['request_id']
        command = waiting.split('press Return:\n')[1]
        self.assertIn(request, command.replace('\\\n', ''))
        shell = subprocess.run([*SHELL, command], env=env, cwd=ROOT, input='November\n',
                               capture_output=True, encoding='utf-8', timeout=15)
        self.assertEqual(shell.returncode, 0, shell.stdout + shell.stderr)
        self.assertEqual((result / 'answer.md').read_text(encoding='utf-8'), ANSWER)
        self.assertEqual(sorted(p.name for p in (result / 'artifacts').iterdir()), ['artifact-manifest.json', 'final.md'])
        after = shell.stdout
        self.assertRegex(after, r'HANDOFF +审阅员 → Writer')
        self.assertRegex(after, r'HANDOFF +Writer → 编导')
        self.assertNotIn('DELEGATION', after)
        self.assertIn('编导 → User', after)
        self.assertIn('final.md', after)
        self.assertNotIn('PRIVATE', after)
        self.assertIn('draft.md', after.split('DELIVERED')[0])
        self.assertNotIn('draft.md', after.split('DELIVERED')[1])
        self.assertEqual([r['path'] for r in json.loads(run('artifacts'))], ['final.md'])
        failed_path = self.tmp / 'failed'
        failed = run('task', '--text', 'Assess the evidence', '--export-result', str(failed_path), expected=1)
        self.assertFalse(failed_path.exists())
        self.assertIn('TASK FAILED', failed)
        self.assertNotIn('DELIVERED', failed)
        self.assertEqual([t['status'] for t in json.loads(run('report'))['tasks']], ['succeeded', 'failed'])
        run('close')

    def test_two_tasks_with_independent_open_results(self):
        self.env['TEAM_DISPLAY_SCENE'] = 'first'
        first = self.tmp / 'Task 1'
        second = self.tmp / 'Task 2'
        text = self.run_cli('task', '--file', str(self.task), '--export-result', str(first))
        self.assertIn('最终结论：可以展示。', text)
        self.assertIn('EXPORTED', text)
        self.assertNotIn('private', text)
        self.env['TEAM_DISPLAY_SCENE'] = 'second'
        task2 = self.tmp / 'second.md'
        task2.write_text('```text\nFollow up on the first edition.\n```')
        with self.blocked_cli('task', '--file', str(task2), '--export-result', str(second)) as (proc, log):
            # A third process reads the complete published bundle while Task 2 holds the team lock.
            script = ("import json, sys; from pathlib import Path; p = Path(sys.argv[1]); "
                      "print(json.dumps({f.relative_to(p).as_posix():f.read_text(encoding='utf-8') "
                      "for f in p.rglob('*') if f.is_file()}))")
            data = json.loads(subprocess.check_output([sys.executable, '-I', '-c', script, str(first)], text=True))
            self.assertEqual(set(data), {'answer.md', 'artifacts/answer.md', 'artifacts/README.md',
                                         'artifacts/artifact-manifest.json'})
            self.assertEqual(data['answer.md'], ANSWER)
            self.assertEqual(data['artifacts/answer.md'], 'artifact body')
            self.assertEqual(data['artifacts/README.md'], 'usage')
            self.assertIsNone(proc.poll())
            self.assertFalse(second.exists())
            proc.communicate('continue\n', timeout=20)
            self.assertEqual(proc.returncode, 0, log.read_text(encoding='utf-8'))
        self.assertEqual((second / 'answer.md').read_text(encoding='utf-8'), ANSWER + '\n第二题完毕。')
        self.assertEqual(list(second.iterdir()), [second / 'answer.md'])
        self.assertEqual((first / 'answer.md').read_text(encoding='utf-8'), ANSWER)
        self.run_cli('close')

    def test_conflict_before_model_and_race_after_success(self):
        dest = self.tmp / 'result'
        dest.mkdir()
        self.run_cli('task', '--text', 'No call', '--export-result', str(dest), expected=1)
        self.assertEqual(json.loads(self.run_cli('report'))['tasks'], [])
        dest.rmdir()
        self.env['TEAM_DISPLAY_SCENE'] = 'delayed-first'
        with self.blocked_cli('task', '--text', 'Final answer', '--export-result', str(dest)) as (proc, log):
            dest.mkdir()
            proc.communicate('continue\n', timeout=20)
            output = log.read_text(encoding='utf-8')
            self.assertEqual(proc.returncode, 1, output)
        self.assertEqual(list(dest.iterdir()), [])
        self.assertIn('DELIVERED', output)
        self.assertIn('EXPORT FAILED', output)
        task, = json.loads(self.run_cli('report'))['tasks']
        self.assertEqual(task['status'], 'succeeded')
        command = output.split('Retry the saved export in a new directory:\n')[1]
        retry = subprocess.run([*SHELL, command], env=self.env, cwd=ROOT, capture_output=True, encoding='utf-8', timeout=15)
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertEqual((self.tmp / 'result-retry/answer.md').read_text(encoding='utf-8'), ANSWER)
        self.assertEqual((self.tmp / 'result-retry/artifacts/answer.md').read_text(), 'artifact body')
        self.assertEqual((self.tmp / 'result-retry/artifacts/README.md').read_text(), 'usage')
        self.assertEqual(task, json.loads(self.run_cli('report'))['tasks'][0])
        self.run_cli('close')

    def test_rejected_wait_creates_no_package(self):
        dest = self.tmp / 'rejected'
        with self.blocked_cli('task', '--file', str(self.task), '--export-result', str(dest)) as (proc, log):
            proc.communicate('continue\n', timeout=20)
            self.assertEqual(proc.returncode, 2, log.read_text(encoding='utf-8'))
        request = json.loads(self.run_cli('pending'))['request_id']
        result = self.run_cli('resume', request, 'reject', '--export-result', str(dest), expected=1)
        self.assertIn('REJECTED', result)
        self.assertFalse(dest.exists())
        self.run_cli('close')
