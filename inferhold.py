
import os
import base64
import httpx


class InferholdError(Exception):
    pass


class InferholdProvider:
    BASE_URL = "https://api.inferhold.com/v1"
    MODEL = "gpt-image-2.6-flare"

    def generate_image(self, prompt: str) -> bytes:
        api_key = os.getenv("INFERHOLD_API_KEY")

        if not api_key:
            raise InferholdError("Не задан INFERHOLD_API_KEY в ENV.")

        if not prompt or not prompt.strip():
            raise InferholdError("Описание изображения не может быть пустым.")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }

        payload = {
            "model": self.MODEL,
            "prompt": prompt.strip(),
            "size": "1024x1024",
            "n": 1
        }

        try:
            with httpx.Client(timeout=180) as client:
                response = client.post(
                    f"{self.BASE_URL}/images/generations",
                    headers=headers,
                    json=payload
                )

                if response.status_code >= 400:
                    raise InferholdError(
                        f"HTTP {response.status_code}: {response.text[:1000]}"
                    )

                try:
                    result = response.json()
                except Exception:
                    raise InferholdError(
                        "Inferhold вернул ответ не в формате JSON."
                    )

                data = result.get("data", [])

                if not data:
                    raise InferholdError(
                        f"В ответе API отсутствует изображение: {str(result)[:1000]}"
                    )

                image = data[0]

                if image.get("b64_json"):
                    return base64.b64decode(
                        image["b64_json"],
                        validate=True
                    )

                if image.get("url"):
                    image_response = client.get(image["url"])
                    image_response.raise_for_status()
                    return image_response.content

                raise InferholdError(
                    f"Не найдено изображение в ответе API: {str(result)[:1000]}"
                )

        except InferholdError:
            raise
        except httpx.TimeoutException:
            raise InferholdError("Истекло время ожидания ответа Inferhold.")
        except httpx.HTTPError as e:
            raise InferholdError(f"Ошибка HTTP: {e}")
        except Exception as e:
            raise InferholdError(f"Ошибка генерации: {e}")
