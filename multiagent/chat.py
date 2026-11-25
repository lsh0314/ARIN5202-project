"""Routing contracts for B (role IDs) and C (task IDs/results)."""
import re
from dataclasses import dataclass, asdict
from typing import Optional
from uuid import uuid4

from .graph_prompts import TASK_LANGUAGE
from .hkgai import ModelError


@dataclass(frozen=True)
class Role:
    id: str
    name: str
    instructions: str


ROLES = (
    Role('analyst', 'Analyst', 'Analyze problems, compare texts, check reasoning, and support your answers with evidence.'),
    Role('reviewer', 'Reviewer', 'Check evidence, errors, omissions, and uncertainty. You can also answer questions independently.'),
)


def validate_roles(roles):
    roles = tuple(roles)
    if not 1 <= len(roles) <= 16:
        raise ValueError('Expected 1..16 roles')
    if any(not isinstance(r, Role) or not re.fullmatch(r'[a-z][a-z0-9_]{0,31}', r.id)
           or r.id in ('human', 'orchestrator') or not r.name.strip()
           or not r.instructions.strip() or len(r.instructions) > 12000 for r in roles):
        raise ValueError('Invalid role identity or instructions')
    if len({r.id for r in roles}) != len(roles):
        raise ValueError('Role IDs must be nonempty and unique.')
    return roles


def role_snapshot(roles):
    return [asdict(r) for r in validate_roles(roles)]


def load_roles(path):
    import json
    from pathlib import Path
    text = Path(path).read_text(encoding='utf-8-sig')
    if Path(path).suffix == '.json':
        return validate_roles(Role(**item) for item in json.loads(text))
    # Read the supplied role document verbatim, never synthesize role instructions.
    matches = re.findall(r'^## (.+?) \(([a-z][a-z0-9_]*)\)\s*\n\s*```text\n(.*?)\n```', text, re.M | re.S)
    return validate_roles(Role(identifier, name, prompt) for name, identifier, prompt in matches)


@dataclass(frozen=True)
class TaskResult:
    task_id: str
    parent_task_id: Optional[str]
    role_id: str
    recipients: tuple
    channel: str
    status: str
    content: str
    stdout: Optional[str] = None


@dataclass(frozen=True)
class Turn:
    task_id: str
    recipients: tuple
    channel: str
    status: str
    results: tuple


class ChatSession:
    def __init__(self, client, roles=ROLES, persistent=False):
        self.client = client
        self.persistent = persistent
        roles = validate_roles(roles)
        self.roles = {role.id: role for role in roles}
        if not self.roles or len(self.roles) != len(roles):
            raise ValueError('Role IDs must be nonempty and unique.')
        # Room separation also prevents a private conversation leaking into group replies.
        self._history = {}

    def send(self, text, target=None, *, task_id=None):
        if not text.strip():
            raise ValueError('Message cannot be empty.')
        if target is not None and target not in self.roles:
            raise ValueError('Unknown role: ' + target)
        recipients = (target,) if target else tuple(self.roles)
        channel = 'private:' + target if target else 'group'
        root_id = task_id if task_id is not None else str(uuid4())
        results = []
        # Both roles receive the same group transcript, without same-turn ordering bias.
        history = self._history.get(channel, [])
        current = {'role': 'user', 'content': text}
        for role_id in recipients:
            role = self.roles[role_id]
            system = {'role': 'system', 'content': (
                'You are %s. Your role ID is %s. %s\n'
                'Your channel is %s. Answer using only information in this channel. Never invent tool calls, searches, or replies from other roles. '
                + ("This chat is text-only. The team saves this channel's history." if self.persistent else
                   'This chat is text-only and has no tools or persistent memory.')
            ) % (role.name, role.id, role.instructions, channel) + "\n" + TASK_LANGUAGE}
            messages = [system] + [dict(item) for item in history] + [dict(current)]
            try:
                content = self.client.complete(messages)
                status = 'succeeded'
            except ModelError as exc:
                content, status = str(exc), 'failed'
            results.append(TaskResult(str(uuid4()), root_id, role_id,
                                      recipients, channel, status, content))
        new_history = history + [current]
        for result in results:
            if result.status == 'succeeded':
                # Shared group answers are attributed, not presented as the other agent's own words.
                entry = ({'role': 'assistant', 'content': result.content} if target else
                         {'role': 'user', 'content': '[Group reply from %s]\n%s' % (result.role_id, result.content)})
                new_history.append(entry)
        self._history[channel] = new_history
        status = 'succeeded' if all(r.status == 'succeeded' for r in results) else 'failed'
        return Turn(root_id, recipients, channel, status, tuple(results))
