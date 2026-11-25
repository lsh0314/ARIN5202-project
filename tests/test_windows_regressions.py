"""Regressions for the first native Windows CI run; also reproducible on macOS."""
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch


class WindowsRegressions(unittest.TestCase):
    def test_adapter_fixture_preserves_system_environment(self):
        from test_hkgai import AdapterTests
        with patch.dict(os.environ, {'SystemRoot': 'system-root-sentinel',
                                     'HKGAI_MODEL': 'unwanted-user-model'}):
            case = AdapterTests('test_request_contract')
            try:
                case.setUp()
                self.assertEqual(os.environ.get('SystemRoot'), 'system-root-sentinel')
                self.assertNotIn('HKGAI_MODEL', os.environ)
            finally:
                case.doCleanups()

    def test_migration_fixture_closes_all_connections_before_cleanup(self):
        from test_human import HumanTests
        opened = []
        connect = sqlite3.connect
        def tracked(*args, **kwargs):
            connection = connect(*args, **kwargs)
            opened.append(connection)  # Prevent GC from hiding an unclosed connection.
            return connection
        try:
            with patch('sqlite3.connect', side_effect=tracked):
                result = unittest.TestResult()
                HumanTests('test_legacy_migration_preserves_tree_and_foreign_keys').run(result)
            self.assertTrue(result.wasSuccessful(), result.errors)
            self.assertTrue(opened)
            for connection in opened:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute('SELECT 1')
        finally:
            for connection in opened:
                connection.close()

    def test_direct_task_entry_with_cp1252_output_keeps_trace_and_result(self):
        env = dict(os.environ, PYTHONIOENCODING='cp1252')
        result = subprocess.run([sys.executable, '-B', '-X', 'warn_default_encoding',
                                 '-W', 'error::EncodingWarning', '-m', 'unittest', 'discover',
                                 '-s', 'tests', '-p', 'test_reaudit.py'],
                                env=env, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.assertRegex(result.stdout.decode('utf-8'), r'Collaboration trace: .*轨迹-')
