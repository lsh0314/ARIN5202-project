"""Append-only audience view of persistent-team events. Never print raw event payloads."""
import os
import re
import shlex
import shutil
import sys
import unicodedata
from collections import Counter
from datetime import datetime


# Strip terminal strings (including OSC hyperlinks), CSI and short ESC sequences.
_ESCAPE = re.compile(
    r'(?:\x1b[\]P^_X]|[\x90\x98\x9d-\x9f]).*?(?:\x07|\x1b\\|\x9c|\Z)'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-~]', re.S)


def clean(value):
    value = _ESCAPE.sub('', str(value))
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in value).split())


def answer_markdown(text):
    """Keep Markdown whitespace and Unicode text, stripping terminal/bidi controls."""
    text = _ESCAPE.sub('', text).replace('\r\n', '\n').replace('\r', '\n')
    text = text.replace('\u2028', '\n').replace('\u2029', '\n')
    return ''.join(c for c in text if c in '\n\t' or (
        unicodedata.category(c) not in ('Cc', 'Cs') and
        c not in '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'))


def cells(char):
    if unicodedata.category(char) in ('Mn', 'Me'):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1


def width(text):
    return sum(map(cells, text))


def markdown_lines(text, columns):
    """Keep source whitespace, breaking at Latin words or individual wide cells."""
    for line in answer_markdown(text).split('\n'):
        row, used = '', 0
        for word in re.findall(r'[!-~]+|.', line.expandtabs(4)):
            if len(word) > 1 and len(word) <= columns and used + len(word) > columns:
                yield row
                row, used = '', 0
            for char in word:
                size = cells(char)
                if used and used + size > columns:
                    yield row
                    row, used = '', 0
                row += char
                used += size
        yield row


def wrap(text, columns, limit=None):
    """Wrap at words where possible, then at display cells for CJK and long paths."""
    lines, line, used = [], '', 0
    for word in text.split():
        # CJK runs have cell-level break opportunities even without spaces.
        if line and used + 1 + width(word) > columns and not any(cells(c) == 2 for c in word):
            lines.append(line)
            line, used = '', 0
        if line and used < columns:
            line += ' '
            used += 1
        for c in word:
            size = cells(c)
            if used and used + size > columns:
                lines.append(line)
                line, used = '', 0
            line += c
            used += size
    if line:
        lines.append(line)
    if limit and len(lines) > limit:
        lines = lines[:limit]
        last = lines[-1]
        while width(last) + 1 > columns:
            last = last[:-1]
        lines[-1] = last.rstrip() + '…'
    return lines


def supports_color(stream):
    if not stream.isatty() or 'NO_COLOR' in os.environ or os.getenv('TERM', 'dumb') == 'dumb':
        return False
    try:
        import curses
        curses.setupterm(fd=stream.fileno())
        return curses.tigetnum('colors') >= 8
    except (ImportError, OSError, ValueError):
        return False
    except curses.error:
        return False


def artifact_paths(event):
    return [value['artifact']['path'] for value in event.get('evidence', {}).values() if 'artifact' in value]


def event_time(event, historical=False):
    if event.get('recorded_at'):
        return datetime.fromisoformat(event['recorded_at']).astimezone().strftime('%H:%M')
    return '--:--' if historical else datetime.now().strftime('%H:%M')


def shell_word(word):
    if all(c.isprintable() for c in word):
        return shlex.quote(word)
    # zsh understands ANSI-C literals. Keep control bytes out of projected paths.
    return "$'" + ''.join(f'\\x{b:02x}' for b in os.fsencode(word)) + "'"


def powershell_word(word, columns):
    pieces = []
    piece = ''
    for char in word:
        escaped = char * 2 if char in "'‘’" else char
        if piece and width(piece + escaped) > columns - 4:
            pieces.append("'" + piece + "'")
            piece = ''
        piece += escaped
    pieces.append("'" + piece + "'")
    if len(pieces) == 1:
        return pieces[0]
    return '(\n' + ' +\n'.join(pieces) + '\n)'


class TeamDisplay:
    def __init__(self, roles, *, stream=None, historical=False, resume_goal=None):
        self.stream = sys.stdout if stream is None else stream
        self.color = supports_color(self.stream)
        self.historical = historical
        self.resume_goal = resume_goal
        names = {r.id: clean(r.name) or r.id for r in roles}
        counts = Counter(names.values())
        self.names = {key: name if counts[name] == 1 else f'{name} ({key})'
                      for key, name in names.items()}
        self.working = None
        if historical:
            self.write('HISTORICAL REPLAY')

    def write(self, text):
        print(text, file=self.stream, flush=True)

    def style(self, text, code):
        return f'\033[{code}m{text}\033[0m' if self.color else text

    def name(self, role):
        return self.names.get(role, {'human': 'User', 'orchestrator': 'Coordinator'}.get(role, clean(role)))

    @staticmethod
    def layout():
        columns = max(2, shutil.get_terminal_size().columns)
        # HH:MM, two spaces, a 14-cell label and a space before the body.
        return columns, 22 if columns >= 52 else min(2, columns - 2)

    def row(self, event, label, title, detail='', *, color=0, group=False,
            bold=False, limit=3, title_limit=None):
        columns, offset = self.layout()
        stamp = event_time(event, self.historical)
        inline = offset == 22
        indent = ' ' * offset
        space = columns - len(indent)
        titles = wrap(clean(title), space, title_limit)
        label_text = self.style(label, f'1;{color}' if color else '1')
        if group:
            self.write('')
        if inline:
            line = titles.pop(0) if titles else ''
            self.write(f'{stamp}  {label_text}{" " * (15 - len(label))}' +
                       (self.style(line, '1') if bold else line))
        elif columns >= 7 + len(label):
            self.write(f'{stamp}  {label_text}')
        else:
            for line in wrap(stamp + ' ' + label, columns):
                self.write(self.style(line, f'1;{color}' if color else '1'))
        for line in titles:
            self.write(indent + (self.style(line, '1') if bold else line))
        for line in wrap(clean(detail), space, limit):
            self.write(indent + line)

    def body(self, text):
        columns, indent = self.layout()
        for line in wrap(clean(text), columns - indent):
            self.write(' ' * indent + line)

    def header(self, event, label='TEAM'):
        self.row(event, label, ' · '.join(self.names.values()), event.get('goal', ''), bold=True)

    def event(self, e):
        kind = e['kind']
        role = self.name(e['role'])
        if kind == 'started':
            self.header(e)
        elif kind == 'model_request':
            fields = set((e.get('schema') or {}).get('properties', {}))
            phase = ''
            if fields == {'lead', 'plan'}:
                phase = ' · preparing a team plan'
            elif fields == {'lead', 'reason'}:
                phase = ' · choosing the lead'
            worker = (e['task_id'], e['role'], phase)
            if worker != self.working:
                self.row(e, 'WORKING', role + phase, bold=True)
            self.working = worker
        elif kind == 'accepted':
            self.row(e, 'ACCEPTED', role + ' accepted the assignment.', color=32)
        elif kind in ('delegated', 'delivered'):
            delegate = kind == 'delegated'
            self.row(e, 'DELEGATION' if delegate else 'HANDOFF',
                     role + ' → ' + self.name(e['recipient']),
                     e['goal'] if delegate else 'Reported · ' + e['text'],
                     group=True, bold=True, color=36 if delegate else 34)
            if not delegate:
                paths = artifact_paths(e)
                if paths:
                    self.body('Files · ' + ' · '.join(paths))
        elif kind == 'tool':
            self.tool(e, role)
        elif kind == 'artifact_imported' and e['status'] == 'succeeded':
            self.row(e, 'TOOL DONE', role + ' · import · ' + e['destination'], color=32, title_limit=1)
        elif kind == 'response_normalized':
            self.row(e, 'PROTOCOL', role + ' · response normalized', color=33)
        elif kind == 'invalid_response':
            self.row(e, 'PROTOCOL', role + ' · invalid response', color=33)
        elif kind == 'model_connection_error':
            self.row(e, 'CONNECTION', role + ' · model request failed', color=31)
        elif kind == 'model_retry':
            self.row(e, 'RETRY', f"{role} · attempt {e['next_attempt']} in {e['delay_seconds']}s", color=33)
        elif kind == 'human_response':
            if self.resume_goal is not None:
                self.header(dict(e, goal=self.resume_goal), 'RESUMED')
                self.resume_goal = None
            self.row(e, 'DECISION', 'User → ' + role, e['decision'], bold=True)
        elif kind == 'human_waiting' and self.historical:
            self.row(e, 'HUMAN WAIT', role + ' → User', e['kind_requested'] + ' · ' + e['request_id'], color=33)
        elif kind == 'verification' and e['status'] != 'unverified':
            self.row(e, 'CHECKS', role + ' · ' + e['status'], color=32 if e['status'] == 'passed' else 31)
        elif kind in ('failed', 'timed_out', 'rejected'):
            label = {'failed': 'TASK FAILED', 'timed_out': 'TIMED OUT', 'rejected': 'REJECTED'}[kind]
            self.row(e, label, role, e.get('error', '').split('\n', 1)[0], color=31, group=True)
        elif kind == 'delegation_rejected':
            self.row(e, 'DECLINED', self.name(e['recipient']) + ' → ' + role, color=33)
        elif kind == 'approval_invalidated':
            self.row(e, 'REVIEW AGAIN', role + ' · approval preview changed', color=33)
        elif kind == 'critical_executed':
            self.row(e, 'TOOL DONE', role + ' · ' + e['payload']['action']['operation'], color=32)

    def tool(self, event, role):
        op = event['operation']
        # Only the workspace executor writes the exit-code envelope. Web content
        # and model reports must never be interpreted as process metadata.
        code = None
        if op not in ('search', 'fetch'):
            code = re.match(r'\Aexit_code=(-?\d+)\r?\nstdout:\r?\n', event.get('output', ''))
        success = event['status'] == 'succeeded' and (not code or code[1] == '0')
        if op == 'import_artifact' and success:
            return  # The next artifact_imported event names the actual destination.
        label = 'TOOL DONE' if success else 'TOOL FAILED'
        parts = [role, op, event['path']]
        if success and op == 'test':
            label = 'TEST PASSED'
            parts = [role, event['path']]
        if code and (op in ('test', 'run') or not success):
            parts.append('exit ' + code[1])
        self.row(event, label, ' · '.join(parts), color=32 if success else 31, title_limit=1)

    def delivery(self, event, paths):
        self.row(event, 'DELIVERED', self.name(event['role']) + ' → User',
                 group=True, bold=True, color=32)
        columns, offset = self.layout()
        indent = ' ' * offset
        for line in markdown_lines(event['text'], columns - offset):
            self.write(indent + line if line else '')
        self.write('')
        self.body('Files · ' + (' · '.join(paths) if paths else 'none'))

    def waiting(self, event, request, directory, export_result=None):
        approval = request['kind'] == 'approve'
        payload = request['payload']
        if approval:
            action = payload['action']
            question = f"Approve {action['operation']} on {action['target']}?"
        else:
            question = payload['question']
        self.row(event, 'APPROVAL' if approval else 'HUMAN WAIT', self.name(event['role']) + ' → User',
                 question, group=True, bold=True, color=33, limit=None)
        # Shell continuations keep long paths/IDs copyable even in a narrow terminal.
        base = self.cli(directory)
        resume = [*base, 'resume', request['request_id']]
        output = ['--export-result', str(export_result)] if export_result is not None else []
        if approval:
            self.body('In a non-projected terminal in the same project directory, run pending to review the full approval details:')
            self.command([*base, 'pending'])
            self.body('After review, run exactly one decision:')
            self.command([*resume, 'approve', *output])
            self.command([*resume, 'reject', *output])
        else:
            self.body('Run, then type your answer and press Return:')
            self.command([*resume, 'answer', *output, '--answer'], read_answer=True)

    @staticmethod
    def cli(directory):
        executable = sys.executable
        if os.name != 'nt' and os.path.splitdrive(executable)[0] == os.path.splitdrive(os.getcwd())[0]:
            executable = min((executable, os.path.relpath(executable)), key=len)
        return [executable, '-m', 'multiagent.team', '--directory', str(directory)]

    def command(self, words, *, read_answer=False):
        if os.name == 'nt':
            columns = max(8, shutil.get_terminal_size().columns)
            parts = [powershell_word(word, columns) for word in words]
            if read_answer:
                parts.append('([Console]::ReadLine())')
            command = '& ' + ' '.join(parts)
            if '\n' in command or width(command) > columns:
                command = ' `\n'.join(['&', *parts])
            self.write(command)
            return
        # Split quoted literals only between independently quoted pieces of one word.
        cols = max(8, shutil.get_terminal_size().columns) - 2
        parts = []
        for word in words:
            chunk = ''
            for c in word:
                if chunk and width(shell_word(chunk + c)) > cols:
                    parts.append(shell_word(chunk) + '\\\n')
                    chunk = ''
                chunk += c
            parts.append(shell_word(chunk) + ' ')
        if read_answer:
            parts.extend(['"$(head ', '-n ', '1)" '])
        line = ''
        for part in parts:
            if line and width(line + part.rstrip()) > cols:
                self.write(line.rstrip() + ' \\')
                line = ''
            line += part
            if line.endswith('\n'):
                self.write(line[:-1])
                line = ''
        self.write(line.rstrip())
