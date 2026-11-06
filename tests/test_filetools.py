import unittest
from unittest.mock import patch
from multiagent.sandbox import ExecutionSession


class FileToolContractTests(unittest.TestCase):
    def test_invalid_requests_never_start_docker(self):
        session = ExecutionSession()
        with patch.object(session, '_docker') as docker:
            for args in [(None, 'read', 'x'), ('analyst', 'read', '/etc/passwd'),
                         ('analyst', 'read', 'a/../b'), ('reviewer', 'create', 'x'),
                         ('analyst', 'run', 'x.txt'), ('analyst', 'shell', 'x')]:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    session.call_tool(*args)
            docker.assert_not_called()
