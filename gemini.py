
import os
import json
import httpx
from typing import AsyncIterator


OPENAI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"

DEFAULT_MODEL = "gemini-3.8-flash"


class GeminiError(Exception):

    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"Gemini {status}: {body}")


class GeminiProvider:

    def __init__(self, api_key=None, timeout=120.0):
        self.api_key = api_key or os.getenv("GOOGLE_API_KEY")
        self.timeout = timeout

        if not self.api_key:
            raise ValueError("GOOGLE_API_KEY не найден!")

    def _openai_headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def chat(
        self,
        model: str,
        messages: list,
        max_tokens: int = 1024,
        temperature: float = 0.7
    ) -> str:

        body = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{OPENAI_BASE}/chat/completions",
                headers=self._openai_headers(),
                json=body
            )

            if response.status_code >= 400:
                raise GeminiError(
                    response.status_code,
                    response.text
                )

            data = response.json()

        return data["choices"][0]["message"]["content"]

    async def stream(
        self,
        model: str,
        messages: list,
        max_tokens: int = 1024,
        temperature: float = 0.7
    ) -> AsyncIterator[str]:

        body = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True
        }

        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream(
                "POST",
                f"{OPENAI_BASE}/chat/completions",
                headers=self._openai_headers(),
                json=body
            ) as response:

                if response.status_code >= 400:
                    raise GeminiError(
                        response.status_code,
                        (await response.aread()).decode()
                    )

                async for line in response.aiter_lines():

                    if not line.startswith("data: "):
                        continue

                    payload = line[6:]

                    if payload == "[DONE]":
                        return

                    try:
                        data = json.loads(payload)
                        delta = data["choices"][0]["delta"]
                        text = delta.get("content", "")
                    except (KeyError, IndexError, json.JSONDecodeError):
                        continue

                    if text:
                        yield text
