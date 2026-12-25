"""
Begin AI Studio (poc.beginstudio.ai) — клиент через сессию сайта.

Auth:
  begin_access_token + begin_refresh_token (cookies после логина)
  access живёт ~15 мин, refresh — ~30 дней
  авто-refresh: POST /api/auth/refresh + header x-csrf-token

Create: POST /app/video/new  (Next.js Server Action)
Poll:   GET /api/jobs/{id}
Models: GET /api/public/models | GET /api/models
Balance: GET /api/credits/balance
Me:     GET /api/auth/me

.env:
  BEGIN_ACCESS_TOKEN=eyJ...
  BEGIN_REFRESH_TOKEN=eyJ...
  BEGIN_CSRF_TOKEN=...          # опционально, иначе берётся с /api/csrf
  BEGIN_NEXT_ACTION=...         # если create сломается после деплоя фронта
  BEGIN_BASE_URL=https://poc.beginstudio.ai
"""

from __future__ import annotations

import json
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

# Актуальный hash с DevTools (2026-12-25). Меняется при деплое фронта.
DEFAULT_NEXT_ACTION = "4071a764ac541669b47438a30277f4be1d75d6c3e1"

# Router state из реального запроса браузера для страницы создания видео.
DEFAULT_ROUTER_STATE_TREE = "%5B%22%22%2C%7B%22children%22%3A%5B%22app%22%2C%7B%22children%22%3A%5B%22video%22%2C%7B%22children%22%3A%5B%22new%22%2C%7B%22children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C4096%5D%7D%2Cnull%2Cnull%2C4100%5D%7D%2Cnull%2Cnull%2C4108%5D%7D%2Cnull%2Cnull%2C4104%5D%7D%2Cnull%2Cnull%2C4124%5D"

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
    def __init__(
        self,
        access_token: str | None = None,
        refresh_token: str | None = None,
    ):
        self.access_token = (
            access_token
            or os.getenv("BEGIN_ACCESS_TOKEN")
            or os.getenv("BEGIN_TOKEN")
            or ""
        ).strip()
        self.refresh_token = (
            refresh_token
            or os.getenv("BEGIN_REFRESH_TOKEN")
            or ""
        ).strip()
        self.csrf_token = (os.getenv("BEGIN_CSRF_TOKEN") or "").strip()
        self.next_action = (
            os.getenv("BEGIN_NEXT_ACTION") or DEFAULT_NEXT_ACTION
        ).strip()
        self.base_url = BASE_URL

        if not self.access_token and not self.refresh_token:
            raise BeginStudioError(
                "Нужен BEGIN_ACCESS_TOKEN или BEGIN_REFRESH_TOKEN "
                "(cookies с poc.beginstudio.ai после логина)."
            )

    # ── cookies / headers ──────────────────────────────────────────

    def _cookie_header(self) -> str:
        parts = []
        if self.csrf_token:
            parts.append(f"csrf_token={self.csrf_token}")
        if self.access_token:
            parts.append(f"begin_access_token={self.access_token}")
        if self.refresh_token:
            parts.append(f"begin_refresh_token={self.refresh_token}")
        return "; ".join(parts)

    def _ua(self) -> str:
        return (
            "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/137.0.0.0 Mobile Safari/537.36"
        )

    def _headers_json(self) -> dict:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Cookie": self._cookie_header(),
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/app/video/new",
            "User-Agent": self._ua(),
        }

    def _headers_action(self) -> dict:
        h = self._headers_json()
        h.update(
            {
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
                "Next-Action": self.next_action,
                "Next-Router-State-Tree": DEFAULT_ROUTER_STATE_TREE,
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

    # ── helpers ────────────────────────────────────────────────────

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

    @staticmethod
    def _parse_set_cookie(headers: httpx.Headers) -> dict:
        """Достаёт begin_access_token / begin_refresh_token / csrf_token."""
        out = {}
        # httpx may join multiple set-cookie; also try raw
        raw_list = []
        try:
            raw_list = headers.get_list("set-cookie")
        except Exception:
            sc = headers.get("set-cookie")
            if sc:
                raw_list = [sc]
        for item in raw_list:
            for part in item.split(","):
                # naive: name=value before first ;
                first = part.split(";")[0].strip()
                if "=" not in first:
                    continue
                k, v = first.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k in ("begin_access_token", "begin_refresh_token", "csrf_token") and v:
                    out[k] = v
        return out

    def ensure_csrf(self) -> str:
        if self.csrf_token:
            return self.csrf_token
        with self._client(20) as c:
            r = c.get("/api/csrf")
            r.raise_for_status()
            data = r.json()
            token = data.get("token") or ""
            cookies = self._parse_set_cookie(r.headers)
            self.csrf_token = cookies.get("csrf_token") or token
            if not self.csrf_token:
                raise BeginStudioError("Не удалось получить CSRF token")
            return self.csrf_token

    def refresh_session(self) -> None:
        """Обновляет access (+ refresh) через POST /api/auth/refresh."""
        if not self.refresh_token:
            raise BeginStudioError("Нет BEGIN_REFRESH_TOKEN для обновления сессии")

        csrf = self.ensure_csrf()
        headers = self._headers_json()
        headers["x-csrf-token"] = csrf
        headers["Cookie"] = self._cookie_header()

        with self._client(30) as c:
            r = c.post(
                "/api/auth/refresh",
                headers=headers,
                json={"refreshToken": self.refresh_token},
            )
            cookies = self._parse_set_cookie(r.headers)
            if r.status_code != 200:
                raise BeginStudioError(
                    f"Refresh failed HTTP {r.status_code}: {r.text[:300]}"
                )
            if cookies.get("begin_access_token"):
                self.access_token = cookies["begin_access_token"]
            if cookies.get("begin_refresh_token"):
                self.refresh_token = cookies["begin_refresh_token"]
            if cookies.get("csrf_token"):
                self.csrf_token = cookies["csrf_token"]
            if not self.access_token:
                raise BeginStudioError("Refresh ок, но access token не пришёл в Set-Cookie")

    def _request_json(
        self,
        method: str,
        path: str,
        **kwargs,
    ) -> httpx.Response:
        """JSON-запрос с одной попыткой auto-refresh при 401."""
        if not self.access_token and self.refresh_token:
            self.refresh_session()

        with self._client(kwargs.pop("timeout", 60)) as c:
            r = c.request(method, path, headers=self._headers_json(), **kwargs)

        if r.status_code == 401 and self.refresh_token:
            self.refresh_session()
            with self._client(kwargs.get("timeout", 60) if False else 60) as c:
                r = c.request(method, path, headers=self._headers_json(), **kwargs)

        return r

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
        for name, mid in KNOWN_MODELS.items():
            if key in name or name in key:
                return mid
        raise BeginStudioError(
            f"Неизвестная модель: {model}. Доступно: {', '.join(KNOWN_MODELS)}"
        )

    # ── public API ─────────────────────────────────────────────────

    def me(self) -> dict:
        r = self._request_json("GET", "/api/auth/me", timeout=30)
        if r.status_code == 401:
            raise BeginStudioError("Сессия недействительна (401). Обнови токены.")
        r.raise_for_status()
        return self._unwrap(r.json())

    def balance(self) -> dict:
        r = self._request_json("GET", "/api/credits/balance", timeout=30)
        if r.status_code == 401:
            raise BeginStudioError("Сессия недействительна (401).")
        r.raise_for_status()
        return self._unwrap(r.json())

    def list_models(self, capability: str = "VIDEO_GENERATION") -> list:
        # public — без auth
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
        r = self._request_json("GET", f"/api/jobs/{job_id}", timeout=30)
        if r.status_code == 401:
            raise BeginStudioError("Сессия недействительна (401).")
        if r.status_code == 404:
            raise BeginStudioError(f"Джоба не найдена: {job_id}")
        r.raise_for_status()
        return self._unwrap(r.json())

    @staticmethod
    def _extract_job_from_rsc(text: str) -> Optional[dict]:
        """
        Ответ server action:
          0:{...}
          1:{"ok":true,"data":{"id":"...","status":"QUEUED",...},"status":202}
        """
        for line in text.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            # strip leading index like "1:"
            idx = line.find(":")
            if idx < 0:
                continue
            payload = line[idx + 1 :].strip()
            if not payload.startswith("{"):
                continue
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("ok") and isinstance(obj.get("data"), dict):
                data = obj["data"]
                if data.get("id"):
                    return data
        # fallback: any uuid after "id"
        m = re.search(
            r'"id"\s*:\s*"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"',
            text,
            re.I,
        )
        if m:
            return {"id": m.group(1)}
        return None


    @staticmethod
    def _parse_asset_action_response(response: httpx.Response) -> dict | None:
        """Разбирает обычный JSON и потоковый ответ Next.js RSC."""
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("ok") and isinstance(payload.get("data"), dict):
                return payload["data"]
        except Exception:
            pass

        for line in (response.text or "").splitlines():
            line = line.strip()
            if ":" not in line:
                continue
            part = line.split(":", 1)[1].strip()
            if not part.startswith("{"):
                continue
            try:
                payload = json.loads(part)
            except Exception:
                continue
            if isinstance(payload, dict) and payload.get("ok") and isinstance(payload.get("data"), dict):
                return payload["data"]
        return None

    @staticmethod
    def _safe_asset_error(value: str) -> str:
        """Удаляет из диагностических сообщений подписанные ссылки и токены."""
        value = re.sub(r"https?://\S+", "[URL_REDACTED]", str(value))
        value = re.sub(r"(?i)(begin_access_token|begin_refresh_token|csrf_token|authorization)\s*[:=]\s*[^;\s,]+", r"\1=[REDACTED]", value)
        return value[:1800]

    def upload_reference_asset(self, filename: str, mime_type: str, content: bytes, purpose: str) -> dict:
        """Пробует ограниченный набор схем создания asset; PUT выполняет только после подтверждённого ответа."""
        import traceback
        from urllib.parse import urlparse

        if not content:
            raise BeginStudioError(f"Пустой файл: {filename}")
        if purpose not in ("reference_image", "reference_video", "reference_audio"):
            raise BeginStudioError(f"Неподдерживаемая роль референса: {purpose}")

        asset_payload = {
            "fileName": filename,
            "mimeType": mime_type,
            "sizeBytes": len(content),
            "purpose": purpose,
        }
        attempts = []
        last_error = None

        try:
            # OPTIONS не создаёт ресурс. Сначала узнаём, какие методы сервер явно разрешает.
            for path in ("/api/assets/new", "/api/assets"):
                try:
                    with self._client(20) as client:
                        options = client.options(path, headers=self._headers_json())
                    allow = options.headers.get("allow", "")
                    print(
                        f"[BEGIN_ASSET_PROBE] method=OPTIONS path={path} "
                        f"http={options.status_code} allow={allow or '-'}"
                    )
                    attempts.append((path, allow))
                except Exception as probe_error:
                    safe = self._safe_asset_error(str(probe_error))
                    print(f"[BEGIN_ASSET_PROBE] method=OPTIONS path={path} error={safe}")
                    attempts.append((path, ""))

            # Перебираем только две ограниченные формы тела на известных кандидатах.
            # Если сервер вернул 405/404, повторять тот же запрос с другим JSON бессмысленно.
            candidates = (
                ("/api/assets/new", "json-array", [asset_payload]),
                ("/api/assets/new", "json-object", asset_payload),
                ("/api/assets", "json-array", [asset_payload]),
                ("/api/assets", "json-object", asset_payload),
            )

            response = None
            successful_data = None
            for path, label, body in candidates:
                try:
                    with self._client(45) as client:
                        current = client.post(path, headers=self._headers_json(), json=body)

                    if current.status_code in (401, 403) and self.refresh_token:
                        self.refresh_session()
                        with self._client(45) as client:
                            current = client.post(path, headers=self._headers_json(), json=body)

                    allow = current.headers.get("allow", "")
                    print(
                        f"[BEGIN_ASSET_PROBE] method=POST path={path} "
                        f"variant={label} http={current.status_code} "
                        f"allow={allow or '-'} content_type={current.headers.get('content-type', '-')}"
                    )

                    if 200 <= current.status_code < 300:
                        parsed = self._parse_asset_action_response(current)
                        if parsed is not None:
                            response = current
                            successful_data = parsed
                            break
                        last_error = f"{path} {label}: HTTP {current.status_code}, ответ не содержит data"
                        continue

                    body_preview = self._safe_asset_error(current.text or "")
                    last_error = f"{path} {label}: HTTP {current.status_code}; Allow={allow or '-'}; body={body_preview}"

                    # 404/405 означают, что маршрут/метод не подходит. 400/422
                    # допускают проверку следующей формы тела на том же маршруте.
                    if current.status_code in (404, 405):
                        continue
                    if current.status_code in (400, 422):
                        continue
                    if current.status_code in (401, 403):
                        break
                    if current.status_code >= 500:
                        break
                except Exception as request_error:
                    safe = self._safe_asset_error(str(request_error))
                    last_error = f"{path} {label}: {type(request_error).__name__}: {safe}"
                    print(f"[BEGIN_ASSET_PROBE] method=POST path={path} variant={label} error={safe}")

            if successful_data is None:
                summary = " | ".join(
                    f"{path} Allow={allow or '-'}" for path, allow in attempts
                )
                raise BeginStudioError(
                    "Не удалось создать ресурс ни одним проверенным способом. "
                    f"OPTIONS: {summary}. Последняя ошибка: {last_error or 'нет ответа'}. "
                    "Для точной интеграции нужен реальный запрос создания asset из Network."
                )

            data = successful_data
            asset = data.get("asset") or {}
            asset_id = asset.get("id") or data.get("asset_id")
            upload_url = data.get("upload_url")
            if not asset_id or not upload_url:
                safe_data = self._safe_asset_error(json.dumps(data, ensure_ascii=False)[:1200])
                raise BeginStudioError(
                    f"Ответ создания ресурса не содержит asset.id/upload_url: {safe_data}"
                )

            parsed_url = urlparse(upload_url)
            if parsed_url.scheme != "https" or not parsed_url.netloc:
                raise BeginStudioError("Сервер вернул некорректный адрес хранилища.")

            upload_headers = data.get("required_headers") or {"Content-Type": mime_type}
            with httpx.Client(timeout=httpx.Timeout(180, connect=30), follow_redirects=False) as storage:
                uploaded = storage.put(upload_url, content=content, headers=upload_headers)
            print(
                f"[BEGIN_ASSET_UPLOAD] storage_host={parsed_url.hostname or '-'} "
                f"http={uploaded.status_code} file={filename!r} size={len(content)}"
            )
            if uploaded.is_error:
                raise BeginStudioError(
                    f"Загрузка в хранилище завершилась HTTP {uploaded.status_code}: "
                    f"{self._safe_asset_error(uploaded.text or '')}"
                )

            check = self._request_json("GET", f"/api/assets/{asset_id}", timeout=45)
            if check.is_error:
                raise BeginStudioError(
                    f"Проверка ресурса: HTTP {check.status_code}: "
                    f"{self._safe_asset_error(check.text or '')}"
                )
            checked = self._unwrap(check.json())
            final_asset = checked.get("asset", checked)
            if final_asset.get("finalized") is False:
                raise BeginStudioError(
                    f"Ресурс ещё не finalized: {self._safe_asset_error(str(final_asset))}"
                )

            return {
                "asset_id": asset_id,
                "role": purpose,
                "asset_type": asset.get("asset_type") or {
                    "reference_image": "IMAGE",
                    "reference_video": "VIDEO",
                    "reference_audio": "AUDIO",
                }[purpose],
                "mime_type": mime_type,
            }

        except Exception as exc:
            safe = self._safe_asset_error(str(exc))
            trace = self._safe_asset_error(traceback.format_exc())
            print(
                f"[BEGIN_ASSET_UPLOAD_ERROR] file={filename!r} purpose={purpose!r} "
                f"mime={mime_type!r} size={len(content)}\n{safe}\n{trace}"
            )
            if isinstance(exc, BeginStudioError):
                raise
            raise BeginStudioError(
                f"Ошибка загрузки {filename}: {type(exc).__name__}: {safe}"
            ) from exc

    def create_video_job(
        self,
        prompt: str,
        model: str = "dreamina-seedance-2-0-fast",
        duration: int = 5,
        resolution: str = "720p",
        aspect_ratio: str = "16:9",
        fps: int = 24,
        watermark: bool = False,
        generate_audio: bool = True,
        prompt_enhancement_mode: str = "OFF",
        quote_id: str | None = None,
        reference_assets: list | None = None,
    ) -> dict:
        """Создаёт джобу. Возвращает data (id, status, ...)."""
        prompt = (prompt or "").strip()
        if not prompt:
            raise BeginStudioError("Промпт пустой.")

        if not self.access_token and self.refresh_token:
            self.refresh_session()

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

        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

        with self._client(90) as c:
            r = c.post(
                "/app/video/new",
                headers=self._headers_action(),
                content=body.encode("utf-8"),
            )

        if r.status_code in (401, 403) and self.refresh_token:
            self.refresh_session()
            with self._client(90) as c:
                r = c.post(
                    "/app/video/new",
                    headers=self._headers_action(),
                    content=body.encode("utf-8"),
                )

        if r.status_code in (401, 403):
            raise BeginStudioError(
                f"Нет доступа к созданию ({r.status_code}). Обнови токены."
            )

        text = r.text or ""
        data = self._extract_job_from_rsc(text)
        if not data or not data.get("id"):
            raise BeginStudioError(
                f"Не удалось извлечь job из ответа create.\n"
                f"HTTP {r.status_code}; Content-Type: {r.headers.get('content-type', '-')}\n"
                f"Next-Action: {self.next_action}; Router-State-Tree: отправлен\n"
                f"Ответ: {text[:4000]}"
            )
        return data

    def wait_for_job(
        self,
        job_id: str,
        timeout_sec: int = 900,
        poll: float = 5.0,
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

        raise BeginStudioError(
            f"Таймаут джобы {job_id}. Последний статус: {last_status}"
        )

    @staticmethod
    def extract_video_url(job: dict) -> Optional[str]:
        """Ищет ссылку на итоговое видео в разных вариантах структуры job API."""
        preferred = (
            "video_url", "videoUrl", "download_url", "downloadUrl",
            "output_url", "outputUrl", "file_url", "fileUrl",
            "play_url", "playUrl", "uri",
        )
        seen = set()
        candidates = []

        def walk(value: Any, parent_key: str = "") -> None:
            if isinstance(value, dict):
                # Сначала проверяем поля с наиболее вероятными именами.
                for key in preferred:
                    item = value.get(key)
                    if isinstance(item, str) and item.startswith(("https://", "http://")):
                        candidates.append((key, item))
                for key, item in value.items():
                    if isinstance(item, (dict, list)):
                        walk(item, str(key).lower())
                    elif isinstance(item, str) and item.startswith(("https://", "http://")):
                        candidates.append((str(key).lower(), item))
            elif isinstance(value, list):
                for item in value:
                    walk(item, parent_key)

        walk(job)
        # Убираем дубликаты, сохраняя порядок.
        unique = []
        for key, url in candidates:
            if url not in seen:
                seen.add(url)
                unique.append((key, url))

        # Ссылки с явной привязкой к видео/результату имеют приоритет.
        for key, url in unique:
            low = key.lower()
            if any(word in low for word in ("video", "download", "output", "play", "file")):
                return url

        # Затем — типичные прямые видеофайлы.
        for _, url in unique:
            path = url.split("?", 1)[0].lower()
            if path.endswith((".mp4", ".mov", ".webm", ".m4v")):
                return url

        # Последний вариант: поле result/output может содержать URL под общим ключом.
        for key, url in unique:
            if key in ("url", "uri", "src", "href") and not any(
                word in url.split("?", 1)[0].lower() for word in (".jpg", ".jpeg", ".png", ".webp", ".mp3", ".wav")
            ):
                return url
        return None

    @staticmethod
    def _job_shape(value: Any, depth: int = 0) -> Any:
        """Возвращает только структуру ответа, не значения токенов/URL/пользовательских данных."""
        if depth >= 6:
            return "<max-depth>"
        if isinstance(value, dict):
            return {
                str(key)[:100]: BeginStudioProvider._job_shape(item, depth + 1)
                for key, item in list(value.items())[:80]
            }
        if isinstance(value, list):
            sample = [
                BeginStudioProvider._job_shape(item, depth + 1)
                for item in value[:5]
            ]
            return {"<list_length>": len(value), "<sample>": sample}
        if value is None:
            return None
        if isinstance(value, bool):
            return "<bool>"
        if isinstance(value, (int, float)):
            return "<number>"
        if isinstance(value, str):
            return "<string>"
        return f"<{type(value).__name__}>"

    def generate_video(
        self,
        prompt: str,
        model: str = "dreamina-seedance-2-0-fast",
        duration: int = 5,
        resolution: str = "720p",
        aspect_ratio: str = "16:9",
        wait: bool = True,
        on_status: Optional[Callable[[str, dict], None]] = None,
        **kwargs,
    ) -> dict:
        created = self.create_video_job(
            prompt=prompt,
            model=model,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            **kwargs,
        )
        job_id = created["id"]
        if not wait:
            return {"id": job_id, "status": created.get("status", "CREATED"), "job": created}

        job = self.wait_for_job(job_id, on_status=on_status)
        url = self.extract_video_url(job)
        if not url:
            try:
                shape = self._job_shape(job)
                print(
                    "[BEGIN_JOB_SHAPE] "
                    + json.dumps(shape, ensure_ascii=False, separators=(",", ":"))[:12000]
                )
            except Exception as diagnostic_error:
                print(f"[BEGIN_JOB_SHAPE_ERROR] {type(diagnostic_error).__name__}")
        return {
            "id": job_id,
            "status": job.get("status"),
            "video_url": url,
            "job": job,
        }


def smoke_test() -> None:
    p = BeginStudioProvider()
    print("me:", p.me())
    print("balance:", p.balance())
    models = p.list_models()
    print("models:", [m.get("display_name") for m in models[:10]])


if __name__ == "__main__":
    smoke_test()
