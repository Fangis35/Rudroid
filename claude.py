
# providers/claude.py
# OpenAgentic API
# Python 3.11+

import os
import json
import httpx
from typing import AsyncIterator

BASE = "https://openagentic.id/api/v1"

DEFAULT_MODEL = "claude-sonnet-4.5"


class ClaudeError(Exception):
    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"Claude {status}: {body}")


class ClaudeProvider:
    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 120.0
    ):
        self.api_key = api_key or os.environ["ANTHROPIC_API_KEY"]
        self.timeout = timeout

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def _body(self, model, messages, max_tokens, temperature=None, stream=False):
        body = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "stream": stream
        }

        if temperature is not None:
            body["temperature"] = temperature

        return body

    async def chat(
        self,
        model: str = DEFAULT_MODEL,
        messages: list[dict] | None = None,
        max_tokens: int = 1024,
        temperature=None
    ) -> str:

        body = self._body(
            model,
            messages or [],
            max_tokens,
            temperature
        )

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{BASE}/chat/completions",
                headers=self._headers(),
                json=body
            )

            if response.status_code >= 400:
                raise ClaudeError(
                    response.status_code,
                    response.text
                )

            data = response.json()

        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ClaudeError(200, f"Unexpected response: {data}")

    async def stream(
        self,
        model: str = DEFAULT_MODEL,
        messages: list[dict] | None = None,
        max_tokens: int = 1024,
        temperature=None
    ) -> AsyncIterator[str]:

        body = self._body(
            model,
            messages or [],
            max_tokens,
            temperature,
            stream=True
        )

        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream(
                "POST",
                f"{BASE}/chat/completions",
                headers=self._headers(),
                json=body
            ) as response:

                if response.status_code >= 400:
                    error = (await response.aread()).decode()
                    raise ClaudeError(response.status_code, error)

                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue

                    raw = line[6:]

                    if raw == "[DONE]":
                        return

                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    choices = event.get("choices", [])

                    if choices:
                        delta = choices[0].get("delta", {})
                        content = delta.get("content")

                        if isinstance(content, str) and content:
                            yield content
