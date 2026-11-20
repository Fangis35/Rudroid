import os
import base64
import httpx


class QwenImageError(Exception):
    """Ошибка при обращении к Qwen Image API."""


class QwenImageProvider:
    """
    Клиент Qwen Image через OpenAI-compatible Images API.

    Переменные окружения:
      SMERTAPI_API_KEY
      SMERTAPI_BASE_URL (необязательно, по умолчанию https://smertapi.top/v1)

    Предполагаемый endpoint: POST /images/generations
    Ожидаемый ответ: data[0].b64_json или data[0].url
    """

    def __init__(
        self,
        api_key=None,
        base_url=None,
        model="qwen-image-3",
        timeout=180,
    ):
        self.api_key = api_key or os.getenv("SMERTAPI_API_KEY")
        self.base_url = (
            base_url or os.getenv("SMERTAPI_BASE_URL") or "https://smertapi.top/v1"
        ).rstrip("/")
        self.model = model
        self.timeout = timeout

        if not self.api_key:
            raise QwenImageError(
                "Не найден SMERTAPI_API_KEY. Добавь ключ SmertAPI в файл .env."
            )

    async def generate(self, prompt, size="1024x1024"):
        """Генерирует изображение и возвращает его байты (PNG/JPEG)."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise QwenImageError("Промпт не должен быть пустым.")

        url = f"{self.base_url}/images/generations"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "prompt": prompt.strip(),
            "size": size,
            "response_format": "b64_json",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, headers=headers, json=payload)

                if response.is_error:
                    detail = response.text[:1800]
                    raise QwenImageError(
                        f"SmertAPI вернул HTTP {response.status_code}: {detail}"
                    )

                try:
                    result = response.json()
                except ValueError as exc:
                    raise QwenImageError(
                        "SmertAPI вернул ответ не в формате JSON."
                    ) from exc

                data = result.get("data")
                if not isinstance(data, list) or not data:
                    raise QwenImageError(
                        f"В ответе API нет массива data с изображением: "
                        f"{str(result)[:1200]}"
                    )

                item = data[0]
                encoded = item.get("b64_json")
                if encoded:
                    try:
                        return base64.b64decode(encoded, validate=True)
                    except Exception as exc:
                        raise QwenImageError(
                            "API вернул некорректные данные b64_json."
                        ) from exc

                image_url = item.get("url")
                if image_url:
                    image_response = await client.get(image_url)
                    if image_response.is_error:
                        raise QwenImageError(
                            "Не удалось скачать изображение: "
                            f"HTTP {image_response.status_code}"
                        )
                    content_type = image_response.headers.get("content-type", "")
                    if not content_type.startswith("image/"):
                        raise QwenImageError(
                            "Ссылка API вернула не изображение "
                            f"(Content-Type: {content_type or 'не указан'})."
                        )
                    return image_response.content

                raise QwenImageError(
                    "В ответе API нет ни b64_json, ни url. "
                    f"Ответ: {str(result)[:1200]}"
                )

        except QwenImageError:
            raise
        except httpx.TimeoutException as exc:
            raise QwenImageError(
                "Истекло время ожидания ответа SmertAPI."
            ) from exc
        except httpx.HTTPError as exc:
            raise QwenImageError(f"Ошибка соединения со SmertAPI: {exc}") from exc
