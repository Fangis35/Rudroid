import os
import base64
import httpx


class PicxStudioError(Exception):
    pass


class PicxStudioProvider:
    BASE_URL = "https://staging-api-vps.picxstudio.com"

    async def generate(
        self,
        prompt: str,
        size: str = "1K",
        aspect_ratio: str = "16:9",
    ) -> bytes:
        api_key = os.getenv("PICXSTUDIO_API_KEY", "").strip()
        if not api_key:
            raise PicxStudioError("Не задан PICXSTUDIO_API_KEY в ENV.")

        if not prompt or not prompt.strip():
            raise PicxStudioError("Промпт не может быть пустым.")

        payload = {
            "prompt": prompt.strip(),
            "model": "gemini-3.1-flash-image-preview",
            "size": size,
            "aspect_ratio": aspect_ratio,
        }
        timeout = httpx.Timeout(180.0, connect=30.0, read=180.0, write=60.0)

        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
            ) as client:
                response = await client.post(
                    f"{self.BASE_URL}/v1/images/generate",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, image/*",
                    },
                    json=payload,
                )

                if response.is_error:
                    detail = response.text[:1200].replace(api_key, "[СКРЫТО]")
                    raise PicxStudioError(
                        f"HTTP {response.status_code}: {detail or 'пустой ответ'}"
                    )

                content_type = response.headers.get("content-type", "").lower()
                if content_type.startswith("image/"):
                    if not response.content:
                        raise PicxStudioError("API вернул пустое изображение.")
                    return response.content

                try:
                    result = response.json()
                except Exception:
                    raise PicxStudioError(
                        f"API вернул неожиданный ответ ({content_type or 'тип не указан'}): "
                        f"{response.text[:700]}"
                    )

                image_url = None
                image_b64 = None

                if isinstance(result, dict):
                    image_url = (
                        result.get("url")
                        or result.get("image_url")
                        or result.get("imageUrl")
                    )
                    image_b64 = (
                        result.get("b64_json")
                        or result.get("image_base64")
                        or result.get("base64")
                    )

                    data = result.get("data")
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        image_url = image_url or data[0].get("url") or data[0].get("image_url")
                        image_b64 = image_b64 or data[0].get("b64_json") or data[0].get("base64")
                    elif isinstance(data, dict):
                        image_url = image_url or data.get("url") or data.get("image_url")
                        image_b64 = image_b64 or data.get("b64_json") or data.get("base64")

                    images = result.get("images")
                    if not image_url and isinstance(images, list) and images:
                        first = images[0]
                        if isinstance(first, str):
                            image_url = first
                        elif isinstance(first, dict):
                            image_url = first.get("url") or first.get("image_url")
                            image_b64 = image_b64 or first.get("b64_json") or first.get("base64")

                if image_b64:
                    try:
                        return base64.b64decode(image_b64, validate=True)
                    except Exception as exc:
                        raise PicxStudioError(f"Не удалось декодировать изображение Base64: {exc}")

                if image_url and isinstance(image_url, str):
                    if not image_url.startswith(("https://", "http://")):
                        raise PicxStudioError("API вернул некорректную ссылку на изображение.")
                    image_response = await client.get(image_url)
                    image_response.raise_for_status()
                    if not image_response.content:
                        raise PicxStudioError("Ссылка API вернула пустое изображение.")
                    if not image_response.headers.get("content-type", "").lower().startswith("image/"):
                        raise PicxStudioError("Ссылка API не ведёт на файл изображения.")
                    return image_response.content

                raise PicxStudioError(
                    "В ответе API не найден URL или Base64 изображения: "
                    + str(result)[:1000]
                )

        except PicxStudioError:
            raise
        except httpx.TimeoutException:
            raise PicxStudioError("Превышено время ожидания PicxStudio.")
        except httpx.HTTPError as exc:
            raise PicxStudioError(f"Ошибка HTTP-соединения: {type(exc).__name__}: {exc}")
        except Exception as exc:
            raise PicxStudioError(f"{type(exc).__name__}: {str(exc)[:900]}")
