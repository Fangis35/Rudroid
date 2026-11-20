
import os
import time
import httpx
from pathlib import Path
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
            raise DDDAIError("DDDAI_API_KEY не найден в .env")

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def generate_video(
        self,
        prompt,
        duration=5,
        width=1280,
        height=720,
        fps=24
    ):
        try:
            with httpx.Client(timeout=60) as client:

                # Создаём задачу
                response = client.post(
                    f"{BASE_URL}/video/generations",
                    headers=self.headers,
                    json={
                        "model": MODEL,
                        "prompt": prompt,
                        "duration": duration,
                        "width": width,
                        "height": height,
                        "fps": fps,
                        "response_format": "url"
                    }
                )

                if response.status_code != 200:
                    raise DDDAIError(
                        f"Ошибка создания: HTTP {response.status_code}: "
                        f"{response.text[:1000]}"
                    )

                data = response.json()
                task_id = data.get("task_id")

                if not task_id:
                    raise DDDAIError(
                        f"Сервер не вернул task_id: {data}"
                    )

                # Проверяем состояние задачи
                for _ in range(60):
                    time.sleep(5)

                    result = client.get(
                        f"{BASE_URL}/video/generations/{task_id}",
                        headers=self.headers
                    )

                    if result.status_code != 200:
                        raise DDDAIError(
                            f"Ошибка проверки: HTTP {result.status_code}: "
                            f"{result.text[:1000]}"
                        )

                    status_data = result.json()
                    status = status_data.get("status")

                    if status == "completed":
                        video_url = status_data.get("url")

                        if not video_url:
                            raise DDDAIError(
                                "Видео готово, но ссылка отсутствует"
                            )

                        return video_url

                    if status == "failed":
                        raise DDDAIError(
                            str(status_data.get("error", "Генерация не удалась"))
                        )

                raise DDDAIError("Время ожидания генерации истекло")

        except DDDAIError:
            raise
        except Exception as e:
            raise DDDAIError(str(e)) from e
