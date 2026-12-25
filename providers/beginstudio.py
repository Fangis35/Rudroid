"""
Begin AI Studio (poc.beginstudio.ai) — неофициальный клиент через сессию сайта.

Auth: cookie begin_access_token (JWT из браузера после логина).
Create: Next.js Server Action POST /app/video/new
Poll:   GET /api/jobs/{id}
Models: GET /api/public/models  (или /api/models с сессией)
Balance: GET /api/credits/balance

.env:
  BEGIN_ACCESS_TOKEN=eyJ...     # из cookie begin_access_token
  BEGIN_CSRF_TOKEN=...          # опционально, из cookie csrf_token
  BEGIN_NEXT_ACTION=...         # опционально, если деплой сменил Next-Action hash
"""

from __future__ import annotations

import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BASE_URL = os.getenv("BEGIN_BASE_URL", "https://poc.beginstudio.ai").rstrip("/")

# Зафиксирован с DevTools 2026-12-25. При новом деплое фронта hash может смениться.
DEFAULT_NEXT_ACTION = "4071a76ac5416b9b47a38a30277f4be17d5d6c3e1"

# display_name → model UUID (из /api/public/models)
KNOWN_MODELS = {
    "minimax-h3": "45343fb5-bc26-4f2d-8529-748499e99f55",
    "dreamina-seedance-2-0": "42079a7a-b07d-4892-a4f7-da37212924b0",
    "dreamina-seedance-2-0-fast": "ee884c8c-2eaa-41bd-bcc7-3a320f4500bb",
    "dreamina-seedance-2-0-mini": "6c540c4c-157d-49c0-b255-bea068c652dd",
    "dreamina-seedance-2-5": "aba206d2-c387-4268-9707-41a21e0d2b12",
    "seedance-1-5-pro": "0e08ee6b-4053-4b76-972a-71c9094eee3f",
    "happywan": "b4a1255f-c48c-4c43-bdce-62cfc4154234",
    "omnihuman-2-0": "426556fa-bd3f-4fe7-9e80-9a7e7d7dfede",
}


class BeginStudioError(Exception):
    pass


class BeginStudioProvider:
    def __init__(self, access_token: str | None = None):
        self.access_token = (
            access_token
            or os.getenv("BEGIN_ACCESS_TOKEN")
            or os.getenv("BEGIN_TOKEN")
            or ""
        ).strip()
        if not self.access_token:
            raise BeginStudioError(
                "Не задан BEGIN_ACCESS_TOKEN.\n"
                "Возьми cookie begin_access_token с poc.beginstudio.ai после логина."
            )

        self.csrf_token = (os.getenv("BEGIN_CSRF_TOKEN") or "").strip()
        self.next_action = (
            os.getenv("BEGIN_NEXT_ACTION") or DEFAULT_NEXT_ACTION
        ).strip()
        self.base_url = BASE_URL

    def _cookie_header(self) -> str:
        parts = [f"begin_access_token={self.access_token}"]
        if self.csrf_token:
            parts.append(f"csrf_token={self.csrf_token}")
        return "; ".join(parts)

    def _headers_json(self) -> dict:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Cookie": self._cookie_header(),
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/app/video/new",
            "User-Agent": (
                "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/137.0.0.0 Mobile Safari/537.36"
            ),
        }

    def _headers_action(self) -> dict:
        h = self._headers_json()
        h.update(
            {
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
                "Next-Action": self.next_action,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            }
        )
        return h

    def _client(self, timeout: float = 60.0) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=20.0),
            follow_redirects=True,
        )

    @staticmethod
    def _unwrap(payload: Any) -> dict:
        if isinstance(payload, dict):
            if payload.get("ok") is False:
                err = payload.get("error") or {}
                code = err.get("code") or "ERROR"
                msg = err.get("message") or str(err) or "unknown"
                raise BeginStudioError(f"{code}: {msg}")
            data = payload.get("data", payload)
            if isinstance(data, dict):
                return data
        raise BeginStudioError(f"Некорректный ответ API: {str(payload)[:300]}")

    def resolve_model_id(self, model: str) -> str:
        m = (model or "").strip()
        if re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            m,
            re.I,
        ):
            return m.lower()
        key = m.lower().replace("_", "-")
        if key in KNOWN_MODELS:
            return KNOWN_MODELS[key]
        # partial match
        for name, mid in KNOWN_MODELS.items():
            if key in name or name in key:
                return mid
        raise BeginStudioError(
            f"Неизвестная модель: {model}. "
            f"Доступно: {', '.join(KNOWN_MODELS.keys())}"
        )

    def me(self) -> dict:
        with self._client(30) as c:
            r = c.get("/api/auth/me", headers=self._headers_json())
            if r.status_code == 401:
                raise BeginStudioError(
                    "Сессия недействительна (401). Обнови BEGIN_ACCESS_TOKEN."
                )
            r.raise_for_status()
            return self._unwrap(r.json())

    def balance(self) -> dict:
        with self._client(30) as c:
            r = c.get("/api/credits/balance", headers=self._headers_json())
            if r.status_code == 401:
                raise BeginStudioError("Сессия недействительна (401).")
            r.raise_for_status()
            return self._unwrap(r.json())

    def list_models(self, capability: str = "VIDEO_GENERATION") -> list:
        with self._client(30) as c:
            r = c.get(
                "/api/public/models",
                params={"capability": capability} if capability else None,
            )
            r.raise_for_status()
            data = self._unwrap(r.json())
            if isinstance(data, list):
                return data
            return data.get("models") or data.get("items") or []

    def get_job(self, job_id: str) -> dict:
        with self._client(30) as c:
            r = c.get(f"/api/jobs/{job_id}", headers=self._headers_json())
            if r.status_code == 401:
                raise BeginStudioError("Сессия недействительна (401).")
            if r.status_code == 404:
                raise BeginStudioError(f"Джоба не найдена: {job_id}")
            r.raise_for_status()
            return self._unwrap(r.json())

    def _extract_job_id(self, text: str) -> Optional[str]:
        # UUID в ответе server action / redirect
        m = re.search(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            text,
            re.I,
        )
        return m.group(0) if m else None

    def create_video_job(
        self,
        prompt: str,
        model: str = "dreamina-seedance-2-0-fast",
        duration: int = 5,
        resolution: str = "720p",
        aspect_ratio: str = "adaptive",
        fps: int = 24,
        watermark: bool = False,
        generate_audio: bool = True,
        prompt_enhancement_mode: str = "OFF",
        quote_id: str | None = None,
        reference_assets: list | None = None,
    ) -> str:
        """Создаёт джобу через Server Action. Возвращает job_id."""
        prompt = (prompt or "").strip()
        if not prompt:
            raise BeginStudioError("Промпт пустой.")

        model_id = self.resolve_model_id(model)
        payload = [
            {
                "modelId": model_id,
                "prompt": prompt,
                "parameters": {
                    "resolution": resolution,
                    "duration": int(duration),
                    "fps": int(fps),
                    "watermark": bool(watermark),
                    "aspect_ratio": aspect_ratio,
                    "generate_audio": bool(generate_audio),
                },
                "referenceAssets": reference_assets or [],
                "promptEnhancementMode": prompt_enhancement_mode,
                "idempotencyKey": str(uuid.uuid4()),
            }
        ]
        if quote_id:
            payload[0]["quoteId"] = quote_id

        import json

        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

        with self._client(90) as c:
            r = c.post(
                "/app/video/new",
                headers=self._headers_action(),
                content=body.encode("utf-8"),
            )

            text = r.text or ""
            # Иногда server action отвечает 200 + RSC payload, job id внутри
            job_id = self._extract_job_id(text)

            # Redirect / Location
            loc = r.headers.get("x-action-redirect") or r.headers.get("Location") or ""
            if not job_id and loc:
                job_id = self._extract_job_id(loc)

            if r.status_code in (401, 403):
                raise BeginStudioError(
                    f"Нет доступа к созданию ({r.status_code}). Обнови токен."
                )

            if not job_id:
                # Попробуем вытащить из set-cookie / headers
                for k, v in r.headers.items():
                    found = self._extract_job_id(v)
                    if found:
                        job_id = found
                        break

            if not job_id:
                raise BeginStudioError(
                    f"Не удалось извлечь job_id из ответа create.\n"
                    f"HTTP {r.status_code}\n"
                    f"Next-Action возможно устарел — обнови BEGIN_NEXT_ACTION из DevTools.\n"
                    f"Ответ (начало): {text[:500]}"
                )

            return job_id

    def wait_for_job(
        self,
        job_id: str,
        timeout_sec: int = 900,
        poll: float = 4.0,
        on_status: Optional[Callable[[str, dict], None]] = None,
    ) -> dict:
        deadline = time.monotonic() + timeout_sec
        last_status = None
        while time.monotonic() < deadline:
            job = self.get_job(job_id)
            status = str(job.get("status") or "").upper()
            if status != last_status and on_status:
                on_status(status, job)
            last_status = status

            if status in ("COMPLETED", "SUCCEEDED", "SUCCESS", "DONE"):
                return job
            if status in ("FAILED", "ERROR", "CANCELLED", "CANCELED", "EXPIRED"):
                err = job.get("error_message") or job.get("error_code") or status
                raise BeginStudioError(f"Джоба провалилась: {err}")

            time.sleep(poll)

        raise BeginStudioError(f"Таймаут джобы {job_id}. Последний статус: {last_status}")

    @staticmethod
    def extract_video_url(job: dict) -> Optional[str]:
        result = job.get("result") or {}
        if isinstance(result, dict):
            for key in ("url", "video_url", "videoUrl", "download_url", "downloadUrl"):
                v = result.get(key)
                if isinstance(v, str) and v.startswith("http"):
                    return v
            # nested outputs
            for key in ("outputs", "assets", "files", "videos"):
                items = result.get(key)
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, str) and item.startswith("http"):
                            return item
                        if isinstance(item, dict):
                            for k in ("url", "video_url", "videoUrl"):
                                v = item.get(k)
                                if isinstance(v, str) and v.startswith("http"):
                                    return v
        # top-level fallbacks
        for key in ("video_url", "videoUrl", "url"):
            v = job.get(key)
            if isinstance(v, str) and v.startswith("http"):
                return v
        return None

    def generate_video(
        self,
        prompt: str,
        model: str = "dreamina-seedance-2-0-fast",
        duration: int = 5,
        resolution: str = "720p",
        aspect_ratio: str = "adaptive",
        wait: bool = True,
        on_status: Optional[Callable[[str, dict], None]] = None,
        **kwargs,
    ) -> dict:
        job_id = self.create_video_job(
            prompt=prompt,
            model=model,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            **kwargs,
        )
        if not wait:
            return {"id": job_id, "status": "CREATED"}

        job = self.wait_for_job(job_id, on_status=on_status)
        url = self.extract_video_url(job)
        return {
            "id": job_id,
            "status": job.get("status"),
            "video_url": url,
            "job": job,
        }


def smoke_test() -> None:
    """Быстрая проверка токена без генерации."""
    p = BeginStudioProvider()
    print("me:", p.me())
    try:
        print("balance:", p.balance())
    except Exception as e:
        print("balance error:", e)
    models = p.list_models()
    print("models:", [m.get("display_name") for m in models[:8]])


if __name__ == "__main__":
    smoke_test()
