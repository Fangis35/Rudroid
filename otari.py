
import os
import asyncio
from typing import Callable, Awaitable

import httpx


class OtariError(Exception):
    pass


class OtariProvider:
    BASE_URL = "https://eu.api.otari.ai/api/v1"
    MODEL = "minimax/minimax-h3"

    POLL_INTERVAL = 5
    MAX_WAIT = 600

    async def generate_video(
        self,
        prompt: str,
        seconds: int = 5,
        first_frame: str = None,
        last_frame: str = None,
        reference_images: list = None,
        reference_audios: list = None,
        on_status: Callable[[str, int | None], Awaitable[None]] = None,
    ) -> bytes:

        api_key = os.getenv("OTARI_API_KEY")

        if not api_key:
            raise OtariError("Не задан OTARI_API_KEY.")

        if not 4 <= seconds <= 15:
            raise OtariError(
                "Длительность должна быть от 4 до 15 секунд."
            )

        reference_images = reference_images or []
        reference_audios = reference_audios or []

        headers = {
            "Otari-Key": api_key
        }

        payload = {
            "model": self.MODEL,
            "prompt": prompt,
            "seconds": seconds,
        }

        if first_frame:
            payload["first_frame"] = first_frame

        if last_frame:
            payload["last_frame"] = last_frame

        if reference_images:
            payload["reference_images"] = reference_images

        if reference_audios:
            payload["reference_audios"] = reference_audios

        timeout = httpx.Timeout(
            60.0,
            connect=20.0,
            read=60.0
        )

        async with httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers=headers,
            timeout=timeout
        ) as client:

            try:
                # Создание задачи
                response = await client.post(
                    "/videos",
                    json=payload
                )

                response.raise_for_status()
                video = response.json()

                video_id = video.get("id")

                if not video_id:
                    raise OtariError(
                        f"Otari не вернул ID задачи: {video}"
                    )

                status = video.get("status", "queued")

                if on_status:
                    await on_status(
                        status,
                        video.get("progress")
                    )

                # Ожидание генерации
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.MAX_WAIT

                while status in ("queued", "in_progress"):

                    if loop.time() >= deadline:
                        raise OtariError(
                            "Истекло время ожидания генерации. "
                            f"ID задачи: {video_id}"
                        )

                    await asyncio.sleep(self.POLL_INTERVAL)

                    response = await client.get(
                        f"/videos/{video_id}"
                    )

                    response.raise_for_status()
                    video = response.json()

                    status = video.get("status")

                    progress = video.get("progress")

                    if on_status:
                        await on_status(
                            status,
                            progress
                        )

                # Ошибка генерации
                if status == "failed":
                    error = video.get(
                        "error",
                        "Генерация не удалась"
                    )

                    raise OtariError(str(error))

                if status != "completed":
                    raise OtariError(
                        f"Неизвестный статус Otari: {status}"
                    )

                # Получение готового видео
                response = await client.get(
                    f"/videos/{video_id}/content"
                )

                response.raise_for_status()

                if not response.content:
                    raise OtariError(
                        "Otari вернул пустое видео."
                    )

                return response.content

            except httpx.HTTPStatusError as e:
                raise OtariError(
                    f"Otari HTTP {e.response.status_code}: "
                    f"{e.response.text[:1000]}"
                ) from e

            except httpx.RequestError as e:
                raise OtariError(
                    f"Ошибка соединения с Otari: {e}"
                ) from e


otari = OtariProvider()
