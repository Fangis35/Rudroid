
import os
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BASE_URL = "https://dddai.dev/v1"
MODEL = "doubao-seedance-2.0-mini"


class DDDAIError(Exception):
    pass


class DDDAIProvider:

    def __init__(self):
        self.api_key = os.getenv("DDDAI_API_KEY")

        if not self.api_key:
            raise DDDAIError(
                "DDDAI_API_KEY не найден в .env"
            )

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def generate_video(
        self,
        prompt,
        duration="5",
        resolution="480p",
        aspect_ratio="9:16"
    ):
        payload = {
            "model": MODEL,
            "prompt": prompt,
            "mode": "text_to_video",
            "duration": int(duration),
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "audio": True
        }

        try:
            with httpx.Client(timeout=60) as client:

                # Создание видео
                response = client.post(
                    f"{BASE_URL}/video/generations",
                    headers=self.headers,
                    json=payload
                )

                if response.status_code not in (200, 201, 202):
                    raise DDDAIError(
                        f"Создание: HTTP {response.status_code}: "
                        f"{response.text[:1500]}"
                    )

                data = response.json()

                task_id = (
                    data.get("task_id")
                    or data.get("id")
                )

                if not task_id:
                    raise DDDAIError(
                        f"Нет task_id в ответе: {data}"
                    )

                print(f"DDD AI: задача {task_id}")

                # Ожидание результата
                for attempt in range(120):

                    time.sleep(5)

                    result = client.get(
                        f"{BASE_URL}/video/generations/{task_id}",
                        headers=self.headers
                    )

                    if result.status_code != 200:
                        raise DDDAIError(
                            f"Проверка: HTTP {result.status_code}: "
                            f"{result.text[:1500]}"
                        )

                    result_data = result.json()
                    status = result_data.get("status")

                    print(
                        f"DDD AI: {status} "
                        f"({attempt + 1}/120)"
                    )

                    if status == "completed":

                        video_url = result_data.get("url")

                        if not video_url:
                            video_url = (
                                result_data.get("video", {}).get("url")
                                if isinstance(
                                    result_data.get("video"), dict
                                )
                                else None
                            )

                        if not video_url:
                            raise DDDAIError(
                                f"Видео готово, но ссылка не найдена: "
                                f"{result_data}"
                            )

                        return video_url

                    if status == "failed":
                        raise DDDAIError(
                            f"Генерация не удалась: "
                            f"{result_data.get('error', result_data)}"
                        )

                    if status not in ("queued", "in_progress"):
                        raise DDDAIError(
                            f"Неизвестный статус: {result_data}"
                        )

                raise DDDAIError(
                    "Время ожидания генерации истекло."
                )

        except DDDAIError:
            raise

        except Exception as e:
            raise DDDAIError(str(e)) from e
