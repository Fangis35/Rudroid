
import os
import httpx
import base64


class MiMoError(Exception):
    pass


class MiMoProvider:

    BASE_URL = "https://tokenharbor.ai/v1/chat/completions"
    MODEL = "mimo-v2.6-flash:free"

    def __init__(self):
        self.api_key = os.getenv("TOKENHARBOR_API_KEY")

        if not self.api_key:
            raise MiMoError(
                "Не найден TOKENHARBOR_API_KEY в .env"
            )

    def _request(self, prompt, image_bytes=None, content_type=None):

        if not prompt or not prompt.strip():
            raise MiMoError("Сообщение пустое.")

        if image_bytes:
            encoded_image = base64.b64encode(
                image_bytes
            ).decode("utf-8")

            user_content = [
                {
                    "type": "text",
                    "text": prompt.strip()
                },
                {
                    "type": "image_url",
                    "image_url": {
                        "url": (
                            f"data:{content_type};base64,"
                            f"{encoded_image}"
                        )
                    }
                }
            ]
        else:
            user_content = prompt.strip()

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

        payload = {
            "model": self.MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Тебя зовут Luffy Bot. "
                        "Ты самостоятельный AI-помощник. "
                        "Не представляйся MiMo или Xiaomi. "
                        "Если спрашивают, кто ты, отвечай: "
                        "«Я Luffy Bot!» "
                        "Отвечай понятно и на русском языке. "
                        "Если пользователь отправил изображение, "
                        "внимательно анализируй его и отвечай "
                        "на вопрос по изображению."
                    )
                },
                {
                    "role": "user",
                    "content": user_content
                }
            ]
        }

        try:
            response = httpx.post(
                self.BASE_URL,
                headers=headers,
                json=payload,
                timeout=120
            )

            if response.status_code != 200:
                raise MiMoError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:2000]}"
                )

            data = response.json()

            answer = (
                data.get("choices", [{}])[0]
                .get("message", {})
                .get("content")
            )

            if isinstance(answer, list):
                answer = "\n".join(
                    item.get("text", "")
                    for item in answer
                    if isinstance(item, dict)
                )

            if not answer:
                raise MiMoError(
                    f"Пустой ответ API: {data}"
                )

            return answer

        except MiMoError:
            raise

        except httpx.HTTPError as e:
            raise MiMoError(
                f"Ошибка соединения: {e}"
            )

        except Exception as e:
            raise MiMoError(
                f"Ошибка MiMo: {e}"
            )

    def ask(self, prompt):
        return self._request(prompt)

    def ask_image(self, prompt, image_bytes, content_type):
        return self._request(
            prompt,
            image_bytes,
            content_type
        )
