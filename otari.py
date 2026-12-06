
import os
import asyncio
import httpx


class OtariError(Exception):
    pass


class OtariProvider:
    BASE_URL = "https://eu.api.otari.ai/api/v1"
    MODEL = "minimax/minimax-h3"

    async def generate_video(self, prompt: str) -> bytes:
        api_key = os.getenv("OTARI_API_KEY")

        if not api_key:
            raise OtariError("Не задан OTARI_API_KEY.")

        headers = {
            "Otari-Key": api_key
        }

        timeout = httpx.Timeout(60.0, read=60.0)

        async with httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers=headers,
            timeout=timeout
        ) as client:

            try:
                response = await client.post(
                    "/videos",
                    json={
                        "model": self.MODEL,
                        "prompt": prompt
                    }
                )
                response.raise_for_status()
                video = response.json()

                video_id = video.get("id")

                if not video_id:
                    raise OtariError(f"Нет ID задачи: {video}")

                deadline = asyncio.get_running_loop().time() + 600

                while video.get("status") in ("queued", "in_progress"):
                    if asyncio.get_running_loop().time() >= deadline:
                        raise OtariError(
                            f"Превышено время ожидания. ID задачи: {video_id}"
                        )

                    await asyncio.sleep(5)

                    response = await client.get(f"/videos/{video_id}")
                    response.raise_for_status()
                    video = response.json()

                if video.get("status") == "failed":
                    raise OtariError(
                        str(video.get("error", "Генерация не удалась"))
                    )

                if video.get("status") != "completed":
                    raise OtariError(
                        f"Неизвестный статус: {video.get('status')}"
                    )

                response = await client.get(
                    f"/videos/{video_id}/content"
                )
                response.raise_for_status()

                return response.content

            except httpx.HTTPStatusError as e:
                raise OtariError(
                    f"Otari HTTP {e.response.status_code}: "
                    f"{e.response.text[:1000]}"
                )
            except httpx.RequestError as e:
                raise OtariError(f"Ошибка соединения: {e}")
