import os
import time
import httpx
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BASE_URLS = {
    "prod": "https://api.playcut.ai",
    "dev": "https://api-dev.playcut.ai",
}

DEFAULT_ENV = os.getenv("PLAYCUT_ENV", "prod").strip().lower()


class PlayCutError(Exception):
    pass


class PlayCutProvider:
    """
    PlayCut REST API.

    Auth: Authorization: Bearer pk_live_...
    Docs: https://docs.playcut.ai/api-reference/overview/

    Cloudflare:
    - api-dev often returns HTML challenge from datacenter IPs
    - api.playcut.ai is usually softer
    - if both are blocked — need residential proxy / different IP
    """

    def __init__(self, env: str | None = None, base_url: str | None = None):
        self.api_key = (os.getenv("PLAYCUT_API_KEY") or "").strip()
        if not self.api_key:
            raise PlayCutError("Не задан PLAYCUT_API_KEY в .env")

        self._key_warning = None
        if not self.api_key.startswith("pk_"):
            self._key_warning = (
                "Ключ не похож на pk_live_... — проверь, что это API key из workspace settings."
            )

        explicit = (base_url or os.getenv("PLAYCUT_BASE_URL") or "").strip().rstrip("/")
        if explicit:
            self.base_url = explicit
            self.env_name = "custom"
        else:
            chosen = (env or DEFAULT_ENV or "prod").lower()
            if chosen not in BASE_URLS:
                chosen = "prod"
            self.env_name = chosen
            self.base_url = BASE_URLS[chosen]

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; RudroidBot/1.0)",
        }

    def _is_cloudflare_challenge(self, response: httpx.Response) -> bool:
        text = (response.text or "")[:800].lower()
        ctype = (response.headers.get("content-type") or "").lower()
        server = (response.headers.get("server") or "").lower()

        if "text/html" in ctype and (
            "just a moment" in text
            or "cf-browser-verification" in text
            or "challenge-platform" in text
            or "_cf_chl" in text
        ):
            return True

        if response.status_code in (403, 503) and "cloudflare" in server and "text/html" in ctype:
            return True

        return False

    def _raise_http(self, response: httpx.Response, action: str):
        if self._is_cloudflare_challenge(response):
            raise PlayCutError(
                f"Cloudflare заблокировал запрос ({action}).\n"
                f"HTTP {response.status_code} · {self.base_url}\n\n"
                f"Это НЕ ошибка ключа — это защита от ботов.\n"
                f"1) Попробуй PLAYCUT_ENV=prod\n"
                f"2) Нужен нормальный (не датацентровый) IP или proxy\n"
                f"3) Ключ из workspace с кредитами"
            )

        raise PlayCutError(
            f"{action} · HTTP {response.status_code}\n"
            f"Endpoint: {self.base_url}\n"
            f"Content-Type: {response.headers.get('content-type')}\n"
            f"Ответ:\n{response.text[:1200]}"
        )

    def _client(self, timeout: float = 60.0) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            headers=self.headers,
            timeout=httpx.Timeout(timeout, connect=20.0),
            follow_redirects=True,
        )

    def _find(self, data, keys):
        if isinstance(data, dict):
            for k in keys:
                v = data.get(k)
                if v is not None and v != "":
                    return v
            for v in data.values():
                found = self._find(v, keys)
                if found is not None:
                    return found
        elif isinstance(data, list):
            for item in data:
                found = self._find(item, keys)
                if found is not None:
                    return found
        return None

    def check_access(self) -> dict:
        paths = ["/api/v1/tools", "/api/v1"]
        last_error = None

        with self._client(timeout=30) as client:
            for path in paths:
                try:
                    r = client.get(path)
                    if self._is_cloudflare_challenge(r):
                        self._raise_http(r, f"GET {path}")

                    try:
                        data = r.json()
                    except Exception:
                        data = {"raw": r.text[:500]}

                    return {
                        "ok": r.status_code == 200,
                        "status_code": r.status_code,
                        "env": self.env_name,
                        "base_url": self.base_url,
                        "path": path,
                        "data": data,
                    }
                except PlayCutError:
                    raise
                except Exception as e:
                    last_error = str(e)

        raise PlayCutError(f"Не удалось достучаться до {self.base_url}: {last_error}")

    def execute_tool(self, tool_name: str, payload: dict) -> dict:
        path = f"/api/v1/tools/{tool_name}/execute"
        with self._client(timeout=90) as client:
            r = client.post(path, json=payload)
            if r.status_code not in (200, 201, 202):
                self._raise_http(r, f"execute {tool_name}")
            return r.json()

    def get_task_status(self, task_id: str) -> dict:
        return self.execute_tool("get-task-status", {"taskId": task_id})

    def wait_for_task(self, task_id: str, timeout_sec: int = 900, poll: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout_sec
        last = None
        while time.monotonic() < deadline:
            last = self.get_task_status(task_id)
            status = str(self._find(last, ("status", "state", "taskStatus")) or "").lower()
            if status in ("completed", "succeeded", "success", "done"):
                return last
            if status in ("failed", "error", "cancelled", "canceled", "expired"):
                raise PlayCutError(f"Задача провалилась: {last}")
            time.sleep(poll)
        raise PlayCutError(f"Таймаут задачи {task_id}. Последний статус: {last}")

    def generate_video_from_text(
        self,
        prompt: str,
        model: str = "grok-imagine-video",
        aspect_ratio: str = "16:9",
        duration_seconds: int = 6,
        resolution: str = "720p",
        wait: bool = True,
    ) -> dict:
        payload = {
            "prompt": prompt.strip(),
            "model": model,
            "aspectRatio": aspect_ratio,
            "durationSeconds": int(duration_seconds),
            "resolution": resolution,
        }
        created = self.execute_tool("generate-video-from-text", payload)
        if not wait:
            return created
        task_id = self._find(created, ("taskId", "task_id", "id"))
        if not task_id:
            return created
        return self.wait_for_task(str(task_id))


def try_both_envs() -> dict:
    """Пробует prod и dev с текущего IP — сразу видно, какой проходит."""
    results = {}
    for name in ("prod", "dev"):
        try:
            results[name] = PlayCutProvider(env=name).check_access()
        except Exception as e:
            results[name] = {
                "ok": False,
                "base_url": BASE_URLS[name],
                "error": str(e)[:800],
            }
    return results
