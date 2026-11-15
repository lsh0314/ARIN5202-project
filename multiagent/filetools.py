"""Python executed *inside* a role's container by ExecutionSession.call_tool."""
from pathlib import PurePosixPath


TEXT_SUFFIXES = ('.py', '.md', '.txt', '.html', '.css', '.js', '.json', '.csv')

def tool_source(operation, path, content=None):
    if operation not in ('create', 'read', 'update', 'delete', 'test', 'run'):
        raise ValueError('Unknown workspace tool')
    if not isinstance(path, str) or not path or '\x00' in path:
        raise ValueError('Expected a relative file path')
    if PurePosixPath(path).suffix not in TEXT_SUFFIXES or '\\' in path:
        raise ValueError('Unsupported text path')
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError('Expected a relative path inside the workspace')
    if operation in ('test', 'run') and PurePosixPath(path).suffix != '.py':
        raise ValueError('Python tools require a .py file')
    if operation in ('create', 'update'):
        if not isinstance(content, str):
            raise ValueError('Expected UTF-8 text content')
    elif content is not None:
        raise ValueError('Only create and update accept content')
    return 'operation, filename, content = %r\n' % ((operation, path, content),) + _WORKER


_WORKER = """
import os
import sys
import tempfile
from pathlib import Path

root = Path('/workspace')
path = root / filename
for candidate in (path, *path.parents):
    if candidate == root:
        break
    if candidate.is_symlink():
        raise ValueError('Symlink paths are forbidden')
if operation in ('create', 'update') and path.suffix == '.py':
    # Validate with the real Docker interpreter before touching the old file.
    # Compiling never executes code and is not a successful test record.
    compile(content, filename, 'exec', dont_inherit=True)
if operation == 'create':
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as output:
        try:
            output.write(content)
            output.flush()
        except BaseException:
            path.unlink()
            raise
elif not path.is_file():
    raise FileNotFoundError(filename)
elif operation == 'read':
    sys.stdout.write(path.read_text(encoding='utf-8'))
elif operation == 'update':
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
    try:
        tmp.write_text(content, encoding='utf-8')
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
elif operation == 'delete':
    path.unlink()
else:
    # Explicit test scripts run assertions/unittest.main() and signal failure by exit code.
    os.execv(sys.executable, [sys.executable, '-B', str(path)])
"""
