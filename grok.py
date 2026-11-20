
import os
import time
import httpx

from pathlib import Path
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BASE_URL = "https://anymodel.org/v1"
MODEL = "xai/grok-imagine-video"

MAX_VIDEO_SIZE = 24 * 1024 * 1024


class GrokError(Exception):
    pass


class GrokProvider:

    def __init__(self):
        self.api_key = os.getenv("ANYMODEL_API_KEY")

        if not self.api_key:
            raise GrokError("ANYMODEL_API_KEY не найден в .env")

    def _find_value(self, data, names):
        if isinstance(data, dict):
            for name in names:
                value = data.get(name)
                if isinstance(value, str) and value:
                    return value

            for value in data.values():
                result = self._find_value(value, names)
                if result:
                    return result

        elif isinstance(data, list):
            for item in data:
                result = self._find_value(item, names)
                if result:
                    return result

        return None

    def _download_video(self, client, url):
        try:
            response = client.get(
                url,
                follow_redirects=True,
                timeout=180
            )

            if response.status_code != 200:
                raise GrokError(
                    f"Скачивание HTTP {response.status_code}: "
                    f"{response.text[:500]}"
                )

            video_bytes = response.content

            if not video_bytes:
                raise GrokError("Сервер вернул пустое видео.")

            if len(video_bytes) > MAX_VIDEO_SIZE:
                raise GrokError(
                    "Видео больше 24 МБ. "
                    "Discord не сможет отправить его этим способом."
                )

            return video_bytes

        except GrokError:
            raise
        except Exception as e:
            raise GrokError(
                f"Не удалось скачать видео: {e}"
            ) from e

    def generate_video(
        self,
        prompt,
        duration=5,
        aspect_ratio="16:9",
        image_urls=None
    ):
        duration = int(duration)

        if not 1 <= duration <= 10:
            raise GrokError("Длительность должна быть от 1 до 10 секунд.")

        if aspect_ratio not in ("9:16", "16:9"):
            raise GrokError("Формат должен быть 9:16 или 16:9.")

        image_urls = image_urls or []

        if len(image_urls) > 3:
            raise GrokError("Максимум 3 фотографии.")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

        payload = {
            "model": MODEL,
            "prompt": prompt,
            "duration": duration,
            "aspect_ratio": aspect_ratio,
            "resolution": "480p"
        }

        if image_urls:
            # Формат images нужно сверить с поддержкой модели AnyModel.
            payload["reference_images"] = [
    {"url": url}
    for url in image_urls
]

        try:
            with httpx.Client(timeout=120) as client:

                # Создание генерации
                response = client.post(
                    f"{BASE_URL}/videos/generations",
                    headers=headers,
                    json=payload
                )

                if response.status_code not in (200, 201, 202):
                    raise GrokError(
                        f"Создание HTTP {response.status_code}: "
                        f"{response.text[:1000]}"
                    )

                data = response.json()

                # Иногда API возвращает готовую ссылку сразу
                video_url = self._find_value(
                    data,
                    ("video_url", "result_url", "url")
                )

                if video_url and video_url.startswith("http"):
                    return self._download_video(client, video_url)

                task_id = self._find_value(
                    data,
                    ("task_id", "request_id", "id")
                )

                if not task_id:
                    raise GrokError(
                        "API не вернул ID задачи: "
                        f"{str(data)[:1000]}"
                    )

                # Ожидание результата
                deadline = time.monotonic() + 900

                while time.monotonic() < deadline:

                    time.sleep(5)

                    result = client.get(
                        f"{BASE_URL}/videos/{task_id}",
                        headers=headers,
                        timeout=60
                    )

                    # HTTP 202 означает, что задача ещё выполняется.
                    if result.status_code not in (200, 202):
                        raise GrokError(
                            f"Проверка HTTP {result.status_code}: "
                            f"{result.text[:1000]}"
                        )

                    try:
                        task = result.json()
                    except Exception:
                        continue

                    status = str(
                        self._find_value(
                            task,
                            ("status", "state")
                        ) or "pending"
                    ).lower()

                    progress = self._find_value(
                        task,
                        ("progress",)
                    )

                    print(
                        f"Grok: status={status}, "
                        f"progress={progress}"
                    )

                    if status in (
                        "pending",
                        "queued",
                        "processing",
                        "in_progress",
                        "running",
                        "submitted",
                        "not_start"
                    ):
                        continue

                    if status in (
                        "failed",
                        "failure",
                        "error",
                        "cancelled",
                        "canceled",
                        "expired"
                    ):
                        raise GrokError(
                            f"Генерация не удалась: {str(task)[:1000]}"
                        )

                    if status in (
                        "completed",
                        "success",
                        "succeeded",
                        "done"
                    ):
                        video_url = self._find_value(
                            task,
                            ("video_url", "result_url", "url")
                        )

                        if not video_url:
                            raise GrokError(
                                "Задача завершена, но ссылка на видео "
                                f"не найдена: {str(task)[:1000]}"
                            )

                        return self._download_video(
                            client,
                            video_url
                        )

                raise GrokError(
                    "Ожидание видео превысило 15 минут. "
                    "Проверь статус задачи в аккаунте AnyModel."
                )

        except GrokError:
            raise
        except Exception as e:
            raise GrokError(str(e)) from e
