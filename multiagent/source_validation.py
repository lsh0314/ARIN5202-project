"""Decode explicit source lines and compile without executing model code."""
import ast


class PythonSourceError(ValueError):
    pass


def tool_content(action):
    if 'lines' not in action:
        return action['content']
    lines = action['lines']
    if (action['operation'] not in ('create', 'update') or not isinstance(lines, list)
            or len(lines) > 24001 or any(not isinstance(line, str) or '\n' in line or '\r' in line for line in lines)):
        raise ValueError('lines must be an array of individual text lines for create/update')
    content = '\n'.join(lines)
    if len(content) > 24000:
        raise ValueError('Joined lines exceed 24000 characters')
    return content


def check_python(content, path):
    try:
        # Host is 3.14; reject syntax newer than the Docker worker's Python 3.12.
        tree = ast.parse(content, filename=path, mode='exec', feature_version=(3, 12))
        compile(tree, path, 'exec', dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        raise PythonSourceError('Python source rejected before writing: %s; line=%s column=%s; %s' % (
            path, getattr(exc, 'lineno', None), getattr(exc, 'offset', None),
            getattr(exc, 'msg', str(exc)))) from None
