"""Opt-in DeepSeek adapter for local experiments, not course-model scoring."""
import json
import os
from urllib.request import build_opener

from .hkgai import HTTPChatClient, ModelError, NoRedirect


class DeepSeekClient(HTTPChatClient):
    provider = 'deepseek'
    label = 'DeepSeek'
    timeout_variable = 'DEEPSEEK_TIMEOUT_SECONDS'

    def __init__(self):
        self.key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
        if not self.key:
            raise ModelError('Missing DEEPSEEK_API_KEY; configure the environment or local .env.')
        self.model = os.environ.get('DEEPSEEK_MODEL', 'deepseek-chat').strip()
        if not self.model:
            raise ModelError('DEEPSEEK_MODEL must not be empty.')
        try:
            self.timeout = int(os.environ.get(self.timeout_variable, '45'))
        except ValueError:
            raise ModelError('DEEPSEEK_TIMEOUT_SECONDS must be an integer from 1 to 300.') from None
        if not 1 <= self.timeout <= 300:
            raise ModelError('DEEPSEEK_TIMEOUT_SECONDS must be an integer from 1 to 300.')
        self.url = 'https://api.deepseek.com/chat/completions'
        self.opener = build_opener(NoRedirect())

    def complete_structured(self, messages, schema=None):
        # DeepSeek JSON mode is not server-side JSON Schema enforcement.
        instruction = (
            'Return only a JSON object; no markdown or simulated tool turns. '
            'Return one complete action or source file at a time. '
            'Split large implementations into small complete modules written in separate turns; '
            'do not produce partial files or expand a correction into a larger monolith. '
            'The response output budget is 8192 tokens.')
        if schema is not None:
            instruction += '\nFollow this JSON Schema exactly:\n' + json.dumps(
                schema, ensure_ascii=False)
        structured_messages = [
            {'role': 'system', 'content': instruction}, *messages]
        return self._complete(
            structured_messages, response_format={'type': 'json_object'},
            max_tokens=8192,
            stop=['</\uff5c\uff5cDSML\uff5c\uff5c', '</\uff5cDSML\uff5c'])
