
import os
import base64
import httpx

from pathlib import Path
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

BASE_URL = "https://api.oneaiapikey.com/v1"

MODELS = {
    "gpt": "gpt-6.2-astra:free",
    "qwen4": "qwen4-max:free",
    "qwen38": "qwen3.8-max-0902-uncensored:free"
}


class OneAIError(Exception):
    pass


class OneAIProvider:

    def __init__(self, api_key=None):
        self.api_key = api_key or os.getenv("ONEAI_API_KEY")

        if not self.api_key:
            raise OneAIError("ONEAI_API_KEY не найден в .env")

    def _request(self, model, content):
        try:
            response = httpx.post(
                f"{BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": content
                        }
                    ]
                },
                timeout=180
            )

            if response.status_code != 200:
                raise OneAIError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:1500]}"
                )

            data = response.json()
            answer = data["choices"][0]["message"]["content"]

            if isinstance(answer, list):
                answer = "\n".join(
                    str(item.get("text", ""))
                    for item in answer
                    if isinstance(item, dict)
                )

            return str(answer or "")

        except OneAIError:
            raise
        except Exception as e:
            raise OneAIError(str(e)) from e

    def ask(self, model, prompt):
        return self._request(model, prompt)

    def ask_image(self, model, prompt, image_bytes, content_type):
        allowed = (
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/gif"
        )

        if content_type not in allowed:
            raise OneAIError("Неподдерживаемый формат изображения.")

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

        return self._request(model, content)

    def ask_file(self, model, prompt, file_name, file_bytes):
        allowed = (
            ".txt",
            ".md",
            ".py",
            ".json",
            ".csv"
        )

        extension = Path(file_name).suffix.lower()

        if extension not in allowed:
            raise OneAIError(
                "Поддерживаются TXT, MD, PY, JSON и CSV."
            )

        if len(file_bytes) > 1024 * 1024:
            raise OneAIError("Файл слишком большой. Максимум 1 МБ.")

        try:
            try:
                file_text = file_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                file_text = file_bytes.decode("cp1251")

        except Exception as e:
            raise OneAIError(
                f"Не удалось прочитать файл: {e}"
            )

        if not file_text.strip():
            raise OneAIError("Файл пустой.")

        if len(file_text) > 30000:
            raise OneAIError(
                "В файле слишком много текста. Максимум 30000 символов."
            )

        content = (
            f"Пользователь просит: {prompt}\n\n"
            f"Имя файла: {file_name}\n"
            f"Содержимое файла:\n"
            f"```\n{file_text}\n```"
        )

        return self._request(model, content)
