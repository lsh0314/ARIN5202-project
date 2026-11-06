"""Routing contracts for B (role IDs) and C (task IDs/results)."""
from dataclasses import dataclass
from typing import Optional
from uuid import uuid4

from .hkgai import ModelError


@dataclass(frozen=True)
class Role:
    id: str
    name: str
    instructions: str


ROLES = (
    Role('analyst', '分析员', '你擅长分析问题、比较文本、核对推理并提出有依据的答案。'),
    Role('reviewer', '审阅员', '你擅长检查依据、错误、遗漏和不确定性，也能独立回答问题。'),
)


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
    def __init__(self, client, roles=ROLES):
        self.client = client
        self.roles = {role.id: role for role in roles}
        if not self.roles or len(self.roles) != len(roles):
            raise ValueError('角色编号必须非空且唯一。')
        # Room separation also prevents a private conversation leaking into group replies.
        self._history = {}

    def send(self, text, target=None, *, task_id=None):
        if not text.strip():
            raise ValueError('消息不能为空。')
        if target is not None and target not in self.roles:
            raise ValueError('未知角色：' + target)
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
                '你是%s，稳定角色编号为 %s。%s\n'
                '当前频道为 %s。只依据本频道提供的信息回答；不要虚构工具执行、搜索或其他角色的回复。'
                '当前版本仅支持文本对话，没有工具或持久记忆。'
            ) % (role.name, role.id, role.instructions, channel)}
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
                         {'role': 'user', 'content': '[群聊角色 %s 的回复]\n%s' % (result.role_id, result.content)})
                new_history.append(entry)
        self._history[channel] = new_history
        status = 'succeeded' if all(r.status == 'succeeded' for r in results) else 'failed'
        return Turn(root_id, recipients, channel, status, tuple(results))
