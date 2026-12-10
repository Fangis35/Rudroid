import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin

import httpx


class UveraError(Exception):
    pass


class UveraProvider:
    BASE_URL = "https://test.uvera.ai"
    MODEL = "seedance-2-5-flash"
    SESSION_FILE = Path(__file__).resolve().parent.parent / "uvera_session.json"

    def __init__(self):
        self.access_token = None
        self.refresh_token = None
        self.access_expires_at = 0.0
        self._lock = asyncio.Lock()
        self._load_session()

    @staticmethod
    def _parse_json_response(response, stage):
        try:
            body = response.json()
        except ValueError as exc:
            content_type = response.headers.get("content-type", "не указан")
            snippet = " ".join((response.text or "").split())[:240]
            import re
            snippet = re.sub(
                r'(?i)("?(?:access_token|refresh_token)"?\\s*[:=]\\s*"?)[^",\\s}]+',
                r'\\1[СКРЫТО]',
                snippet,
            )
            raise UveraError(
                f"Некорректный ответ Uvera на этапе «{stage}»: "
                f"HTTP {response.status_code}, Content-Type: {content_type}, "
                f"URL: {str(response.url)[:180]}, тело: {snippet or '[пусто]'}"
            ) from exc

        if not isinstance(body, dict):
            raise UveraError(
                f"Uvera вернула неожиданный формат на этапе «{stage}»: "
                f"ожидался JSON-объект, получен {type(body).__name__}."
            )
        return body

    def _load_session(self):
        try:
            if self.SESSION_FILE.exists():
                data = json.loads(self.SESSION_FILE.read_text(encoding="utf-8"))
                # Access Token is always renewed from Refresh Token on startup.
                # This avoids using a damaged token copied from browser screenshots.
                self.access_token = None
                self.refresh_token = data.get("refresh_token")
                self.access_expires_at = 0.0
        except Exception as exc:
            print(f"Uvera: не удалось прочитать локальную сессию: {type(exc).__name__}")

        if not self.refresh_token:
            self.refresh_token = os.getenv("UVERA_REFRESH_TOKEN", "").strip() or None
        # UVERA_ACCESS_TOKEN is intentionally not read from ENV.
        # It is obtained automatically using UVERA_REFRESH_TOKEN.

    def _save_session(self):
        data = {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "access_expires_at": self.access_expires_at,
        }
        temp = self.SESSION_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self.SESSION_FILE)

    def _cookie_header(self):
        parts = []
        for name, value in (
            ("UVERA_ACCESS_TOKEN", self.access_token),
            ("UVERA_REFRESH_TOKEN", self.refresh_token),
        ):
            if not value:
                continue
            try:
                value.encode("ascii")
            except UnicodeEncodeError as exc:
                raise UveraError(
                    f"{name} содержит недопустимый не-ASCII символ "
                    f"(позиция {exc.start}). Проверь значение в ENV или uvera_session.json: "
                    "вставь только само значение токена без кавычек, пробелов и подписи."
                ) from None
            if any(ch in value for ch in ";,\\r\\n"):
                raise UveraError(
                    f"{name} содержит недопустимые символы Cookie. "
                    "Проверь, что вставлено только значение токена."
                )
            parts.append(f"{'access_token' if name == 'UVERA_ACCESS_TOKEN' else 'refresh_token'}={value}")
        return "; ".join(parts)

    def _refresh_cookie_header(self):
        value = self.refresh_token
        if not value:
            raise UveraError(
                "Не задан UVERA_REFRESH_TOKEN. Добавь refresh_token в переменные окружения хостинга."
            )
        try:
            value.encode("ascii")
        except UnicodeEncodeError as exc:
            raise UveraError(
                f"UVERA_REFRESH_TOKEN содержит недопустимый не-ASCII символ "
                f"(позиция {exc.start}). Проверь Refresh Token в ENV."
            ) from None
        if any(ch in value for ch in ";,\\r\\n"):
            raise UveraError(
                "UVERA_REFRESH_TOKEN содержит недопустимые символы Cookie. "
                "Проверь, что вставлено только значение токена."
            )
        return f"refresh_token={value}"

    async def _refresh(self, client):
        if not self.refresh_token:
            raise UveraError(
                "Не задан UVERA_REFRESH_TOKEN. Добавь refresh_token в переменные окружения хостинга."
            )

        try:
            response = await client.post(
                "/web/auth/refresh",
                headers={"Cookie": self._refresh_cookie_header()},
            )
            response.raise_for_status()
            body = self._parse_json_response(response, "обновление сессии")
        except httpx.HTTPError as exc:
            raise UveraError(f"Не удалось обновить сессию Uvera: {type(exc).__name__}.")

        if body.get("code") != 0:
            message = str(body.get("msg") or "неизвестная ошибка")
            raise UveraError(f"Обновление сессии Uvera отклонено: {message[:250]}.")

        data = body.get("data") or {}
        new_access = data.get("access_token")
        new_refresh = data.get("refresh_token")
        if not new_access or not new_refresh:
            raise UveraError(
                "Uvera не вернула access_token и refresh_token в ответе refresh."
            )

        self.access_token = str(new_access)
        self.refresh_token = str(new_refresh)
        expires_in = int(data.get("expires_in") or 900)
        self.access_expires_at = time.time() + max(60, expires_in)
        try:
            self._save_session()
        except OSError as exc:
            raise UveraError(
                "Токены обновились, но не удалось сохранить новую сессию на диске. "
                "Проверь доступность файлового хранилища хостинга."
            ) from exc

    async def _ensure_session(self, client, force=False):
        async with self._lock:
            if (
                force
                or not self.access_token
                or not self.refresh_token
                or time.time() >= self.access_expires_at - 60
            ):
                await self._refresh(client)

    async def generate_video(
        self,
        prompt: str,
        duration: int = 4,
        ratio: str = "16:9",
        resolution: str = "720p",
        generate_audio: bool = True,
        on_status=None,
    ):
        prompt = (prompt or "").strip()
        if not prompt:
            raise UveraError("Промпт не может быть пустым.")
        if not 4 <= duration <= 15:
            raise UveraError("Длительность должна быть от 4 до 15 секунд.")
        if resolution not in ("480p", "720p"):
            raise UveraError("Доступное разрешение: 480p или 720p.")
        if ratio not in ("16:9", "9:16", "1:1", "4:3", "3:4"):
            raise UveraError("Недопустимое соотношение сторон.")

        timeout = httpx.Timeout(60.0, connect=20.0, read=60.0, write=60.0)
        async with httpx.AsyncClient(
            base_url=self.BASE_URL,
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            await self._ensure_session(client)

            payload = {
                "prompt": prompt,
                "image_urls": None,
                "video_url": None,
                "duration": duration,
                "ratio": ratio,
                "resolution": resolution,
                "generate_audio": bool(generate_audio),
                "model": self.MODEL,
                "watermark": False,
                "render_session_id": str(uuid.uuid4()),
            }

            try:
                response = await client.post(
                    "/web/generation/video",
                    json=payload,
                    headers={"Cookie": self._cookie_header()},
                )
                response.raise_for_status()
                result = self._parse_json_response(response, "запуск генерации")
            except httpx.HTTPError as exc:
                raise UveraError(f"Ошибка запуска Uvera: {type(exc).__name__}.")

            if result.get("code") != 0:
                message = str(result.get("msg") or "неизвестная ошибка")
                raise UveraError(f"Uvera не запустила генерацию: {message[:350]}.")

            task = result.get("data") or {}
            task_id = task.get("task_id")
            if not task_id:
                raise UveraError("Uvera не вернула task_id.")

            if on_status:
                await on_status(str(task.get("status") or "pending"))

            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                await asyncio.sleep(5)
                await self._ensure_session(client)

                try:
                    status_response = await client.get(
                        f"/web/generation/video/status/{task_id}",
                        headers={"Cookie": self._cookie_header()},
                    )
                    status_response.raise_for_status()
                    status_body = self._parse_json_response(status_response, "проверка статуса")
                except httpx.HTTPError as exc:
                    raise UveraError(
                        f"Ошибка проверки задачи Uvera: {type(exc).__name__}."
                    )

                if status_body.get("code") != 0:
                    message = str(status_body.get("msg") or "ошибка статуса")
                    raise UveraError(f"Uvera: {message[:300]}.")

                status_data = status_body.get("data") or {}
                status = str(status_data.get("status") or "unknown").lower()

                if on_status:
                    await on_status(status)

                if status in ("completed", "complete", "success", "succeeded", "finished"):
                    video_url = status_data.get("video_url")
                    if not video_url:
                        raise UveraError("Задача завершилась, но Uvera не вернула video_url.")
                    video_url = urljoin(self.BASE_URL, str(video_url))
                    try:
                        video_response = await client.get(video_url)
                        video_response.raise_for_status()
                    except httpx.HTTPError as exc:
                        raise UveraError(f"Не удалось скачать видео Uvera: {type(exc).__name__}.")
                    if not video_response.content:
                        raise UveraError("Uvera вернула пустой видеофайл.")
                    return video_response.content

                if status in ("failed", "error", "cancelled", "canceled"):
                    reason = status_data.get("error_message") or "причина не указана"
                    raise UveraError(f"Генерация Uvera завершилась ошибкой: {str(reason)[:500]}.")

            raise UveraError(f"Время ожидания Uvera истекло. ID задачи: {task_id}")
