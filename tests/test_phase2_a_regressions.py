import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from multiagent.__main__ import main, run_task
from multiagent.chat import TaskResult, Turn
from multiagent.hkgai import load_env
from multiagent.runlog import SQLiteRunLog
from scripts.verify_delegation import check_fixture_summary, validate


class AcceptanceTests(unittest.TestCase):
    def traces(self):
        # Synthetic protocol fixtures keep regressions independent of local runs.
        evidence = {'fixture-run': {
            'owner': 'reviewer', 'operation': 'run', 'path': 'calc.py',
            'stdout': 'total = 45\naverage = 15\n',
        }}
        data = [
            {'kind': 'model', 'role': 'analyst', 'response': {'plan': '汇总数据'}},
            {'kind': 'model', 'role': 'reviewer', 'response': {'plan': '计算并复核'}},
            {'kind': 'accepted', 'role': 'analyst'},
            {'kind': 'accepted', 'role': 'reviewer'},
            {'kind': 'delegated', 'role': 'analyst', 'recipient': 'reviewer'},
            {'kind': 'tool', 'role': 'reviewer', 'operation': 'run',
             'status': 'succeeded', 'result_id': 'fixture-run'},
            {'kind': 'delivered', 'role': 'reviewer', 'recipient': 'analyst',
             'evidence': evidence},
            {'kind': 'finished', 'role': 'analyst', 'recipient': 'human',
             'text': '合计45人，平均15人，声称48人错误。', 'evidence': evidence},
        ]
        text = [
            {'kind': 'model', 'role': 'analyst', 'response': {'plan': '比较文字观点'}},
            {'kind': 'model', 'role': 'reviewer', 'response': {'plan': '独立复核论证'}},
            {'kind': 'accepted', 'role': 'analyst'},
            {'kind': 'finished', 'role': 'analyst', 'recipient': 'human',
             'text': '文字比较结果', 'evidence': {}},
        ]
        return data, text

    def test_fixed_correct_examples_pass(self):
        validate(*self.traces())

    def test_incorrect_summaries_fail(self):
        for summary in ('合计15人，平均45人，原声称48人正确',
                        '合计45人，平均15人，声称合计48人正确。',
                        '合计145人，平均15人，声称48人错误。',
                        '合计45人，平均15人。',
                        '合计45人，平均15人，声称48人错误。合计15人。'):
            with self.subTest(summary=summary):
                data, text = self.traces()
                next(e for e in data if e['kind'] == 'finished' and e['recipient'] == 'human')['text'] = summary
                with self.assertRaises(AssertionError):
                    validate(data, text)

    def test_correct_equations_and_decimal_values(self):
        for summary in ('正确合计为12+18+15=45人，平均每班人数为45÷3=15人，声称48人错误。',
                        '合计45.0人，平均15.00人，声称合计48人不正确。'):
            with self.subTest(summary=summary):
                check_fixture_summary(summary)

    def test_wrong_labelled_tool_output_fails(self):
        data, text = self.traces()
        delivery = next(e for e in data if e['kind'] == 'delivered')
        for value in delivery['evidence'].values():
            value['stdout'] = 'total = 15\naverage = 45\n'
        with self.assertRaises(AssertionError):
            validate(data, text)

    def test_negated_or_qualified_judgements_require_review(self):
        for judgement in ('声称48人并非错误', '声称48人没有错误',
                          '声称48人不是不正确', '声称48人不算错误',
                          '声称48人可能错误', '声称48人错误的判断并不成立',
                          '合计48人的说法并非不成立',
                          '声称48人错误；声称48人没有错误'):
            with self.subTest(judgement=judgement):
                data, text = self.traces()
                final = next(e for e in data if e['kind'] == 'finished' and e['recipient'] == 'human')
                final['text'] = '合计45人，平均15人，' + judgement + '。'
                with self.assertRaisesRegex(AssertionError, 'human review required'):
                    validate(data, text)

    def test_explicit_direct_judgements_pass(self):
        for judgement in ('声称48人错误', '原声称48人不正确',
                          '声称“合计48人”不正确', '合计48人的说法均不成立',
                          '声称48人的说法是不属实'):
            with self.subTest(judgement=judgement):
                check_fixture_summary('合计45人，平均15人，' + judgement + '。')


class TraceFailureTests(unittest.TestCase):
    def test_invalid_configuration_stops_cli_before_client_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / '.env'
            config.write_bytes(b'HKGAI_API_KEY=sensitive-value\xff')
            with patch('multiagent.__main__.load_env', side_effect=lambda: load_env(config)), \
                    patch('multiagent.__main__.HKGAIClient') as provider, \
                    redirect_stderr(io.StringIO()) as err, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--message', 'hello']), 1)
            provider.assert_not_called()
            self.assertIn('UTF-8', err.getvalue())
            self.assertNotIn('sensitive-value', err.getvalue())
            self.assertNotIn('Traceback', err.getvalue())


    def test_failed_task_retains_failure_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
            turn = Turn('root', (), 'task', 'failed', ())
            with patch('multiagent.__main__.SQLiteRunLog', return_value=log), \
                 patch('multiagent.__main__.Orchestrator') as factory, \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                factory.return_value.run.return_value = turn
                factory.return_value.events = [{'task_id': 'root'}]
                factory.return_value.save_trace.side_effect = OSError('disk full')
                self.assertEqual(run_task(object(), '目标'), 1)

    def test_save_failure_keeps_result_and_interactive_session(self):
        for interactive in (False, True):
            with self.subTest(interactive=interactive), tempfile.TemporaryDirectory() as directory:
                log = SQLiteRunLog(Path(directory) / 'runs.sqlite3')
                log.start('root', None, 'orchestrator')
                log.finish('root', 'succeeded')
                result = TaskResult('child', 'root', 'analyst', ('human',), 'task', 'succeeded', '最终答案仍可见')
                turn = Turn('root', ('analyst',), 'task', 'succeeded', (result,))
                out, err = io.StringIO(), io.StringIO()
                with patch('multiagent.__main__.SQLiteRunLog', return_value=log), \
                     patch('multiagent.__main__.' + ('HumanOrchestrator' if interactive else 'Orchestrator')) as factory, \
                     patch('multiagent.__main__.load_env'), \
                     patch('multiagent.__main__.HKGAIClient'), \
                     patch('builtins.input', side_effect=['/task 目标', '/help', '/quit']), \
                     redirect_stdout(out), redirect_stderr(err):
                    factory.return_value.run.return_value = turn
                    factory.return_value.events = [{'task_id': 'root'}]
                    factory.return_value.save_trace.side_effect = PermissionError('不可写')
                    code = main([]) if interactive else run_task(object(), '目标')
                self.assertEqual(code, 0)
                self.assertIn('最终答案仍可见', out.getvalue())
                self.assertIn('could not save trace', err.getvalue())
                self.assertNotIn('Collaboration trace:', out.getvalue())
                self.assertEqual(log.get('root').status, 'succeeded')
                if interactive:
                    self.assertEqual(out.getvalue().count('Commands:'), 2)


if __name__ == '__main__':
    unittest.main()
