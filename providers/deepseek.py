
import os
import httpx
import base64

from pathlib import Path
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BASE_URL = "https://tokenharbor.ai/v1"
MODEL = "deepseek-v4.1-flash:free"


class DeepSeekError(Exception):
    pass


class DeepSeekProvider:

    def __init__(self, api_key=None):
        self.api_key = api_key or os.getenv("TOKENHARBOR_API_KEY")

        if not self.api_key:
            raise DeepSeekError(
                "TOKENHARBOR_API_KEY не найден в .env"
            )

    def _request(self, content):
        try:
            response = httpx.post(
                f"{BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": MODEL,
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
                raise DeepSeekError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:1000]}"
                )

            data = response.json()
            return data["choices"][0]["message"]["content"]

        except DeepSeekError:
            raise
        except Exception as e:
            raise DeepSeekError(str(e)) from e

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
            raise DeepSeekError(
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

    def ask_file(self, prompt, file_name, file_bytes):
        allowed = (
            ".txt",
            ".md",
            ".py",
            ".json",
            ".csv"
        )

        extension = Path(file_name).suffix.lower()

        if extension not in allowed:
            raise DeepSeekError(
                "Поддерживаются TXT, MD, PY, JSON и CSV."
            )

        if len(file_bytes) > 1024 * 1024:
            raise DeepSeekError(
                "Файл слишком большой. Максимум 1 МБ."
            )

        try:
            try:
                file_text = file_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                file_text = file_bytes.decode("cp1251")

        except Exception as e:
            raise DeepSeekError(
                f"Не удалось прочитать файл: {e}"
            )

        if not file_text.strip():
            raise DeepSeekError("Файл пустой.")

        if len(file_text) > 30000:
            raise DeepSeekError(
                "В файле слишком много текста. "
                "Максимум 30000 символов."
            )

        content = (
            f"Пользователь просит: {prompt}\n\n"
            f"Имя файла: {file_name}\n"
            f"Содержимое файла:\n"
            f"```\n{file_text}\n```"
        )

        return self._request(content)
