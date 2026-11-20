
import os
import httpx
import random


class LTX25Error(Exception):
    pass


class LTX25Provider:

    BASE_URL = "https://api.deapi.ai/api/v2"
    MODEL = "Ltx2_5_22B_Dist_INT8"

    def __init__(self):
        self.api_key = os.getenv("DEAPI_API_KEY")

        if not self.api_key:
            raise LTX25Error("Не найден DEAPI_API_KEY в .env")

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json"
        }

    def submit(
        self,
        prompt,
        frames=121,
        image_bytes=None,
        filename=None,
        content_type=None
    ):

        if not prompt or not prompt.strip():
            raise LTX25Error("Описание видео пустое.")

        data = {
            "model": self.MODEL,
            "prompt": prompt.strip(),
            "seed": random.randint(1, 2147483647),
            "frames": frames,
            "fps": 24,
            "width": 768,
            "height": 768,
            "steps": 8
        }

        try:
            if image_bytes:
                files = {
                    "first_frame_image": (
                        filename or "image.jpg",
                        image_bytes,
                        content_type or "image/jpeg"
                    )
                }

                response = httpx.post(
                    f"{self.BASE_URL}/videos/animations",
                    headers=self.headers,
                    data={
                        key: str(value)
                        for key, value in data.items()
                    },
                    files=files,
                    timeout=120
                )

            else:
                response = httpx.post(
                    f"{self.BASE_URL}/videos/generations",
                    headers={
                        **self.headers,
                        "Content-Type": "application/json"
                    },
                    json=data,
                    timeout=120
                )

            if response.status_code not in (200, 201, 202):
                raise LTX25Error(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:1500]}"
                )

            result = response.json()
            request_id = result.get("data", {}).get("request_id")

            if not request_id:
                raise LTX25Error(
                    f"API не вернул request_id: {result}"
                )

            return request_id

        except LTX25Error:
            raise
        except httpx.HTTPError as e:
            raise LTX25Error(f"Ошибка соединения: {e}")
        except Exception as e:
            raise LTX25Error(f"Ошибка отправки: {e}")

    def get_status(self, request_id):

        try:
            response = httpx.get(
                f"{self.BASE_URL}/jobs/{request_id}",
                headers=self.headers,
                timeout=30
            )

            if response.status_code != 200:
                raise LTX25Error(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:1000]}"
                )

            result = response.json()
            return result.get("data", result)

        except LTX25Error:
            raise
        except httpx.HTTPError as e:
            raise LTX25Error(f"Ошибка проверки статуса: {e}")

    def download(self, url):

        try:
            response = httpx.get(
                url,
                timeout=180,
                follow_redirects=True
            )

            response.raise_for_status()

            if not response.content:
                raise LTX25Error("Получен пустой видеофайл.")

            return response.content

        except LTX25Error:
            raise
        except httpx.HTTPError as e:
            raise LTX25Error(f"Ошибка скачивания: {e}")
