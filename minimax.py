
import os
import httpx
import random


class MiniMaxError(Exception):
    pass


class MiniMaxProvider:

    BASE_URL = "https://api.deapi.ai/api/v2"
    MODEL = "MiniMaxH3_33B_Turbo_INT8"

    def __init__(self):
        self.api_key = os.getenv("DEAPI_API_KEY")

        if not self.api_key:
            raise MiniMaxError("Не найден DEAPI_API_KEY в .env")

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json"
        }

    def submit(
        self,
        prompt,
        frames=120,
        image_bytes=None,
        filename=None,
        content_type=None,
        image_refs=None,
        video_ref=None,
        audio_refs=None
    ):
        if not prompt or not prompt.strip():
            raise MiniMaxError("Описание видео пустое.")

        if not 56 <= frames <= 243:
            raise MiniMaxError("Количество кадров должно быть от 56 до 243.")

        image_refs = image_refs or []
        audio_refs = audio_refs or []

        total_refs = (
            len(image_refs)
            + (1 if video_ref else 0)
            + len(audio_refs)
        )

        if total_refs > 3:
            raise MiniMaxError(
                "DeAPI MiniMax H3 допускает максимум 3 референсных файла суммарно."
            )

        if image_bytes and total_refs:
            raise MiniMaxError(
                "Первый кадр нельзя объединять с референсными файлами. "
                "Используй либо фото первого кадра, либо режим референсов."
            )

        if len(image_refs) > 3:
            raise MiniMaxError("Максимум 3 изображения.")

        if len(audio_refs) > 3:
            raise MiniMaxError("Максимум 3 аудиофайла.")

        if audio_refs and not (image_refs or video_ref):
            raise MiniMaxError(
                "Для аудиореференсов обязательно нужно хотя бы одно изображение или видео."
            )

        data = {
            "model": self.MODEL,
            "prompt": prompt.strip(),
            "width": 768,
            "height": 768,
            "frames": frames,
            "fps": 24,
            "seed": random.randint(1, 2147483647)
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
                    data={k: str(v) for k, v in data.items()},
                    files=files,
                    timeout=180
                )

            elif total_refs:
                files = []

                for i, item in enumerate(image_refs):
                    files.append((
                        f"ref_images[{i}]",
                        (
                            item["filename"],
                            item["data"],
                            item["content_type"]
                        )
                    ))

                if video_ref:
                    files.append((
                        "ref_videos[0]",
                        (
                            video_ref["filename"],
                            video_ref["data"],
                            video_ref["content_type"]
                        )
                    ))

                for i, item in enumerate(audio_refs):
                    files.append((
                        f"ref_audios[{i}]",
                        (
                            item["filename"],
                            item["data"],
                            item["content_type"]
                        )
                    ))

                response = httpx.post(
                    f"{self.BASE_URL}/videos/animations",
                    headers=self.headers,
                    data={k: str(v) for k, v in data.items()},
                    files=files,
                    timeout=180
                )

            else:
                response = httpx.post(
                    f"{self.BASE_URL}/videos/generations",
                    headers={
                        **self.headers,
                        "Content-Type": "application/json"
                    },
                    json=data,
                    timeout=180
                )

            if response.status_code not in (200, 201, 202):
                raise MiniMaxError(
                    f"HTTP {response.status_code}: {response.text[:1500]}"
                )

            result = response.json()
            request_id = result.get("data", {}).get("request_id")

            if not request_id:
                raise MiniMaxError(
                    f"API не вернул request_id: {result}"
                )

            return request_id

        except MiniMaxError:
            raise
        except httpx.HTTPError as e:
            raise MiniMaxError(f"Ошибка соединения: {e}")
        except Exception as e:
            raise MiniMaxError(f"Ошибка отправки: {e}")

    def get_status(self, request_id):
        try:
            response = httpx.get(
                f"{self.BASE_URL}/jobs/{request_id}",
                headers=self.headers,
                timeout=30
            )

            if response.status_code != 200:
                raise MiniMaxError(
                    f"HTTP {response.status_code}: {response.text[:1000]}"
                )

            result = response.json()
            return result.get("data", result)

        except MiniMaxError:
            raise
        except httpx.HTTPError as e:
            raise MiniMaxError(f"Ошибка проверки статуса: {e}")

    def download(self, url):
        try:
            response = httpx.get(
                url,
                timeout=180,
                follow_redirects=True
            )

            response.raise_for_status()

            if not response.content:
                raise MiniMaxError("Получен пустой видеофайл.")

            return response.content

        except MiniMaxError:
            raise
        except httpx.HTTPError as e:
            raise MiniMaxError(f"Ошибка скачивания: {e}")
