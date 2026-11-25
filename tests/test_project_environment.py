"""Same tests run on macOS and native Windows; only Python 3.14.7 is supported."""
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1]


class ProjectEnvironmentTests(unittest.TestCase):
    def test_project_pin_lock_and_interpreter_agree(self):
        pin = (ROOT / '.python-version').read_text(encoding='utf-8').strip()
        project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
        lock = tomllib.loads((ROOT / 'uv.lock').read_text(encoding='utf-8'))
        self.assertEqual(pin, '3.14.7')
        self.assertEqual(sys.version_info[:3], tuple(map(int, pin.split('.'))))
        self.assertEqual(project['project']['requires-python'], '==' + pin)
        self.assertEqual(lock['requires-python'], '==' + pin)

    def test_real_process_lock_blocks_then_releases_on_unicode_path(self):
        # A child interpreter tests OS locking, not a mock of fcntl/msvcrt.
        worker = '''
import sys
from filelock import FileLock, Timeout
try:
    with FileLock(sys.argv[1], timeout=0.2):
        print('acquired')
except Timeout:
    print('blocked')
'''
        with tempfile.TemporaryDirectory(prefix='arin unicode ') as directory:
            path = Path(directory) / '中文 轨迹.lock'
            with FileLock(path, timeout=2):
                blocked = subprocess.run([sys.executable, '-B', '-c', worker, str(path)],
                                         capture_output=True, encoding='utf-8', timeout=10)
                self.assertEqual(blocked.returncode, 0, blocked.stderr)
                self.assertEqual(blocked.stdout.strip(), 'blocked')
            acquired = subprocess.run([sys.executable, '-B', '-c', worker, str(path)],
                                      capture_output=True, encoding='utf-8', timeout=10)
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            self.assertEqual(acquired.stdout.strip(), 'acquired')

    def test_process_exit_releases_native_lock(self):
        worker = '''
import sys
from filelock import FileLock
with FileLock(sys.argv[1], timeout=2):
    print('held', flush=True)
    sys.stdin.read()
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'trace.lock'
            process = subprocess.Popen([sys.executable, '-B', '-c', worker, str(path)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, encoding='utf-8')
            try:
                self.assertEqual(process.stdout.readline().strip(), 'held')
                process.kill()
                process.wait(timeout=10)
                with FileLock(path, timeout=2):
                    pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=10)

    def test_cli_loads_from_locked_environment(self):
        result = subprocess.run([sys.executable, '-B', '-m', 'multiagent', '--help'],
                                cwd=ROOT, capture_output=True, encoding='utf-8', timeout=10,
                                env={**os.environ, 'PYTHONIOENCODING': 'ascii'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--approve', result.stdout)
        self.assertIn('--answer', result.stdout)
        self.assertIn('human', result.stdout)
