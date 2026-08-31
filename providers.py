"""Server-only provider wrappers. Callers receive normalized data, never credentials."""
from __future__ import annotations

from typing import Any, Protocol


class AIProvider(Protocol):
    def diagnose(self, context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]: ...


class SMSProvider(Protocol):
    def send(self, destination_e164: str, body: str) -> str: ...


class AnthropicOwnerProvider:
    def __init__(self, client: Any, model: str) -> None: self.client, self.model = client, model
    def diagnose(self, context: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
        import json
        response = self.client.messages.create(model=self.model, max_tokens=1400, messages=[{"role": "user", "content": json.dumps(context)}])
        usage = getattr(response, "usage", None)
        return json.loads(response.content[0].text), {"input": getattr(usage, "input_tokens", 0), "output": getattr(usage, "output_tokens", 0)}


class TwilioOwnerProvider:
    def __init__(self, client: Any, from_number: str) -> None: self.client, self.from_number = client, from_number
    def send(self, destination_e164: str, body: str) -> str:
        return self.client.messages.create(body=body, from_=self.from_number, to=destination_e164).sid
