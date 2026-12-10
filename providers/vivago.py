import os
import uuid
import asyncio
import hashlib
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx


class VivagoError(Exception):
    def __init__(self, message):
        # Не раскрываем пользователям внутреннее название сервиса,
        # домены инфраструктуры и адреса API в текстах ошибок.
        safe = str(message)
        safe = re.sub(r"https?://[^\s\"'<>]+", "[скрытый адрес]", safe)
        safe = re.sub(
            r"vivago|hidreamai|dev\.vivago\.ai",
            "внутренний сервис",
            safe,
            flags=re.IGNORECASE,
        )
        super().__init__(safe)


class VivagoProvider:
    BASE_URL = "https://dev.vivago.ai"
    IMAGE_PREFIX = "https://vivago-storage.hidreamai.net/image/"
    MEDIA_PREFIX = "https://vivago-media.hidreamai.net/"
    MODELS = {
        "seedance_2.0": {
            "module": "video_diffusion_seedance",
            "version": "doubao-seedance-2-0-260128",
            "max_resolution": {"480p", "720p", "1080p", "4k"},
            "max_duration": 15,
        },
        "seedance_2.0_mini": {
            "module": "video_diffusion_seedance_mini",
            "version": "doubao-seedance-2-0-mini-260615",
            "max_resolution": {"480p", "720p"},
            "max_duration": 15,
        },
        "seedance_2.5": {
            "module": "video_diffusion_seedance_2_5",
            "version": "doubao-seedance-2-5-260628",
            "max_resolution": {"480p", "720p", "1080p"},
            "max_duration": 30,
        },
    }

    def __init__(self):
        self.refresh_token = os.getenv("VIVAGO_REFRESH_TOKEN", "").strip()
        self.client = None
        self._session_ready = False
        self.ticket = None

    async def _get_client(self):
        if self.client is None:
            self.client = httpx.AsyncClient(
                base_url=self.BASE_URL,
                timeout=httpx.Timeout(90.0, connect=25.0, read=90.0, write=90.0),
                follow_redirects=True,
                headers={
                    "Origin": self.BASE_URL,
                    "Referer": self.BASE_URL + "/lens-studio",
                    "Accept": "application/json, text/plain, */*",
                    "User-Agent": "Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 Chrome/131.0.0.0 Mobile Safari/537.36",
                },
            )
        return self.client

    async def close(self):
        if self.client is not None:
            await self.client.aclose()
            self.client = None
            self._session_ready = False
            self.ticket = None

    @staticmethod
    def _unwrap(data):
        if isinstance(data, dict):
            if isinstance(data.get("data"), dict):
                return data["data"]
            return data
        return {}

    @staticmethod
    def _task_error_details(record):
        def describe(value):
            if value is None:
                return ""
            if isinstance(value, str):
                return value.strip()
            if isinstance(value, (int, float, bool)):
                return str(value)
            if isinstance(value, dict):
                parts = []
                for key in ("message", "msg", "reason", "detail", "error", "description", "code", "error_code"):
                    item = value.get(key)
                    if item not in (None, "", [], {}):
                        rendered = describe(item)
                        if rendered:
                            parts.append(f"{key}: {rendered}")
                return "; ".join(parts) or str(value)
            if isinstance(value, list):
                return "; ".join(filter(None, (describe(item) for item in value)))
            return str(value)

        details = []
        task_error = describe(record.get("error"))
        if task_error:
            details.append(f"Причина: {task_error}")

        for index, asset in enumerate(record.get("sub_assets") or [], start=1):
            if not isinstance(asset, dict):
                continue
            asset_error = describe(asset.get("error"))
            error_code = describe(asset.get("error_code"))
            if asset_error or error_code:
                part = f"Подзадача {index}"
                if error_code:
                    part += f" (код {error_code})"
                if asset_error:
                    part += f": {asset_error}"
                details.append(part)

        if not details:
            details.append("Сервис не передал описание причины в ответе status.")
        return " | ".join(details)[:1200]

    async def _ensure_session(self):
        if self._session_ready:
            return

        if not self.refresh_token:
            raise VivagoError("Не задан токен сервиса в переменных окружения хостинга.")

        client = await self._get_client()
        try:
            response = await client.get(
                "/prod-api/user/apikey2token",
                headers={"Refresh-Token": self.refresh_token},
            )
        except httpx.HTTPError as e:
            raise VivagoError(f"Не удалось обновить сессию Сервис: {e}")

        if response.is_error:
            raise VivagoError(
                f"Сервис не принял refresh token (HTTP {response.status_code}). "
                "Проверь переменную токен сервиса; сам токен не отправляй в чат."
            )

        try:
            body = response.json()
        except ValueError:
            raise VivagoError(
                "Сервис вернул неожиданный ответ при обновлении сессии. "
                f"HTTP {response.status_code}, тип ответа: {response.headers.get('content-type', 'unknown')}."
            )

        if not isinstance(body, dict) or body.get("code") != 0:
            message = body.get("message") or body.get("msg") or "ошибка авторизации"
            raise VivagoError(f"Сервис отклонил обновление сессии: {str(message)[:300]}")

        result = body.get("result")
        ticket = result.get("token") if isinstance(result, dict) else None
        if not isinstance(ticket, str) or not ticket.strip():
            raise VivagoError(
                "Сервис принял refresh token, но не вернул временный ticket "
                "в ожидаемом поле result.token. Проверь актуальность refresh token."
            )

        # Refresh-Token нельзя использовать как Bearer: API возвращает
        # отдельный временный ticket, который и требуется для всех запросов.
        # Не добавляем Bearer в общие headers клиента: тот же клиент
        # обращается к внешнему CDN, где этот токен не является авторизацией.
        # Передаём ticket только запросам к API через _api().
        self.ticket = ticket.strip()
        self._session_ready = True

    async def _api(self, method, path, **kwargs):
        await self._ensure_session()
        client = await self._get_client()

        headers = dict(kwargs.pop("headers", {}) or {})
        if self.ticket:
            headers["Authorization"] = f"Bearer {self.ticket}"
        kwargs["headers"] = headers

        try:
            response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise VivagoError(f"Ошибка соединения с сервисом: {e}")

        if response.status_code == 401:
            self._session_ready = False
            raise VivagoError(
                "Сессия Сервис истекла или не обновилась (HTTP 401). "
                "Проверь refresh token в ENV."
            )

        if response.is_error:
            detail = response.text[:900]
            raise VivagoError(f"HTTP-ошибка сервиса {response.status_code}: {detail}")

        try:
            body = response.json()
        except ValueError:
            raise VivagoError(
                f"Сервис вернул не JSON для {path}: {response.text[:300]}"
            )

        if isinstance(body, dict) and body.get("code") not in (None, 0, 200, "0", "200"):
            message = body.get("message") or body.get("msg") or str(body.get("code"))
            raise VivagoError(f"Ошибка API сервиса: {str(message)[:700]}")

        return body

    async def check_session(self):
        filename = f"vivago_session_check_{uuid.uuid4().hex}.jpg"
        body = await self._api(
            "GET",
            "/prod-api/user/google_key/hidreamai-image",
            params={"filename": filename, "content_type": "image/jpeg"},
        )
        data = self._unwrap(body)
        url = data.get("result") or body.get("result")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise VivagoError(
                "Токен принят, но Сервис не выдал URL загрузки. "
                f"Ответ: {str(body)[:500]}"
            )
        return True

    async def _upload(self, attachment, media_type):
        content = await attachment.read()
        if not content:
            raise VivagoError(f"Файл {attachment.filename} пустой.")

        suffix = Path(attachment.filename).suffix.lower()
        if not suffix:
            suffix = {
                "image": ".jpg",
                "video": ".mp4",
                "audio": ".mp3",
            }[media_type]

        content_type = attachment.content_type or {
            "image": "image/jpeg",
            "video": "video/mp4",
            "audio": "audio/mpeg",
        }[media_type]

        # В Vivago ID изображения — не обычное имя файла:
        # JPEG: j_<id>.jpg, PNG: p_<id>.png.
        # Префикс является частью ключа GCS, поэтому его нельзя опускать.
        image_suffix = None
        if media_type == "image":
            if suffix in (".jpg", ".jpeg") or content_type == "image/jpeg":
                filename = f"j_{uuid.uuid4().hex}"
                image_suffix = ".jpg"
            elif suffix == ".png" or content_type == "image/png":
                filename = f"p_{uuid.uuid4().hex}"
                image_suffix = ".png"
            else:
                raise VivagoError(
                    f"Формат изображения {suffix or content_type} пока не поддерживается. "
                    "Используй JPG или PNG."
                )
        else:
            filename = f"vivago_{uuid.uuid4().hex}{suffix}"

        # Vivago выдаёт изображениям отдельный GCS bucket.
        # Для видео и аудио используется hidreamai-media.
        storage_bucket = "hidreamai-image" if media_type == "image" else "hidreamai-media"
        credentials = await self._api(
            "GET",
            f"/prod-api/user/google_key/{storage_bucket}",
            params={"filename": filename, "content_type": content_type},
        )

        credential_data = self._unwrap(credentials)
        upload_url = credential_data.get("result") or credentials.get("result")
        if not isinstance(upload_url, str) or not upload_url.startswith("https://"):
            raise VivagoError(
                "Сервис не вернул URL загрузки файла. "
                f"Ответ credentials: {str(credentials)[:500]}"
            )

        client = await self._get_client()
        try:
            upload_response = await client.put(
                upload_url,
                content=content,
                headers={"Content-Type": content_type},
                timeout=httpx.Timeout(180.0, connect=30.0, read=180.0, write=180.0),
            )
        except httpx.HTTPError as e:
            raise VivagoError(f"Не удалось загрузить {attachment.filename}: {e}")

        if upload_response.is_error:
            raise VivagoError(
                f"Ошибка загрузки {attachment.filename}: HTTP "
                f"{upload_response.status_code} {upload_response.text[:300]}"
            )

        # Публичные адреса ассетов используют разные CDN-префиксы:
        # изображения — image/, видео и аудио — media host.
        public_url = (
            self.IMAGE_PREFIX + filename + image_suffix
            if media_type == "image"
            else self.MEDIA_PREFIX + filename
        )
        expected_prefix = {
            "image": "image/",
            "video": "video/",
            "audio": "audio/",
        }[media_type]
        original_size = len(content)
        original_sha256 = hashlib.sha256(content).hexdigest()

        # CDN может обновляться с задержкой после PUT в хранилище.
        # Повторно проверяем именно публичный адрес, который затем получает
        # генератор; не отправляем задачу, пока файл не читается извне.
        verify_response = None
        verify_error = None
        for attempt, delay in enumerate((0, 1, 2, 4, 6), start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                verify_response = await client.get(
                    public_url,
                    follow_redirects=True,
                    headers={"Cache-Control": "no-cache"},
                    timeout=httpx.Timeout(90.0, connect=20.0, read=90.0),
                )
                if verify_response.is_success and verify_response.content:
                    break
            except httpx.HTTPError as e:
                verify_error = type(e).__name__

        if verify_response is None:
            raise VivagoError(
                f"Файл {attachment.filename} загружен, но CDN не ответил "
                f"после повторных проверок ({verify_error or 'ошибка соединения'}). "
                "Генерация не запускалась."
            )

        verify_status = verify_response.status_code
        verify_type = verify_response.headers.get("content-type", "").lower()
        verify_size = len(verify_response.content)
        expected_type = f"{media_type}/"
        accepted_generic = verify_type.startswith(("application/octet-stream", "binary/octet-stream"))

        if verify_response.is_error or not verify_size:
            try:
                verify_detail = verify_response.text[:500].strip()
            except Exception:
                verify_detail = ""
            if not verify_detail:
                verify_detail = "тело ответа пустое"
            raise VivagoError(
                f"Файл {attachment.filename} загружен, но ссылка недоступна "
                f"после повторных проверок (HTTP {verify_status}, "
                f"тип {verify_type or 'не указан'}, {verify_size} байт). "
                f"Ответ сервера: {verify_detail}. Генерация не запускалась."
            )

        if not (verify_type.startswith(expected_type) or accepted_generic):
            raise VivagoError(
                f"Файл {attachment.filename} вернулся с неподходящим типом "
                f"({verify_type or 'не указан'}; ожидался {expected_prefix}). "
                "Генерация остановлена до отправки запроса."
            )

        verified_sha256 = hashlib.sha256(verify_response.content).hexdigest()
        if verify_size != original_size or verified_sha256 != original_sha256:
            raise VivagoError(
                f"Проверка загрузки {attachment.filename} не пройдена: "
                f"исходник {original_size} байт / SHA-256 {original_sha256[:16]}, "
                f"CDN {verify_size} байт / SHA-256 {verified_sha256[:16]}. "
                "Файл на CDN отличается от исходного; генерация не запускалась."
            )

        # Проверяем поддержку HTTP Range без скачивания всего файла повторно.
        # Ответ 206 означает, что CDN корректно обслуживает частичный запрос.
        range_status = "unknown"
        range_header = ""
        if media_type == "video":
            try:
                async with client.stream(
                    "GET",
                    public_url,
                    follow_redirects=True,
                    headers={
                        "Range": "bytes=0-0",
                        "Cache-Control": "no-cache",
                    },
                    timeout=httpx.Timeout(30.0, connect=15.0, read=20.0),
                ) as range_response:
                    range_status = str(range_response.status_code)
                    range_header = range_response.headers.get("content-range", "")
                    if range_response.status_code == 206:
                        await range_response.aread()
            except httpx.HTTPError as e:
                range_status = type(e).__name__

        print(
            "[Vivago upload check] "
            f"type={media_type} filename={filename} "
            f"size={original_size} sha256={original_sha256} "
            f"cdn_status={verify_status} cdn_type={verify_type or 'unknown'} "
            f"cdn_size={verify_size} hash_match=true "
            f"range_status={range_status} content_range={range_header or 'none'}"
        )

        return public_url

    @staticmethod
    def _source_id_from_public_url(public_url, media_type):
        """Преобразует CDN URL в sourceId в формате, который ждёт Studio API."""
        try:
            filename = Path(urlparse(public_url).path).name
        except Exception:
            return None
        if not filename:
            return None

        if media_type == "image":
            if not re.match(r"^(?:j_|p_|w_)", filename):
                return None
            return re.sub(r"\.(?:jpe?g|png|gif|webp|avif)$", "", filename, flags=re.IGNORECASE)

        if media_type == "video":
            return filename if filename.lower().endswith((".mp4", ".mov")) else None

        if media_type == "audio":
            return filename if filename.lower().endswith((".mp3", ".mpeg", ".wav", ".m4a")) else None

        return None

    @staticmethod
    def _generation_diagnostics(record, task_id):
        lines = [
            f"ID задачи: `{task_id}`",
            f"Статус: `{record.get('status', 'unknown')}`",
            f"Поля ответа: {', '.join(sorted(record.keys()))[:350]}",
        ]
        progress = record.get("progress")
        if isinstance(progress, (int, float)):
            lines.append(f"Прогресс: {progress}")

        assets = record.get("sub_assets") or []
        lines.append(f"Количество sub_assets: {len(assets)}")
        for index, asset in enumerate(assets[:3], start=1):
            if not isinstance(asset, dict):
                lines.append(f"Файл {index}: тип {type(asset).__name__}")
                continue
            lines.append(
                f"Файл {index}: status={asset.get('status')}, "
                f"error_code={asset.get('error_code')}, "
                f"content_id={'есть' if asset.get('content_id') else 'нет'}, "
                f"media_type={type(asset.get('media')).__name__}, "
                f"media_keys={','.join(sorted(asset.get('media', {}).keys()))[:180] if isinstance(asset.get('media'), dict) else '-'}, "
                f"task_completion_type={type(asset.get('task_completion')).__name__}"
            )
        return "\n".join(lines)[:1000]

    async def get_task_status(self, task_id):
        task_id = str(task_id).strip()
        if not task_id:
            raise VivagoError("Не указан ID задачи.")

        body = await self._api(
            "POST",
            "/api/agent/v1/studio/status",
            json={"task_id_list": [task_id]},
        )
        status_data = body.get("data", body) if isinstance(body, dict) else body
        if isinstance(status_data, dict):
            records = status_data.get("list") or status_data.get("tasks") or []
        else:
            records = status_data if isinstance(status_data, list) else []

        if not records or not isinstance(records[0], dict):
            raise VivagoError(
                f"Сервис не нашёл задачу {task_id}. Ответ: {str(body)[:700]}"
            )
        return records[0]

    @staticmethod
    def _find_video_url(*sources):
        """Ищет ссылку на видео во всех вложенных полях ответа Сервис."""
        candidates = []
        seen = set()
        url_pattern = re.compile(r"https?://\S+", re.IGNORECASE)
        video_ext = (".mp4", ".mov", ".webm", ".m4v", ".mkv")
        image_ext = (".jpg", ".jpeg", ".png", ".webp", ".gif")

        def walk(value, key="", depth=0):
            if depth > 12:
                return
            if isinstance(value, dict):
                for child_key, child in value.items():
                    walk(child, str(child_key).lower(), depth + 1)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    walk(child, key, depth + 1)
            elif isinstance(value, str):
                for match in url_pattern.findall(value):
                    url = match.rstrip(".,);]")
                    if url in seen:
                        continue
                    seen.add(url)
                    parsed = urlparse(url)
                    path = parsed.path.lower()
                    if path.endswith(image_ext):
                        continue
                    score = 0
                    if any(word in key for word in ("url", "download", "video", "media", "file", "asset", "content", "output", "result")):
                        score += 10
                    if path.endswith(video_ext):
                        score += 12
                    if any(word in path for word in ("/video", "/media", "/download", "/file", "/asset")):
                        score += 4
                    if parsed.scheme == "https":
                        score += 1
                    candidates.append((score, url))

        for source in sources:
            walk(source)

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    @staticmethod
    def _direct_media_url(*assets):
        """Берёт прямой URL готового видео из media.main_url."""
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            media = asset.get("media")
            if isinstance(media, dict):
                for key in ("main_url", "mainUrl", "url", "video_url", "videoUrl"):
                    value = media.get(key)
                    if isinstance(value, str) and value.startswith("https://"):
                        return value
        return None

    async def download_completed_video(self, task_id):
        record = await self.get_task_status(task_id)
        sub_assets = record.get("sub_assets") or []
        ready = [
            item for item in sub_assets
            if isinstance(item, dict)
            and item.get("content_id")
            and item.get("status") in (1, "1", "approved", "completed", "success")
        ]
        # Сервис может пометить sub_asset статусом -1, даже когда
        # родительская задача completed и content_id уже выдан.
        if not ready and str(record.get("status", "")).lower() in ("completed", "2"):
            ready = [
                item for item in sub_assets
                if isinstance(item, dict) and item.get("content_id")
            ]
        if not ready:
            diagnostics = [
                f"status={item.get('status')}, error_code={item.get('error_code')}"
                for item in sub_assets if isinstance(item, dict)
            ]
            raise VivagoError(
                "У задачи пока нет доступного видео. "
                f"Статус задачи: {record.get('status', 'unknown')}; "
                f"подзадачи: {'; '.join(diagnostics)[:500]}"
            )

        content_id = ready[0].get("content_id")
        download = await self._api(
            "GET",
            "/api/gw/v2/downloads/media",
            params={
                "content_id": content_id,
                "media_type": "video",
                "product": "agent",
            },
        )
        url = (
            self._direct_media_url(*ready)
            or self._find_video_url(download, record, sub_assets, ready)
        )
        if not url:
            raise VivagoError(
                "Задача готова, но ссылка не найдена ни в одном поле ответа Сервис. "
                f"Ответ download: {str(download)[:700]} "
                f"Ответ status: {str(record)[:500]}"
            )

        client = await self._get_client()
        try:
            response = await client.get(
                url,
                follow_redirects=True,
                timeout=httpx.Timeout(240.0, connect=30.0, read=240.0),
            )
            response.raise_for_status()
        except httpx.HTTPError as e:
            raise VivagoError(f"Не удалось скачать готовое видео: {e}")
        if not response.content:
            raise VivagoError("Сервис вернул пустой видеофайл.")
        return response.content

    async def generate_video(
        self,
        prompt,
        model_id,
        mode,
        duration,
        resolution,
        aspect_ratio,
        generate_audio,
        images=None,
        videos=None,
        audios=None,
        on_status=None,
    ):
        images = images or []
        videos = videos or []
        audios = audios or []

        if model_id not in self.MODELS:
            raise VivagoError("Неизвестная модель Seedance.")
        if mode not in ("text_to_video", "reference", "keyframes", "edit", "extend"):
            raise VivagoError("Неизвестный режим генерации.")
        if not prompt.strip():
            raise VivagoError("Промпт не может быть пустым.")
        model = self.MODELS[model_id]
        if not 4 <= duration <= model["max_duration"]:
            raise VivagoError(
                f"Для выбранной модели длительность должна быть от 4 до {model['max_duration']} секунд."
            )

        if resolution not in model["max_resolution"]:
            raise VivagoError(
                "Для выбранной модели недоступно это качество. "
                + ("Seedance 2.0 mini поддерживает максимум 720p." if model_id.endswith("_mini") else "")
            )

        if len(images) > 9 or len(videos) > 3 or len(audios) > 3:
            raise VivagoError("В этой команде доступно до 9 изображений, 3 видео и 3 аудио-референсов.")
        if mode == "text_to_video" and (images or videos or audios):
            raise VivagoError("Режим Text-to-Video не принимает вложения. Убери изображения, видео и аудио.")
        if mode == "keyframes" and (not 1 <= len(images) <= 2 or videos or audios):
            raise VivagoError("Режим keyframes требует 1–2 изображения и не принимает видео/аудио.")
        if mode == "edit" and (not 1 <= len(videos) <= 3 or audios):
            raise VivagoError(
                "Режим Edit требует 1–3 исходных видео, допускает до 9 изображений "
                "и пока не принимает аудио-референсы."
            )
        if mode == "extend" and (not 1 <= len(videos) <= 3 or images or audios):
            raise VivagoError("Режим Extend требует 1–3 видео и не принимает другие референсы.")
        if mode == "reference" and model_id != "seedance_2.5" and audios and not (images or videos):
            raise VivagoError("Для аудио-референсов Seedance 2.0 нужно добавить хотя бы одно изображение или видео.")

        all_files = [(x, "image") for x in images] + [(x, "video") for x in videos] + [(x, "audio") for x in audios]
        for attachment, media_type in all_files:
            if attachment.size > 20 * 1024 * 1024:
                raise VivagoError(f"{attachment.filename}: максимальный размер одного файла — 20 МБ.")
            content_type = attachment.content_type or ""
            if not content_type.startswith(media_type + "/"):
                raise VivagoError(f"{attachment.filename}: ожидается файл типа {media_type}.")

        # API генерации принимает sourceId, а не публичный CDN URL.
        # Для image расширение удаляется (j_<id>, p_<id>), для video/audio
        # оно остаётся частью sourceId (например, vivago_<id>.mp4).
        uploaded = {"image": [], "video": [], "audio": []}
        for attachment, media_type in all_files:
            public_url = await self._upload(attachment, media_type)
            source_id = self._source_id_from_public_url(public_url, media_type)
            if not source_id:
                raise VivagoError(
                    f"Файл {attachment.filename} загружен, но не удалось "
                    "получить идентификатор референса. Генерация не запускалась."
                )
            uploaded[media_type].append(source_id)
            if media_type == "video":
                print(
                    "[Vivago source reference] "
                    f"filename={Path(urlparse(public_url).path).name} "
                    f"source_id={source_id} "
                    f"source_id_has_extension={Path(source_id).suffix.lower() in ('.mp4', '.mov')}"
                )

        custom_params = {"generate_audio": bool(generate_audio)}
        if mode in ("edit", "extend"):
            custom_params["omni_reference_task_type"] = mode
        elif mode == "keyframes":
            custom_params["is_keyframe"] = True

        payload = {
            "project_id": None,
            "creation_type": "video",
            "refine_enabled": False,
            "module": model["module"],
            "version": model["version"],
            "prompt": prompt.strip(),
            "images": uploaded["image"],
            "videos": uploaded["video"],
            "audios": uploaded["audio"],
            "template_id": "",
            "style": "default",
            # В текущем endpoint Vivago фактически инвертирует ориентацию
            # относительно выбранного значения. Компенсируем это здесь,
            # чтобы выбранный пользователем формат совпадал с результатом.
            "wh_ratio": {
                "9:16": "16:9",
                "16:9": "9:16",
            }.get(aspect_ratio, aspect_ratio),
            "params": {
                "mode": resolution,
                "duration": duration,
                "batch_size": 1,
                "custom_params": custom_params,
            },
        }

        generated = await self._api(
            "POST",
            "/api/agent/v1/studio/generate",
            json=payload,
            timeout=httpx.Timeout(120.0, connect=30.0, read=120.0, write=120.0),
        )
        data = self._unwrap(generated)
        task_id = data.get("task_id") or generated.get("task_id")
        if not task_id:
            raise VivagoError(f"Сервис не вернул task_id: {str(generated)[:700]}")

        if on_status:
            await on_status("Запрос принят Сервис. Ожидаем генерацию…")

        deadline = asyncio.get_running_loop().time() + 600
        last_status = None
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(5)
            status_body = await self._api(
                "POST",
                "/api/agent/v1/studio/status",
                json={"task_id_list": [task_id]},
            )
            status_data = status_body.get("data", status_body)
            if isinstance(status_data, dict):
                records = status_data.get("list") or status_data.get("tasks") or []
            else:
                records = status_data if isinstance(status_data, list) else []

            record = records[0] if records and isinstance(records[0], dict) else {}
            status = str(record.get("status", "generating")).lower()
            if on_status:
                diagnostic = self._generation_diagnostics(record, task_id)
                await on_status(
                    f"Статус сервисом: {status}\n{diagnostic}",
                    record.get("progress"),
                )
            last_status = status

            sub_assets = record.get("sub_assets") or []
            ready = [
                item for item in sub_assets
                if isinstance(item, dict)
                and item.get("content_id")
                and item.get("status") in (1, "1", "approved", "completed", "success")
            ]
            if not ready and status in ("completed", "2"):
                ready = [
                    item for item in sub_assets
                    if isinstance(item, dict) and item.get("content_id")
                ]
            if ready:
                media = ready[0]
                content_id = media.get("content_id")
                download = await self._api(
                    "GET",
                    "/api/gw/v2/downloads/media",
                    params={
                        "content_id": content_id,
                        "media_type": "video",
                        "product": "agent",
                    },
                )
                url = (
                    self._direct_media_url(*ready)
                    or self._find_video_url(download, record, sub_assets, ready)
                )
                if not url:
                    asset_diagnostic = self._generation_diagnostics(record, task_id)
                    asset = ready[0]
                    media = asset.get("media")
                    media_keys = ", ".join(sorted(media.keys())) if isinstance(media, dict) else type(media).__name__
                    raise VivagoError(
                        "Задача завершилась, но ссылка не найдена ни в одном поле ответа Сервис. "
                        f"\\nДиагностика: {asset_diagnostic}"
                        f"\\ncontent_id: {str(content_id)[:120]}"
                        f"\\nmedia: {media_keys}"
                        f"\\nОтвет download: {str(download)[:500]}"
                        f"\\nОтвет status: {str(record)[:500]}"
                    )
                client = await self._get_client()
                try:
                    file_response = await client.get(
                        url,
                        follow_redirects=True,
                        timeout=httpx.Timeout(240.0, connect=30.0, read=240.0),
                    )
                    file_response.raise_for_status()
                except httpx.HTTPError as e:
                    raise VivagoError(f"Не удалось скачать готовое видео: {e}")
                if not file_response.content:
                    raise VivagoError("Сервис вернул пустой видеофайл.")
                return file_response.content

            if status in ("3", "failed", "rejected", "moderated"):
                details = self._task_error_details(record)
                raise VivagoError(
                    f"Сервис завершил задачу со статусом «{status}». {details}"
                )

        raise VivagoError(f"Истекло ожидание Сервис (10 минут). ID задачи: {task_id}")
