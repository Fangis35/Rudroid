import os
import asyncio
from urllib.parse import urlparse

import httpx


class VideoGenError(Exception):
    pass


class VideoGenProvider:
    BASE_URL = "https://api-dev.playcut.ai/api/v1"

    def __init__(self):
        self.api_key = os.getenv("PLAYCUT_API_KEY", "").strip()
        self.base_url = os.getenv("PLAYCUT_API_BASE_URL", self.BASE_URL).rstrip("/")

    def _headers(self):
        if not self.api_key:
            raise VideoGenError("Генератор временно не настроен.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    @staticmethod
    def _data(payload):
        if not isinstance(payload, dict):
            raise VideoGenError("Сервис вернул некорректный ответ.")
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise VideoGenError("Сервис вернул некорректный ответ.")
        return data

    async def _tool(self, client, name, body):
        try:
            response = await client.post(
                f"/tools/{name}/execute",
                json=body,
            )
            if response.is_error:
                status = response.status_code
                # Never expose raw provider responses, URLs, or credentials in Discord.
                safe_errors = {
                    400: "Сервер отклонил параметры запроса (400). Возможно, выбранная модель не поддерживает эти настройки.",
                    401: "Ключ доступа не принят (401). Проверь PLAYCUT_API_KEY в переменных окружения.",
                    403: "У ключа нет доступа к выбранному рабочему пространству (403).",
                    404: "Запрошенная операция не найдена (404). Проверь адрес API и доступность операции.",
                    429: "Превышен лимит запросов или одновременных генераций (429).",
                    501: "Эта операция пока не подключена на сервере (501).",
                }
                message = safe_errors.get(
                    status,
                    f"Сервер вернул ошибку HTTP {status}.",
                )
                print(f"Video generation request failed: tool={name}, status={status}")
                raise VideoGenError(message)
            return self._data(response.json())
        except httpx.TimeoutException:
            raise VideoGenError("Истекло время ожидания ответа.")
        except httpx.HTTPError:
            raise VideoGenError("Не удалось связаться с сервисом генерации.")
        except ValueError:
            raise VideoGenError("Сервис вернул некорректный ответ.")

    async def check_workspace(self):
        """Check API key/workspace access without starting a paid generation."""
        timeout = httpx.Timeout(30.0, connect=10.0)
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                headers=self._headers(),
                timeout=timeout,
                follow_redirects=True,
            ) as client:
                response = await client.post(
                    "/tools/get-current-workspace/execute",
                    json={},
                )
                if response.is_error:
                    raw_body = response.text[:1600]
                    if self.api_key:
                        raw_body = raw_body.replace(self.api_key, "[СКРЫТО]")
                    print(
                        "VideoGen workspace check failed: "
                        f"status={response.status_code}; "
                        f"body={raw_body[:1200]}"
                    )
                    return {
                        "ok": False,
                        "http_status": response.status_code,
                        "response_body": raw_body[:1200] or "(пустое тело ответа)",
                        "content_type": response.headers.get("content-type", "не указан"),
                        "api_endpoint": self.base_url,
                    }

                try:
                    payload = response.json()
                except ValueError:
                    raw_body = response.text[:1200]
                    if self.api_key:
                        raw_body = raw_body.replace(self.api_key, "[СКРЫТО]")
                    return {
                        "ok": True,
                        "http_status": response.status_code,
                        "response_body": raw_body,
                        "content_type": response.headers.get("content-type", "не указан"),
                        "api_endpoint": self.base_url,
                        "workspace": {},
                    }

                data = self._data(payload)
                workspace = data.get("workspace", data)
                if not isinstance(workspace, dict):
                    workspace = {}
                return {
                    "ok": True,
                    "http_status": response.status_code,
                    "workspace": {
                        "id": workspace.get("id") or workspace.get("workspaceId"),
                        "name": workspace.get("name") or workspace.get("title"),
                    },
                }
        except httpx.TimeoutException:
            raise VideoGenError("Истекло время ожидания проверки доступа.")
        except httpx.HTTPError:
            raise VideoGenError("Не удалось подключиться к API для проверки доступа.")

    async def generate_video(
        self,
        prompt,
        model,
        duration,
        aspect_ratio,
        resolution,
        image_asset_id=None,
        audio_asset_id=None,
        negative_prompt="",
        seed=-1,
        on_status=None,
    ):
        if not prompt or not prompt.strip():
            raise VideoGenError("Промпт не может быть пустым.")
        if duration not in range(4, 16):
            raise VideoGenError("Длительность должна быть от 4 до 15 секунд.")
        if resolution not in ("480p", "720p"):
            raise VideoGenError("Доступное качество: 480p или 720p.")
        if aspect_ratio not in ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9"):
            raise VideoGenError("Неподдерживаемое соотношение сторон.")

        image_asset_id = (image_asset_id or "").strip()
        audio_asset_id = (audio_asset_id or "").strip()
        if audio_asset_id and not image_asset_id:
            raise VideoGenError("Аудиореференс можно добавить только вместе с изображением.")

        timeout = httpx.Timeout(90.0, connect=25.0, read=90.0, write=90.0)
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                headers=self._headers(),
                timeout=timeout,
                follow_redirects=True,
            ) as client:
                session = await self._tool(
                    client, "create-session", {"title": "Video generation"}
                )
                worker_id = session.get("sessionId") or session.get("workerId")
                if not worker_id:
                    raise VideoGenError("Не удалось создать сессию генерации.")

                payload = {
                    "workerId": worker_id,
                    "prompt": prompt.strip(),
                    "negativePrompt": negative_prompt.strip(),
                    "model": model,
                    "aspectRatio": aspect_ratio,
                    "resolution": resolution,
                    "durationSeconds": duration,
                    "personGeneration": "allow_all",
                }
                if image_asset_id:
                    payload["imageAssetId"] = image_asset_id
                    payload["personGeneration"] = "allow_adult"
                if audio_asset_id:
                    payload["audioAssetId"] = audio_asset_id
                if isinstance(seed, int) and seed >= 0:
                    payload["seed"] = seed

                tool_name = (
                    "generate-video-from-image"
                    if image_asset_id
                    else "generate-video-from-text"
                )
                task = await self._tool(client, tool_name, payload)
                task_id = task.get("taskId")
                if not task_id:
                    raise VideoGenError("Задача не была создана.")

                deadline = asyncio.get_running_loop().time() + 1200
                last_status = None
                asset_ids = []

                while asyncio.get_running_loop().time() < deadline:
                    status_data = await self._tool(
                        client, "get-task-status", {"taskId": task_id}
                    )
                    status = str(status_data.get("status", "PENDING")).upper()
                    if status != last_status and on_status:
                        await on_status(status)
                    last_status = status

                    if status in ("FAILED", "CANCELLED", "ERROR"):
                        raise VideoGenError("Генерация не завершилась. Попробуй изменить запрос.")
                    if status in ("COMPLETED", "SUCCEEDED", "SUCCESS"):
                        output = status_data.get("output") or {}
                        if isinstance(output, dict):
                            asset_ids = output.get("assetIds") or []
                        if not asset_ids:
                            asset_id = status_data.get("assetId")
                            if asset_id:
                                asset_ids = [asset_id]
                        break
                    await asyncio.sleep(5)
                else:
                    raise VideoGenError("Время ожидания генерации истекло.")

                if not asset_ids:
                    raise VideoGenError("Генерация завершена, но файл не найден.")

                download = await self._tool(
                    client, "download-asset", {"assetId": asset_ids[0]}
                )
                download_url = download.get("url") or download.get("downloadUrl")
                if not isinstance(download_url, str):
                    raise VideoGenError("Не удалось получить готовый файл.")
                parsed = urlparse(download_url)
                if parsed.scheme != "https" or not parsed.netloc:
                    raise VideoGenError("Получен некорректный адрес файла.")

                # Signed download URLs are fetched without forwarding the API key.
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(240.0, connect=30.0),
                    follow_redirects=True,
                ) as download_client:
                    file_response = await download_client.get(download_url)
                if file_response.is_error or not file_response.content:
                    raise VideoGenError("Не удалось скачать готовое видео.")
                return file_response.content

        except VideoGenError:
            raise
        except httpx.TimeoutException:
            raise VideoGenError("Истекло время ожидания генерации.")
        except httpx.HTTPError:
            raise VideoGenError("Ошибка соединения при получении видео.")
        except Exception:
            raise VideoGenError("Не удалось завершить генерацию.")
