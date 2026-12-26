
import os
import httpx
import base64


class MiMoError(Exception):
    pass


class MiMoProvider:
    BASE_URL = "https://tokenharbor.ai/v1"
    MODEL = "mimo-v2-flash:free"

    def __init__(self, api_key=None):
        self.api_key = api_key or os.getenv("TOKENHARBOR_API_KEY")

        if not self.api_key:
            raise MiMoError(
                "TOKENHARBOR_API_KEY не найден в .env"
            )

    def _request(self, content):
        try:
            response = httpx.post(
                f"{self.BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": self.MODEL,
                    "messages": [
                        {
                            "role": "user",
                            "content": content
                        }
                    ]
                },
                timeout=120
            )

            if response.status_code != 200:
                raise MiMoError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:1000]}"
                )

            data = response.json()
            return data["choices"][0]["message"]["content"]

        except MiMoError:
            raise
        except Exception as e:
            raise MiMoError(str(e)) from e

    def ask(self, prompt):
        return self._request(prompt)

    def ask_image(self, prompt, image_bytes, content_type):
        allowed = (
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/gif"
        )

        if content_type not in allowed:
            raise MiMoError(
                "Неподдерживаемый формат изображения"
            )

        encoded = base64.b64encode(
            image_bytes
        ).decode("utf-8")

        content = [
            {
                "type": "text",
                "text": prompt or "Опиши это изображение."
            },
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{content_type};base64,{encoded}"
                }
            }
        ]

        return self._request(content)
