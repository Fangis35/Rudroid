
import os
import time
import random
import httpx


class Seedance25Error(Exception):
    pass


class Seedance25Provider:

    BASE_URL = "https://api.deapi.ai/api/v2"
    MODEL = "seedance-2.5"

    def __init__(self):
        self.api_key = os.getenv("DEAPI_API_KEY")

        if not self.api_key:
            raise Seedance25Error("DEAPI_API_KEY не найден в .env")

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json"
        }

    def get_dimensions(self, ratio, resolution):

        dimensions = {
            "480p": {
                "16:9": (854, 480),
                "9:16": (480, 854),
                "1:1": (640, 640),
                "4:3": (640, 480),
                "3:4": (480, 640),
                "21:9": (1120, 480)
            },
            "720p": {
                "16:9": (1280, 720),
                "9:16": (720, 1280),
                "1:1": (960, 960),
                "4:3": (960, 720),
                "3:4": (720, 960),
                "21:9": (1680, 720)
            },
            "1080p": {
                "16:9": (1920, 1080),
                "9:16": (1080, 1920),
                "1:1": (1440, 1440),
                "4:3": (1440, 1080),
                "3:4": (1080, 1440),
                "21:9": (2206, 946)
            }
        }

        try:
            return dimensions[resolution][ratio]
        except KeyError:
            raise Seedance25Error(
                "Неподдерживаемый формат или разрешение."
            )

    def generate_video(
        self,
        prompt,
        duration=5,
        ratio="16:9",
        resolution="720p",
        generate_audio=True,
        first_frame=None,
        image_filename=None,
        image_content_type=None
    ):

        if not prompt or not prompt.strip():
            raise Seedance25Error("Промпт пустой.")

        if not 4 <= duration <= 30:
            raise Seedance25Error(
                "Длительность должна быть от 4 до 30 секунд."
            )

        allowed_ratios = (
            "16:9", "9:16", "1:1",
            "4:3", "3:4", "21:9"
        )

        if ratio not in allowed_ratios:
            raise Seedance25Error("Неподдерживаемый формат видео.")

        if resolution not in ("480p", "720p", "1080p"):
            raise Seedance25Error("Неподдерживаемое разрешение.")

        if first_frame is not None and not first_frame:
            raise Seedance25Error("Файл изображения пустой.")

        width, height = self.get_dimensions(ratio, resolution)

        payload = {
            "model": self.MODEL,
            "prompt": prompt.strip(),
            "width": str(width),
            "height": str(height),
            "frames": str(duration * 24 + 1),
            "fps": "24",
            "seed": str(random.randint(1, 2147483647))
        }

        files = None

        if first_frame is not None:
            filename = image_filename or "first_frame.jpg"
            content_type = image_content_type or "image/jpeg"

            files = {
                "first_frame_image": (
                    filename,
                    first_frame,
                    content_type
                )
            }

        endpoint = (
            "videos/animations"
            if first_frame is not None
            else "videos/generations"
        )

        try:
            with httpx.Client(
                timeout=httpx.Timeout(120, connect=30),
                follow_redirects=True
            ) as client:

                response = client.post(
                    f"{self.BASE_URL}/{endpoint}",
                    headers=self.headers,
                    data=payload,
                    files=files
                )

                if response.status_code not in (200, 201, 202):
                    raise Seedance25Error(
                        f"Создание HTTP {response.status_code}: "
                        f"{response.text[:2000]}"
                    )

                try:
                    data = response.json()
                except ValueError:
                    raise Seedance25Error(
                        f"API вернул некорректный ответ: "
                        f"{response.text[:2000]}"
                    )

                result = data.get("data") or {}
                request_id = result.get("request_id")

                if not request_id:
                    raise Seedance25Error(
                        f"API не вернул request_id: {data}"
                    )

                print(f"Seedance 2.5 task: {request_id}")

                deadline = time.monotonic() + 900

                while time.monotonic() < deadline:

                    time.sleep(15)

                    status_response = client.get(
                        f"{self.BASE_URL}/jobs/{request_id}",
                        headers=self.headers
                    )

                    if status_response.status_code != 200:
                        raise Seedance25Error(
                            f"Проверка HTTP "
                            f"{status_response.status_code}: "
                            f"{status_response.text[:2000]}"
                        )

                    status_json = status_response.json()
                    status_data = status_json.get("data") or {}
                    status = status_data.get("status")

                    print(f"Seedance 2.5 status: {status}")

                    if status == "done":

                        video_url = status_data.get("result_url")

                        if not video_url:
                            raise Seedance25Error(
                                f"Видео готово, но result_url отсутствует: "
                                f"{status_json}"
                            )

                        video_response = client.get(
                            video_url,
                            timeout=120
                        )

                        if video_response.status_code != 200:
                            raise Seedance25Error(
                                f"Скачивание HTTP "
                                f"{video_response.status_code}: "
                                f"{video_response.text[:1000]}"
                            )

                        video_bytes = video_response.content

                        if not video_bytes:
                            raise Seedance25Error(
                                "Скачанное видео пустое."
                            )

                        if len(video_bytes) > 24 * 1024 * 1024:
                            raise Seedance25Error(
                                "Видео превышает лимит Discord 24 МБ."
                            )

                        return video_bytes

                    if status == "error":
                        raise Seedance25Error(
                            f"Ошибка генерации: "
                            f"{status_data.get('error_reason') or status_data}"
                        )

                    if status not in ("queued", "running", "processing"):
                        raise Seedance25Error(
                            f"Неизвестный статус: {status}. "
                            f"Ответ: {status_json}"
                        )

                raise Seedance25Error(
                    f"Истекло время ожидания. ID: {request_id}"
                )

        except Seedance25Error:
            raise
        except httpx.HTTPError as e:
            raise Seedance25Error(f"Ошибка соединения: {e}")
        except Exception as e:
            raise Seedance25Error(f"Ошибка Seedance 2.5: {e}")
