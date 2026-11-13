import tempfile
import unittest
from pathlib import Path

from scripts.verify_phase4_a import run_suite, retained_evidence


class Phase4CLIRegression(unittest.TestCase):
    def test_real_cli_processes_route_delegate_pause_and_enforce_decisions(self):
        with retained_evidence() as directory:
            output = Path(directory) / 'acceptance'
            report = run_suite(output)
            self.assertEqual(report['status'], 'passed')
            self.assertEqual(report['cases']['approve']['writes'], 1)
            self.assertEqual(report['cases']['reject']['writes'], 0)
            self.assertNotEqual(report['cases']['approve']['root'], report['cases']['reject']['root'])
            # Existing evidence must never be overwritten by a rerun.
            saved = (output / 'report.json').read_bytes()
            with self.assertRaises(FileExistsError):
                run_suite(output)
            self.assertEqual((output / 'report.json').read_bytes(), saved)
