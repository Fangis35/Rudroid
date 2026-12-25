
import os
import io
import json
import asyncio
import discord
import httpx

from pathlib import Path
from discord.ext import commands
from discord import app_commands
from dotenv import load_dotenv


# -------------------------
# PROVIDERS
# -------------------------
from providers.deepseek import DeepSeekProvider, DeepSeekError
from providers.seedance import SeedanceProvider, SeedanceError
from providers.dddai import DDDAIProvider, DDDAIError
from providers.grok import GrokProvider, GrokError
from providers.seedance25 import Seedance25Provider, Seedance25Error
from providers.mimo import MiMoProvider, MiMoError
from providers.ltx23 import LTX23Provider, LTX23Error
from providers.ltx25 import LTX25Provider, LTX25Error
from providers.minimax import MiniMaxProvider, MiniMaxError
from providers.qwen_image import QwenImageProvider, QwenImageError
from providers.picxstudio import PicxStudioProvider, PicxStudioError
from providers.vivago import VivagoProvider, VivagoError
from providers.uvera import UveraProvider, UveraError
from providers.videogen import VideoGenProvider, VideoGenError
from providers.beginstudio import BeginStudioProvider, BeginStudioError


# -------------------------
# OTARI PROVIDER
# -------------------------
class OtariError(Exception):
    pass


class OtariProvider:
    BASE_URL = "https://eu.api.otari.ai/api/v1"
    MODEL = "minimax/minimax-h3"

    async def generate_video(
        self,
        prompt: str,
        seconds: int = 5,
        resolution: str = "768P",
        first_frame=None,
        last_frame=None,
        reference_images=None,
        reference_audios=None,
        on_status=None,
    ):
        api_key = os.getenv("OTARI_API_KEY")

        if not api_key:
            raise OtariError("Не задан OTARI_API_KEY в ENV.")

        if not prompt.strip():
            raise OtariError("Промпт не может быть пустым.")

        if not 4 <= seconds <= 15:
            raise OtariError("MiniMax H3 поддерживает длительность от 4 до 15 секунд.")

        if resolution not in ("768P", "2K"):
            raise OtariError("Доступное качество: 768P или 2K.")

        reference_images = reference_images or []
        reference_audios = reference_audios or []

        if len(reference_images) > 9:
            raise OtariError("Максимум 9 изображений-референсов.")

        if len(reference_audios) > 3:
            raise OtariError("Максимум 3 аудио-референса.")

        has_frames = bool(first_frame or last_frame)
        has_references = bool(reference_images or reference_audios)

        if has_frames and has_references:
            raise OtariError(
                "Нельзя совмещать первый/последний кадр "
                "с обычными референсами."
            )

        if reference_audios and not reference_images:
            raise OtariError(
                "Для аудио-референсов требуется хотя бы "
                "одно изображение."
            )

        payload = {
            "model": self.MODEL,
            "prompt": prompt.strip(),
            "seconds": seconds,
            "resolution": resolution,
        }

        if first_frame:
            payload["first_frame"] = first_frame

        if last_frame:
            payload["last_frame"] = last_frame

        if reference_images:
            payload["reference_images"] = reference_images

        if reference_audios:
            payload["reference_audios"] = reference_audios

        headers = {
            "Otari-Key": api_key,
        }

        timeout = httpx.Timeout(
            60.0,
            connect=30.0,
            read=60.0,
            write=60.0,
        )

        try:
            async with httpx.AsyncClient(
                base_url=os.getenv("WAN21_API_BASE_URL", self.BASE_URL).rstrip("/"),
                headers=headers,
                timeout=timeout,
            ) as client:

                response = await client.post(
                    "/videos",
                    json=payload,
                )

                if response.is_error:
                    raise OtariError(
                        f"HTTP {response.status_code}: "
                        f"{response.text[:1200]}"
                    )

                video = response.json()
                video_id = video.get("id")

                if not video_id:
                    raise OtariError(
                        f"Otari не вернул ID задачи: {video}"
                    )

                if on_status:
                    await on_status(video.get("status", "queued"), video.get("progress"))

                deadline = asyncio.get_running_loop().time() + 600

                while video.get("status") in ("queued", "in_progress"):

                    if asyncio.get_running_loop().time() >= deadline:
                        raise OtariError(
                            f"Превышено время ожидания. ID задачи: {video_id}"
                        )

                    await asyncio.sleep(5)

                    response = await client.get(
                        f"/videos/{video_id}"
                    )

                    if response.is_error:
                        raise OtariError(
                            f"Ошибка проверки задачи: HTTP "
                            f"{response.status_code}: "
                            f"{response.text[:1000]}"
                        )

                    video = response.json()
                    if on_status:
                        await on_status(video.get("status", "unknown"), video.get("progress"))

                if video.get("status") == "failed":
                    raise OtariError(
                        f"Генерация не удалась: {video.get('error')}"
                    )

                if video.get("status") != "completed":
                    raise OtariError(
                        f"Неизвестный статус задачи: {video.get('status')}"
                    )

                response = await client.get(
                    f"/videos/{video_id}/content"
                )

                if response.is_error:
                    raise OtariError(
                        f"Ошибка скачивания: HTTP {response.status_code}"
                    )

                if not response.content:
                    raise OtariError("Otari вернул пустой видеофайл.")

                return response.content

        except httpx.TimeoutException:
            raise OtariError("Превышено время ожидания Otari.")

        except httpx.HTTPError as e:
            raise OtariError(f"Ошибка соединения с Otari: {e}")

        except OtariError:
            raise

        except Exception as e:
            raise OtariError(f"Неизвестная ошибка Otari: {e}")


# -------------------------
# WAN 2.1 / SEEDANCE COMPATIBLE API
# -------------------------
class Wan21SeedanceProvider:
    BASE_URL = "http://183.240.64.30:8000"

    @staticmethod
    def _walk(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from Wan21SeedanceProvider._walk(child)
        elif isinstance(value, list):
            for child in value:
                yield from Wan21SeedanceProvider._walk(child)

    @classmethod
    def _find_value(cls, data, keys):
        for item in cls._walk(data):
            for key in keys:
                value = item.get(key)
                if value is not None and value != "":
                    return value
        return None

    async def _request(self, method, path, token, **kwargs):
        headers = {
            "Authorization": f"Bearer {token}",
            "X-API-Key": token,
            "Accept": "application/json",
        }
        timeout = httpx.Timeout(90.0, connect=25.0)
        async with httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers=headers,
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            response = await client.request(method, path, **kwargs)
            if response.is_error:
                try:
                    detail = response.json()
                except Exception:
                    detail = response.text[:700]
                raise RuntimeError(
                    f"API HTTP {response.status_code}: {str(detail)[:900]}"
                )
            return response

    async def generate(self, mode, prompt, duration, ratio, negative_prompt="", seed=-1, on_status=None):
        token = os.getenv("WAN21_API_TOKEN", "").strip()
        if not token:
            raise RuntimeError("Не задан WAN21_API_TOKEN в ENV.")

        if not prompt.strip():
            raise RuntimeError("Промпт не может быть пустым.")
        if duration not in range(2, 8):
            raise RuntimeError("Длительность должна быть от 2 до 7 секунд.")

        if self.BASE_URL.lower().startswith("http://"):
            if os.getenv("WAN21_ALLOW_INSECURE", "").strip().lower() not in ("1", "true", "yes"):
                raise RuntimeError(
                    "API использует HTTP без шифрования. Для теста добавь WAN21_ALLOW_INSECURE=true в ENV. "
                    "Не используй постоянный или важный токен по HTTP."
                )

        ratio_to_size = {
            "16:9": "832*480",
            "9:16": "480*832",
            "1:1": "624*624",
        }
        if ratio not in ratio_to_size:
            raise RuntimeError("Поддерживаются пропорции 16:9, 9:16 и 1:1.")

        if mode == "wan21":
            payload = {
                "prompt": prompt,
                "negative_prompt": negative_prompt or "",
                "size": ratio_to_size[ratio],
                "frame_num": duration * 16 + 1,
                "sampling_steps": 15,
                "guide_scale": 5.0,
                "shift": 5.0,
                "seed": seed,
            }
            create_path = "/v1/videos/generations"
            status_template = "/v1/tasks/{task_id}"
            title = "Wan2.1"
        else:
            payload = {
                "prompt": prompt,
                "negative_prompt": negative_prompt or "",
                "duration": duration,
                "aspect_ratio": ratio,
            }
            create_path = "/ext/seedance/v1/videos/generations"
            status_template = "/ext/seedance/v1/videos/tasks/{task_id}"
            title = "Seedance-compatible"

        try:
            response = await self._request(
                "POST", create_path, token, params={"wait": 0}, json=payload
            )
            try:
                result = response.json()
            except Exception:
                raise RuntimeError("API вернул не JSON при создании задачи.")

            task_id = self._find_value(
                result, ("task_id", "taskId", "task", "id", "job_id", "jobId")
            )
            if isinstance(task_id, (dict, list)):
                task_id = None

            video_url = self._find_value(
                result, ("video_url", "videoUrl", "download_url", "downloadUrl")
            )
            content_id = self._find_value(
                result, ("content_id", "contentId", "video_id", "videoId")
            )

            if video_url and isinstance(video_url, str) and video_url.startswith("https://"):
                video_response = await self._request("GET", video_url, token)
                return video_response.content

            if not task_id and not content_id:
                raise RuntimeError(
                    "Не удалось определить task_id/content_id в ответе API. "
                    f"Ответ сервера: {str(result)[:1100]}"
                )

            if on_status:
                await on_status("queued")

            deadline = asyncio.get_running_loop().time() + 1800
            last_status = None
            while asyncio.get_running_loop().time() < deadline:
                if content_id:
                    file_response = await self._request(
                        "GET", f"/v1/videos/{content_id}/file", token
                    )
                    content_type = file_response.headers.get("content-type", "")
                    if file_response.content and (
                        "video" in content_type or file_response.content[:4] == b"\x00\x00\x00"
                        or file_response.content[:3] == b"\xff\xd8\xff"
                    ):
                        return file_response.content
                    if file_response.content and not content_type.startswith("application/json"):
                        return file_response.content

                if not task_id:
                    raise RuntimeError(
                        "Получен content_id, но файл не удалось скачать; task_id отсутствует."
                    )

                status_response = await self._request(
                    "GET", status_template.format(task_id=task_id), token
                )
                try:
                    status_data = status_response.json()
                except Exception:
                    raise RuntimeError("API вернул не JSON при проверке статуса задачи.")

                status = str(self._find_value(
                    status_data, ("status", "state", "task_status", "taskStatus")
                ) or "processing").lower()

                if status != last_status:
                    last_status = status
                    if on_status:
                        await on_status(status)

                content_id = self._find_value(
                    status_data, ("content_id", "contentId", "video_id", "videoId")
                ) or content_id
                video_url = self._find_value(
                    status_data, ("video_url", "videoUrl", "download_url", "downloadUrl")
                )

                if video_url and isinstance(video_url, str) and video_url.startswith("https://"):
                    video_response = await self._request("GET", video_url, token)
                    if video_response.content:
                        return video_response.content

                if status in ("failed", "error", "cancelled", "canceled"):
                    detail = self._find_value(
                        status_data, ("error", "message", "detail", "reason")
                    ) or str(status_data)[:700]
                    raise RuntimeError(f"Генерация завершилась ошибкой: {str(detail)[:800]}")

                if status in ("completed", "complete", "success", "succeeded", "done"):
                    if content_id:
                        file_response = await self._request(
                            "GET", f"/v1/videos/{content_id}/file", token
                        )
                        if file_response.content:
                            return file_response.content
                    raise RuntimeError(
                        "Задача завершена, но API не вернул content_id или доступный файл. "
                        f"Ответ: {str(status_data)[:900]}"
                    )

                await asyncio.sleep(8)

            raise RuntimeError("Истекло время ожидания генерации (30 минут).")
        except httpx.TimeoutException:
            raise RuntimeError("Тайм-аут при обращении к API.")
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Ошибка соединения с API: {type(exc).__name__}: {str(exc)[:500]}")


# -------------------------
# ENVIRONMENT
# -------------------------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

TOKEN = os.getenv("DISCORD_TOKEN")
OWNER_ID_RAW = os.getenv("OWNER_ID")

if not TOKEN:
    raise ValueError("DISCORD_TOKEN не найден в .env")

if not OWNER_ID_RAW or not OWNER_ID_RAW.isdigit():
    raise ValueError("OWNER_ID не найден или указан неправильно в .env")

OWNER_ID = int(OWNER_ID_RAW)


# -------------------------
# ALLOWED SERVERS
# -------------------------
ALLOWED_SERVERS_FILE = BASE_DIR / "allowed_servers.json"


def load_allowed_servers():
    try:
        if not ALLOWED_SERVERS_FILE.exists():
            return set()

        with open(ALLOWED_SERVERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, list):
            print("allowed_servers.json должен содержать JSON-массив")
            return set()

        return {str(item) for item in data if str(item).isdigit()}

    except Exception as e:
        print(f"Ошибка загрузки allowed_servers.json: {e}")
        return set()


def save_allowed_servers():
    try:
        with open(ALLOWED_SERVERS_FILE, "w", encoding="utf-8") as f:
            json.dump(
                sorted(allowed_servers),
                f,
                ensure_ascii=False,
                indent=4
            )
    except Exception as e:
        print(f"Ошибка сохранения allowed_servers.json: {e}")
        raise


allowed_servers = load_allowed_servers()


# -------------------------
# PROVIDER INSTANCES
# -------------------------
deepseek = DeepSeekProvider()
seedance = SeedanceProvider()
dddai = DDDAIProvider()
grok = GrokProvider()
sd25 = Seedance25Provider()
mimo = MiMoProvider()
ltx23 = LTX23Provider()
ltx25 = LTX25Provider()
minimax = MiniMaxProvider()
qwenimage = QwenImageProvider()
picxstudio = PicxStudioProvider()
otari = OtariProvider()
vivago = VivagoProvider()
uvera = UveraProvider()
wan21_seedance = Wan21SeedanceProvider()


# -------------------------
# DISCORD BOT / WHITELIST
# -------------------------
intents = discord.Intents.default()


class WhitelistTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        command = interaction.command
        command_name = command.name if command else ""
        admin_commands = {"allowserver", "denyserver", "serverlist", "userlookup", "videogencheck"}

        if command_name in admin_commands:
            if interaction.user.id != OWNER_ID:
                await interaction.response.send_message(
                    "У тебя нет доступа к этой команде.",
                    ephemeral=True
                )
                return False
            return True

        if interaction.guild is None:
            await interaction.response.send_message(
                "Бот работает только на разрешённых серверах.",
                ephemeral=True
            )
            return False

        if str(interaction.guild.id) not in allowed_servers:
            await interaction.response.send_message(
                "Этот сервер не имеет доступа к Rudroid.",
                ephemeral=True
            )
            return False

        return True


class MyBot(commands.Bot):
    async def setup_hook(self):
        # Определяем внешний исходящий IP хостинга для возможного IP allowlist API.
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0),
                follow_redirects=True,
            ) as ip_client:
                ip_response = await ip_client.get("https://api.ipify.org")
                ip_response.raise_for_status()
                outbound_ip = ip_response.text.strip()
                if outbound_ip and len(outbound_ip) <= 64:
                    print(f"Внешний IP сервера (egress): {outbound_ip}")
                else:
                    print("Не удалось определить внешний IP сервера: неожиданный ответ.")
        except Exception as ip_error:
            print(
                "Не удалось определить внешний IP сервера: "
                f"{type(ip_error).__name__}: {str(ip_error)[:250]}"
            )

        commands_list = self.tree.get_commands()

        print("КОМАНДЫ В ДЕРЕВЕ:")
        for command in commands_list:
            print(f"- /{command.name}")

        synced = await self.tree.sync()

        # Глобальные команды Discord могут обновляться с задержкой.
        # На разрешённых серверах регистрируем копии как guild-команды,
        # чтобы новые команды и варианты выбора появлялись сразу.
        for server_id in sorted(allowed_servers):
            try:
                guild = discord.Object(id=int(server_id))
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                print(f"Команды обновлены для сервера: {server_id}")
            except Exception as e:
                print(f"Не удалось обновить команды сервера {server_id}: {e}")

        print("\nКОМАНДЫ НА DISCORD:")
        for command in synced:
            print(f"- /{command.name}")

        print(f"\nВсего глобально синхронизировано: {len(synced)}")
        print(f"Rudroid запущен: {self.user}")
        print(f"Разрешённых серверов: {len(allowed_servers)}")


bot = MyBot(
    command_prefix="!",
    intents=intents,
    tree_cls=WhitelistTree
)


# -------------------------
# HELPERS
# -------------------------
async def send_long_text(
    interaction: discord.Interaction,
    text: str,
    prefix: str = "",
    ephemeral: bool = False,
):
    text = str(text or "").strip()

    if not text:
        await interaction.followup.send(
            "Модель вернула пустой ответ.",
            ephemeral=ephemeral,
        )
        return

    first = True

    for start in range(0, len(text), 1900):
        part = text[start:start + 1900]

        if first and prefix:
            part = prefix + part

        await interaction.followup.send(part, ephemeral=ephemeral)
        first = False


def attachment_is_image(attachment: discord.Attachment, allowed=None) -> bool:
    content_type = attachment.content_type or ""

    if allowed is not None:
        return content_type in allowed

    return content_type.startswith("image/")


async def download_video_url(video_url: str) -> bytes:
    timeout = httpx.Timeout(180.0, connect=30.0)

    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
    ) as client:
        response = await client.get(video_url)
        response.raise_for_status()

        if not response.content:
            raise RuntimeError("Ссылка провайдера вернула пустое видео.")

        return response.content


async def upload_video_to_catbox(video_bytes: bytes, filename: str) -> str:
    timeout = httpx.Timeout(300.0, connect=30.0, read=300.0, write=300.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.post(
            "https://catbox.moe/user/api.php",
            data={"reqtype": "fileupload"},
            files={"fileToUpload": (filename, video_bytes, "video/mp4")},
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; Rudroid/1.0)",
                "Accept": "*/*",
                "Referer": "https://catbox.moe/",
            },
        )
        if response.is_error:
            detail = response.text[:500].strip() or "(пустой ответ)"
            raise RuntimeError(
                f"Catbox HTTP {response.status_code}: {detail}"
            )
        url = response.text.strip()
        if not url.startswith("https://files.catbox.moe/"):
            raise RuntimeError(f"Catbox вернул неожиданный ответ: {url[:300]}")
        return url


async def upload_video_to_fal(video_bytes: bytes, filename: str) -> str:
    if not os.getenv("FAL_KEY", "").strip():
        raise RuntimeError("Не задан FAL_KEY для резервной загрузки.")

    import fal_client

    # В fal-client 1.x upload() — асинхронная функция.
    # Её нужно await-ить, иначе возвращается coroutine вместо URL.
    url = await fal_client.upload(video_bytes, "video/mp4", filename)

    if not isinstance(url, str) or not url.startswith("https://"):
        raise RuntimeError("fal.ai не вернул корректную HTTPS-ссылку.")
    return url


async def send_video_or_link(
    interaction: discord.Interaction,
    video_bytes: bytes,
    filename: str,
    content: str = "Видео готово!",
    source_url: str = None,
    hide_service_names: bool = False,
) -> str:
    if not video_bytes:
        raise RuntimeError("Нельзя отправить пустой видеофайл.")

    # Сначала пробуем прикрепить файл напрямую в Discord для всех видео
    # размером до 20 MiB включительно. Реальный лимит сервера всё равно
    # проверит Discord; если он ниже или API вернёт 413, используем хостинг.
    discord_threshold = 20 * 1024 * 1024
    size_mb = len(video_bytes) / (1024 * 1024)

    if len(video_bytes) <= discord_threshold:
        try:
            await interaction.followup.send(
                content=content,
                file=discord.File(io.BytesIO(video_bytes), filename=filename),
            )
            return "discord"
        except discord.HTTPException as exc:
            is_size_error = (
                getattr(exc, "status", None) == 413
                or "too large" in str(exc).lower()
                or "entity too large" in str(exc).lower()
                or "maximum size" in str(exc).lower()
            )
            if not is_size_error:
                raise

    errors = []
    try:
        url = await upload_video_to_catbox(video_bytes, filename)
        upload_message = (
            f"{content}\nФайл слишком большой для Discord ({size_mb:.2f} МБ). "
            f"Ссылка на готовое видео: {url}"
            if hide_service_names else
            f"{content}\nФайл слишком большой для Discord ({size_mb:.2f} МБ). "
            f"Видео загружено на Catbox: {url}"
        )
        await interaction.followup.send(content=upload_message)
        return "catbox"
    except Exception as exc:
        errors.append(f"Catbox: {type(exc).__name__}: {str(exc)[:350]}")

    try:
        url = await upload_video_to_fal(video_bytes, filename)
        upload_message = (
            f"{content}\nФайл слишком большой для Discord ({size_mb:.2f} МБ). "
            f"Ссылка на готовое видео: {url}"
            if hide_service_names else
            f"{content}\nФайл слишком большой для Discord ({size_mb:.2f} МБ). "
            f"Резервная загрузка fal.ai: {url}"
        )
        await interaction.followup.send(content=upload_message)
        return "fal"
    except Exception as exc:
        errors.append(f"fal.ai: {type(exc).__name__}: {str(exc)[:350]}")

    if isinstance(source_url, str) and source_url.startswith("https://"):
        await interaction.followup.send(
            content=(
                f"{content}\nНе удалось загрузить файл на дополнительные хранилища. "
                "Вот исходная ссылка на готовое видео:\n"
                f"{source_url}"
            ),
        )
        return "source_link"

    raise RuntimeError(
        "Discord не принял видео, Catbox и fal.ai также не смогли загрузить файл. "
        + " | ".join(errors)
    )


# -------------------------
# USER LOOKUP BY DISCORD ID
# -------------------------
@bot.tree.command(
    name="userlookup",
    description="Показать ник и аватар пользователя по Discord ID"
)
@app_commands.describe(user_id="Discord ID пользователя")
async def userlookup(interaction: discord.Interaction, user_id: str):
    user_id = user_id.strip()

    if not user_id.isdigit():
        await interaction.response.send_message(
            "ID должен состоять только из цифр.",
            ephemeral=True,
        )
        return

    try:
        target_id = int(user_id)
        if target_id <= 0 or target_id > 2**64 - 1:
            raise ValueError

        await interaction.response.defer(ephemeral=True, thinking=True)

        member = None
        if interaction.guild is not None:
            try:
                member = await interaction.guild.fetch_member(target_id)
            except discord.NotFound:
                member = None
            except discord.Forbidden:
                member = None
            except discord.HTTPException:
                member = None

        target = member or await bot.fetch_user(target_id)

        display_name = (
            member.display_name
            if member is not None
            else (target.global_name or target.name)
        )
        username = f"@{target.name}"
        avatar_url = target.display_avatar.url

        embed = discord.Embed(
            title="Пользователь Discord",
            description=(
                f"**Ник:** {discord.utils.escape_markdown(display_name)}\n"
                f"**Username:** {discord.utils.escape_markdown(username)}\n"
                f"**ID:** `{target.id}`"
            ),
            color=discord.Color.blurple(),
        )
        embed.set_thumbnail(url=avatar_url)
        embed.set_image(url=avatar_url)
        embed.add_field(
            name="Аватар",
            value=f"[Открыть оригинал]({avatar_url})",
            inline=False,
        )

        await interaction.followup.send(embed=embed, ephemeral=True)

    except ValueError:
        await interaction.followup.send(
            "Укажи корректный Discord ID.",
            ephemeral=True,
        )
    except discord.NotFound:
        await interaction.followup.send(
            "Пользователь с таким ID не найден.",
            ephemeral=True,
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "Discord запретил получить данные этого пользователя.",
            ephemeral=True,
        )
    except discord.HTTPException as exc:
        await interaction.followup.send(
            f"Не удалось получить пользователя: HTTP {exc.status}.",
            ephemeral=True,
        )
    except Exception as exc:
        await interaction.followup.send(
            f"Ошибка поиска пользователя: {type(exc).__name__}: {str(exc)[:300]}",
            ephemeral=True,
        )


# -------------------------
# SERVER WHITELIST COMMANDS
# -------------------------
@bot.tree.command(
    name="allowserver",
    description="Разрешить серверу пользоваться Rudroid"
)
@app_commands.describe(server_id="ID Discord-сервера")
async def allowserver(interaction: discord.Interaction, server_id: str):
    server_id = server_id.strip()

    if not server_id.isdigit():
        await interaction.response.send_message(
            "ID сервера должен состоять только из цифр.",
            ephemeral=True
        )
        return

    if server_id in allowed_servers:
        await interaction.response.send_message(
            "Этот сервер уже имеет доступ.",
            ephemeral=True
        )
        return

    allowed_servers.add(server_id)

    try:
        save_allowed_servers()
    except Exception:
        allowed_servers.discard(server_id)
        await interaction.response.send_message(
            "Не удалось сохранить список серверов.",
            ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"Доступ разрешён для сервера `{server_id}`."
    )


@bot.tree.command(
    name="denyserver",
    description="Запретить серверу пользоваться Rudroid"
)
@app_commands.describe(server_id="ID Discord-сервера")
async def denyserver(interaction: discord.Interaction, server_id: str):
    server_id = server_id.strip()

    if not server_id.isdigit():
        await interaction.response.send_message(
            "ID сервера должен состоять только из цифр.",
            ephemeral=True
        )
        return

    if server_id not in allowed_servers:
        await interaction.response.send_message(
            "Этого сервера нет в списке разрешённых.",
            ephemeral=True
        )
        return

    allowed_servers.remove(server_id)

    try:
        save_allowed_servers()
    except Exception:
        allowed_servers.add(server_id)
        await interaction.response.send_message(
            "Не удалось сохранить список серверов.",
            ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"Доступ заблокирован для сервера `{server_id}`."
    )


@bot.tree.command(
    name="serverlist",
    description="Показать разрешённые серверы"
)
async def serverlist(interaction: discord.Interaction):
    if not allowed_servers:
        await interaction.response.send_message(
            "Пока нет разрешённых серверов.",
            ephemeral=True
        )
        return

    lines = []

    for server_id in sorted(allowed_servers):
        guild = bot.get_guild(int(server_id))

        if guild:
            lines.append(f"**{guild.name}** — `{server_id}`")
        else:
            lines.append(f"Неизвестный сервер — `{server_id}`")

    result = "Разрешённые серверы:\n\n" + "\n".join(lines)

    await interaction.response.send_message(
        result[:1900],
        ephemeral=True
    )


# -------------------------
# BASIC COMMANDS
# -------------------------
@bot.tree.command(name="ping", description="Проверить бота")
async def ping(interaction: discord.Interaction):
    ms = round(bot.latency * 1000)
    await interaction.response.send_message(f"Pong! Задержка: {ms}ms")


@bot.tree.command(name="hello", description="Приветствие")
async def hello(interaction: discord.Interaction):
    await interaction.response.send_message(
        f"Привет, {interaction.user.mention}!"
    )


@bot.tree.command(name="info", description="Информация о сервере")
async def info(interaction: discord.Interaction):
    if interaction.guild is None:
        await interaction.response.send_message(
            "Команда доступна только на сервере."
        )
        return

    embed = discord.Embed(
        title="Информация о сервере",
        description=interaction.guild.name,
        color=discord.Color.blue(),
    )

    embed.add_field(
        name="Участников",
        value=interaction.guild.member_count or "Неизвестно"
    )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="avatar", description="Показать аватар")
async def avatar(interaction: discord.Interaction):
    embed = discord.Embed(
        title=f"Аватар {interaction.user.name}",
        color=discord.Color.blue(),
    )

    embed.set_image(url=interaction.user.display_avatar.url)

    await interaction.response.send_message(embed=embed)


# -------------------------
# ASK - DEEPSEEK
# -------------------------
async def run_ask_request(
    interaction: discord.Interaction,
    prompt: str,
    photo: discord.Attachment = None,
    file: discord.Attachment = None,
    ephemeral: bool = False,
):
    try:
        if photo and file:
            await interaction.followup.send(
                "Отправляй либо фото, либо файл.",
                ephemeral=ephemeral,
            )
            return

        if photo:
            if photo.size > 8 * 1024 * 1024:
                await interaction.followup.send(
                    "Фото слишком большое. Максимум 8 МБ.",
                    ephemeral=ephemeral,
                )
                return

            allowed = (
                "image/jpeg",
                "image/png",
                "image/webp",
                "image/gif"
            )

            if not attachment_is_image(photo, allowed):
                await interaction.followup.send(
                    "Неподдерживаемый формат изображения.",
                    ephemeral=ephemeral,
                )
                return

            image_bytes = await photo.read()

            answer = await asyncio.to_thread(
                deepseek.ask_image,
                prompt,
                image_bytes,
                photo.content_type
            )

        elif file:
            if file.size > 1024 * 1024:
                await interaction.followup.send(
                    "Файл слишком большой. Максимум 1 МБ.",
                    ephemeral=ephemeral,
                )
                return

            allowed_extensions = (".txt", ".md", ".py", ".json", ".csv")
            extension = Path(file.filename).suffix.lower()

            if extension not in allowed_extensions:
                await interaction.followup.send(
                    "Поддерживаются TXT, MD, PY, JSON и CSV.",
                    ephemeral=ephemeral,
                )
                return

            file_bytes = await file.read()

            answer = await asyncio.to_thread(
                deepseek.ask_file,
                prompt,
                file.filename,
                file_bytes
            )

        else:
            answer = await asyncio.to_thread(
                deepseek.ask,
                prompt
            )

        await send_long_text(
            interaction,
            answer,
            ephemeral=ephemeral,
        )

    except DeepSeekError as e:
        await interaction.followup.send(
            f"Ошибка DeepSeek: {str(e)[:1500]}",
            ephemeral=ephemeral,
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1500]}",
            ephemeral=ephemeral,
        )


class AskVisibilityView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        prompt: str,
        photo: discord.Attachment = None,
        file: discord.Attachment = None,
    ):
        super().__init__(timeout=120)
        self.owner_id = owner_id
        self.prompt = prompt
        self.photo = photo
        self.file = file

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Эти кнопки доступны только тому, кто вызвал /ask.",
                ephemeral=True,
            )
            return False
        return True

    async def choose_visibility(
        self,
        interaction: discord.Interaction,
        ephemeral: bool,
    ):
        for child in self.children:
            child.disabled = True

        await interaction.response.defer(
            ephemeral=ephemeral,
            thinking=True,
        )

        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

        await run_ask_request(
            interaction,
            self.prompt,
            self.photo,
            self.file,
            ephemeral=ephemeral,
        )
        self.stop()

    @discord.ui.button(label="True", style=discord.ButtonStyle.success)
    async def private_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self.choose_visibility(interaction, True)

    @discord.ui.button(label="False", style=discord.ButtonStyle.secondary)
    async def public_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await self.choose_visibility(interaction, False)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


@bot.tree.command(
    name="ask",
    description="Вопрос DeepSeek, фото или текстовый файл"
)
@app_commands.describe(
    prompt="Твой вопрос",
    photo="Необязательное изображение",
    file="Необязательный текстовый файл",
)
async def ask(
    interaction: discord.Interaction,
    prompt: str,
    photo: discord.Attachment = None,
    file: discord.Attachment = None,
):
    view = AskVisibilityView(
        owner_id=interaction.user.id,
        prompt=prompt,
        photo=photo,
        file=file,
    )

    await interaction.response.send_message(
        "Показывать ответ DeepSeek только тебе?\n"
        "**True** — приватно, **False** — публично.",
        view=view,
        ephemeral=True,
    )


# -------------------------
# QWEN IMAGE 3 - SMERTAPI
# -------------------------
@bot.tree.command(
    name="qwenimage",
    description="Создать изображение через Qwen Image 3"
)
@app_commands.describe(prompt="Описание изображения")
async def qwenimage_command(
    interaction: discord.Interaction,
    prompt: str
):
    if not prompt.strip():
        await interaction.response.send_message(
            "Промпт не должен быть пустым.",
            ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)

    try:
        image_bytes = await qwenimage.generate(prompt)

        if not image_bytes:
            raise QwenImageError("API вернул пустое изображение.")

        image_file = discord.File(
            io.BytesIO(image_bytes),
            filename="qwen_image_3.png",
        )

        await interaction.followup.send(
            content="Qwen Image 3 — изображение готово!",
            file=image_file,
        )

    except QwenImageError as e:
        await interaction.followup.send(
            f"Ошибка Qwen Image 3: {str(e)[:1700]}"
        )

    except discord.HTTPException as e:
        await interaction.followup.send(
            f"Не удалось отправить изображение в Discord: {str(e)[:1200]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка Qwen Image 3: {str(e)[:1500]}"
        )



# -------------------------
# PICXSTUDIO IMAGE GENERATION
# -------------------------
@bot.tree.command(
    name="picximage",
    description="Создать изображение через Gemini Flash Image",
)
@app_commands.describe(
    prompt="Описание изображения",
    size="Размер изображения",
    aspect_ratio="Соотношение сторон",
)
@app_commands.choices(
    size=[
        app_commands.Choice(name="1K", value="1K"),
        app_commands.Choice(name="2K", value="2K"),
        app_commands.Choice(name="4K", value="4K"),
    ],
    aspect_ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
        app_commands.Choice(name="4:3", value="4:3"),
        app_commands.Choice(name="3:4", value="3:4"),
        app_commands.Choice(name="3:2", value="3:2"),
        app_commands.Choice(name="2:3", value="2:3"),
        app_commands.Choice(name="21:9", value="21:9"),
    ],
)
async def picximage_command(
    interaction: discord.Interaction,
    prompt: str,
    size: app_commands.Choice[str] = None,
    aspect_ratio: app_commands.Choice[str] = None,
):
    if not prompt.strip():
        await interaction.response.send_message(
            "Промпт не должен быть пустым.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(thinking=True)
    progress = await interaction.followup.send(
        "**Генерация изображения**\nОтправляю запрос…",
        wait=True,
    )

    try:
        image_bytes = await picxstudio.generate(
            prompt=prompt,
            size=size.value if size else "1K",
            aspect_ratio=aspect_ratio.value if aspect_ratio else "16:9",
        )
        if not image_bytes:
            raise PicxStudioError("API вернул пустое изображение.")

        image_file = discord.File(
            io.BytesIO(image_bytes),
            filename="picxstudio_image.png",
        )
        await progress.edit(content="**Изображение готово!**")
        await interaction.followup.send(
            content="Gemini Flash Image — изображение готово!",
            file=image_file,
        )
        await send_long_text(
            interaction,
            prompt,
            prefix="**Использованный промпт:**\n",
        )

    except PicxStudioError as exc:
        print(f"[PICXSTUDIO_ERROR] {type(exc).__name__}: {exc}")
        await progress.edit(
            content="**Не удалось создать изображение. Подробности доступны в логах сервера.**"
        )
    except discord.HTTPException as exc:
        await progress.edit(
            content=f"**Discord не смог отправить изображение:** {str(exc)[:700]}"
        )
    except Exception as exc:
        print(f"[PICXSTUDIO_UNEXPECTED] {type(exc).__name__}: {exc}")
        await progress.edit(
            content="**Произошла непредвиденная ошибка генерации. Подробности в логах сервера.**"
        )


# -------------------------
# VIDEO - FAL.AI SEEDANCE
# -------------------------
@bot.tree.command(name="video", description="Создать видео через Seedance")
@app_commands.describe(prompt="Описание видео")
async def video(interaction: discord.Interaction, prompt: str):
    await interaction.response.defer(thinking=True)

    try:
        video_url = await asyncio.to_thread(
            seedance.generate_video,
            prompt,
            duration="5",
            resolution="720p",
            aspect_ratio="16:9",
        )

        video_bytes = await download_video_url(video_url)
        await send_video_or_link(
            interaction, video_bytes, "seedance.mp4", "Видео готово!"
        )

    except SeedanceError as e:
        await interaction.followup.send(
            f"Ошибка Seedance: {str(e)[:1500]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1500]}"
        )


# -------------------------
# VIDEOMINI - DDD AI
# -------------------------
@bot.tree.command(
    name="videomini",
    description="Создать видео через Seedance 2.0 Mini"
)
@app_commands.describe(prompt="Описание видео")
async def videomini(interaction: discord.Interaction, prompt: str):
    await interaction.response.defer(thinking=True)

    try:
        video_url = await asyncio.to_thread(
            dddai.generate_video,
            prompt,
            duration="5",
            resolution="720p",
            aspect_ratio="16:9",
        )

        video_bytes = await download_video_url(video_url)
        await send_video_or_link(
            interaction, video_bytes, "seedance_mini.mp4",
            "Seedance 2.0 Mini — видео готово!"
        )

    except DDDAIError as e:
        await interaction.followup.send(
            f"Ошибка DDD AI: {str(e)[:1500]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1500]}"
        )


# -------------------------
# GROK IMAGINE VIDEO
# -------------------------
@bot.tree.command(
    name="grokvideo",
    description="Создать видео через Grok Imagine"
)
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    aspect_ratio="Формат видео",
    photo1="Первая фотография",
    photo2="Вторая фотография",
    photo3="Третья фотография",
)
@app_commands.choices(
    duration=[
        app_commands.Choice(name=f"{i} секунд", value=i)
        for i in range(1, 11)
    ],
    aspect_ratio=[
        app_commands.Choice(name="Вертикальный 9:16", value="9:16"),
        app_commands.Choice(name="Горизонтальный 16:9", value="16:9"),
    ],
)
async def grokvideo(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Choice[int],
    aspect_ratio: app_commands.Choice[str],
    photo1: discord.Attachment = None,
    photo2: discord.Attachment = None,
    photo3: discord.Attachment = None,
):
    photos = [p for p in (photo1, photo2, photo3) if p is not None]
    allowed = ("image/jpeg", "image/png", "image/webp")

    for photo_item in photos:
        if not attachment_is_image(photo_item, allowed):
            await interaction.response.send_message(
                "Поддерживаются JPG, PNG и WEBP.",
                ephemeral=True
            )
            return

        if photo_item.size > 8 * 1024 * 1024:
            await interaction.response.send_message(
                "Максимальный размер фотографии — 8 МБ.",
                ephemeral=True
            )
            return

    await interaction.response.defer(thinking=True)

    try:
        image_urls = [photo_item.url for photo_item in photos]

        video_bytes = await asyncio.to_thread(
            grok.generate_video,
            prompt,
            duration.value,
            aspect_ratio.value,
            image_urls,
        )

        if not video_bytes:
            raise GrokError("Провайдер вернул пустой видеофайл.")
        await send_video_or_link(
            interaction, video_bytes, "grok_imagine.mp4",
            "Grok Imagine — видео готово!"
        )

    except GrokError as e:
        await interaction.followup.send(
            f"Ошибка Grok: {str(e)[:1500]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1500]}"
        )


# -------------------------
# SD25 - DEAPI SEEDANCE 2.5
# -------------------------
@bot.tree.command(
    name="sd25",
    description="Создать видео через Seedance 2.5"
)
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    ratio="Формат видео",
    resolution="Разрешение видео",
    generate_audio="Генерировать звук",
    photo="Необязательное изображение для первого кадра",
)
@app_commands.choices(
    ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
    ],
    resolution=[
        app_commands.Choice(name="480p", value="480p"),
        app_commands.Choice(name="720p", value="720p"),
        app_commands.Choice(name="1080p", value="1080p"),
    ],
)
async def sd25_command(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Range[int, 4, 30] = 5,
    ratio: str = "16:9",
    resolution: str = "720p",
    generate_audio: bool = True,
    photo: discord.Attachment = None,
):
    await interaction.response.defer(thinking=True)

    try:
        photo_bytes = None
        photo_filename = None
        photo_content_type = None

        if photo:
            allowed = ("image/jpeg", "image/png", "image/webp")

            if not attachment_is_image(photo, allowed):
                await interaction.followup.send(
                    "Поддерживаются JPG, PNG и WEBP."
                )
                return

            if photo.size > 10 * 1024 * 1024:
                await interaction.followup.send(
                    "Фотография слишком большая. Максимум 10 МБ."
                )
                return

            photo_bytes = await photo.read()
            photo_filename = photo.filename
            photo_content_type = photo.content_type

        video_bytes = await asyncio.to_thread(
            sd25.generate_video,
            prompt,
            duration,
            ratio,
            resolution,
            generate_audio,
            photo_bytes,
            photo_filename,
            photo_content_type,
        )

        if not video_bytes:
            raise Seedance25Error("Провайдер вернул пустой видеофайл.")
        await send_video_or_link(
            interaction, video_bytes, "seedance25.mp4",
            "Seedance 2.5 — видео готово!"
        )

    except Seedance25Error as e:
        await interaction.followup.send(
            f"Ошибка Seedance 2.5: {str(e)[:1800]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1800]}"
        )


# -------------------------
# ASSIS - LUFFY BOT
# -------------------------
@bot.tree.command(name="assis", description="Поговорить с Luffy Bot")
@app_commands.describe(
    prompt="Твоё сообщение или вопрос по фото",
    photo="Фотография для анализа",
)
async def assis(
    interaction: discord.Interaction,
    prompt: str,
    photo: discord.Attachment = None,
):
    await interaction.response.defer(thinking=True)

    try:
        if photo:
            if photo.size > 8 * 1024 * 1024:
                await interaction.followup.send(
                    "Фото слишком большое. Максимум 8 МБ."
                )
                return

            allowed = ("image/jpeg", "image/png", "image/webp")

            if not attachment_is_image(photo, allowed):
                await interaction.followup.send(
                    "Поддерживаются JPG, PNG и WEBP."
                )
                return

            image_bytes = await photo.read()

            answer = await asyncio.to_thread(
                mimo.ask_image,
                prompt,
                image_bytes,
                photo.content_type
            )

        else:
            answer = await asyncio.to_thread(
                mimo.ask,
                prompt
            )

        await send_long_text(
            interaction,
            answer,
            prefix="Luffy Bot:\n"
        )

    except MiMoError as e:
        await interaction.followup.send(
            f"Ошибка Luffy Bot: {str(e)[:1500]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка: {str(e)[:1500]}"
        )


# -------------------------
# LTX VIDEO - 2.3 / 2.5
# -------------------------
@bot.tree.command(
    name="ltxvid",
    description="Создать видео через LTX 2.3 или LTX 2.5"
)
@app_commands.choices(
    model=[
        app_commands.Choice(name="LTX 2.3", value="ltx23"),
        app_commands.Choice(name="LTX 2.5", value="ltx25"),
    ],
    frames=[
        app_commands.Choice(name="2 секунды", value=49),
        app_commands.Choice(name="5 секунд", value=121),
        app_commands.Choice(name="10 секунд", value=241),
    ],
)
@app_commands.describe(
    model="Выбери модель",
    prompt="Описание видео",
    frames="Длительность видео",
    photo="Необязательное исходное изображение",
)
async def ltxvid(
    interaction: discord.Interaction,
    model: app_commands.Choice[str],
    prompt: str,
    frames: app_commands.Choice[int],
    photo: discord.Attachment = None,
):
    await interaction.response.defer(thinking=True)

    if model.value == "ltx23":
        provider = ltx23
        error_name = "LTX 2.3"
        error_class = LTX23Error
    else:
        provider = ltx25
        error_name = "LTX 2.5"
        error_class = LTX25Error

    try:
        image_bytes = None
        filename = None
        content_type = None

        if photo:
            if photo.size > 10 * 1024 * 1024:
                await interaction.followup.send(
                    "Изображение больше 10 МБ."
                )
                return

            allowed = {
                "image/jpeg",
                "image/png",
                "image/webp",
                "image/gif",
                "image/bmp"
            }

            if not attachment_is_image(photo, allowed):
                await interaction.followup.send(
                    "Поддерживаются JPG, PNG, WEBP, GIF и BMP."
                )
                return

            image_bytes = await photo.read()
            filename = photo.filename
            content_type = photo.content_type

        progress_message = await interaction.followup.send(
            embed=discord.Embed(
                title=error_name,
                description=(
                    "Отправляем запрос на генерацию...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜"
                ),
                color=discord.Color.blurple(),
            ),
            wait=True,
        )

        request_id = await asyncio.to_thread(
            provider.submit,
            prompt,
            frames.value,
            image_bytes,
            filename,
            content_type
        )

        mode = "Изображение -> Видео" if photo else "Текст -> Видео"
        started = asyncio.get_running_loop().time()
        video_url = None

        while asyncio.get_running_loop().time() - started < 900:
            await asyncio.sleep(3)

            status_data = await asyncio.to_thread(
                provider.get_status,
                request_id
            )

            if not isinstance(status_data, dict):
                raise RuntimeError(
                    f"Неожиданный ответ статуса: {status_data}"
                )

            status = str(
                status_data.get("status", "processing")
            ).lower()

            progress = status_data.get("progress")

            if status in ("error", "failed"):
                raise RuntimeError(
                    str(status_data.get("error", status_data))[:1200]
                )

            if status in ("done", "completed", "success", "succeeded"):
                video_url = (
                    status_data.get("result_url")
                    or status_data.get("video_url")
                )

                if not video_url:
                    result = status_data.get("result", {})

                    if isinstance(result, dict):
                        video_url = (
                            result.get("result_url")
                            or result.get("video_url")
                        )

                if not video_url:
                    raise RuntimeError(
                        f"Ссылка на видео не найдена: {status_data}"
                    )

                break

            if status in ("pending", "queued"):
                description = (
                    "Ожидаем начала генерации...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Модель: {error_name}\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            elif isinstance(progress, (int, float)):
                percent = max(0, min(100, int(progress)))
                filled = min(8, percent // 13)
                bar = "■" * filled + "⬜" * (8 - filled)

                description = (
                    f"Видео готово на {percent}%\n\n"
                    f"{bar}\n\n"
                    f"Модель: {error_name}\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            else:
                description = (
                    "Видео генерируется...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Модель: {error_name}\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            await progress_message.edit(
                embed=discord.Embed(
                    title=error_name,
                    description=description,
                    color=discord.Color.blurple(),
                )
            )

        if not video_url:
            raise RuntimeError(
                "Время ожидания истекло. Проверь задачу в DeAPI."
            )

        await progress_message.edit(
            embed=discord.Embed(
                title=error_name,
                description="Скачиваем готовое видео...",
                color=discord.Color.green(),
            )
        )

        video_bytes = await asyncio.to_thread(
            provider.download,
            video_url
        )

        if not video_bytes:
            raise RuntimeError("Скачанное видео пустое.")

        await progress_message.edit(
            embed=discord.Embed(
                title=error_name,
                description="Генерация завершена! Отправляем видео...",
                color=discord.Color.green(),
            )
        )
        try:
            await send_video_or_link(
                interaction, video_bytes, f"{model.value}.mp4",
                f"{error_name}: видео готово!"
            )

        except discord.HTTPException as e:
            await interaction.followup.send(
                f"Не удалось отправить видео в Discord. "
                f"Размер файла: {len(video_bytes) / (1024 * 1024):.2f} МБ. "
                f"Ошибка: {str(e)[:1000]}\n\n"
                f"Ссылка на видео: {video_url}"
            )

    except error_class as e:
        await interaction.followup.send(
            f"Ошибка {error_name}: {str(e)[:1500]}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка {error_name}: {str(e)[:1500]}"
        )


# -------------------------
# MINIMAX - OLD PROVIDER
# -------------------------
@bot.tree.command(
    name="minimax",
    description="Создать видео через прежнего MiniMax-провайдера"
)
@app_commands.choices(
    duration=[
        app_commands.Choice(name="3 секунды", value=72),
        app_commands.Choice(name="5 секунд", value=120),
        app_commands.Choice(name="8 секунд", value=192),
        app_commands.Choice(name="10 секунд", value=240),
    ]
)
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    photo="Первый кадр (отдельный режим)",
    photo1="Референсное изображение 1",
    photo2="Референсное изображение 2",
    photo3="Референсное изображение 3",
    video="Референсное видео",
    audio1="Аудиореференс 1",
    audio2="Аудиореференс 2",
    audio3="Аудиореференс 3",
)
async def minimax_command(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Choice[int],
    photo: discord.Attachment = None,
    photo1: discord.Attachment = None,
    photo2: discord.Attachment = None,
    photo3: discord.Attachment = None,
    video: discord.Attachment = None,
    audio1: discord.Attachment = None,
    audio2: discord.Attachment = None,
    audio3: discord.Attachment = None,
):
    if not prompt.strip():
        await interaction.response.send_message(
            "Описание видео не может быть пустым.",
            ephemeral=True
        )
        return

    photos = [
        item for item in (photo1, photo2, photo3)
        if item is not None
    ]

    audios = [
        item for item in (audio1, audio2, audio3)
        if item is not None
    ]

    total_refs = len(photos) + (1 if video else 0) + len(audios)

    if total_refs > 3:
        await interaction.response.send_message(
            "Максимум 3 референсных файла суммарно.",
            ephemeral=True
        )
        return

    if photo and total_refs:
        await interaction.response.send_message(
            "Первый кадр photo нельзя совмещать с референсами. "
            "Используй photo1-photo3 вместо photo.",
            ephemeral=True
        )
        return

    if audios and not (photos or video):
        await interaction.response.send_message(
            "Для аудиореференсов нужно добавить хотя бы одно фото или видео.",
            ephemeral=True
        )
        return

    if photo and not attachment_is_image(
        photo,
        ("image/jpeg", "image/png", "image/webp")
    ):
        await interaction.response.send_message(
            "Первый кадр должен быть JPG, PNG или WEBP.",
            ephemeral=True
        )
        return

    for item in photos:
        if not (item.content_type or "").startswith("image/"):
            await interaction.response.send_message(
                "В поля photo1-photo3 можно добавлять только изображения.",
                ephemeral=True
            )
            return

    if video and not (video.content_type or "").startswith("video/"):
        await interaction.response.send_message(
            "В поле video нужно добавить видеофайл.",
            ephemeral=True
        )
        return

    for item in audios:
        if not (item.content_type or "").startswith("audio/"):
            await interaction.response.send_message(
                "В поля audio1-audio3 можно добавлять только аудиофайлы.",
                ephemeral=True
            )
            return

    attachments = (
        ([photo] if photo else [])
        + photos
        + ([video] if video else [])
        + audios
    )

    if any(item.size > 20 * 1024 * 1024 for item in attachments):
        await interaction.response.send_message(
            "Размер каждого вложения не должен превышать 20 МБ.",
            ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)

    video_bytes = None

    try:
        async def read_attachment(item):
            return {
                "data": await item.read(),
                "filename": item.filename,
                "content_type": (
                    item.content_type or "application/octet-stream"
                ),
            }

        first_frame = await read_attachment(photo) if photo else None
        image_refs = [await read_attachment(item) for item in photos]
        video_ref = await read_attachment(video) if video else None
        audio_refs = [await read_attachment(item) for item in audios]

        mode = (
            "Первый кадр -> Видео" if first_frame
            else "Генерация с референсами" if total_refs
            else "Текст -> Видео"
        )

        progress_message = await interaction.followup.send(
            embed=discord.Embed(
                title="MiniMax H3",
                description=(
                    "Отправляем запрос на генерацию...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜"
                ),
                color=discord.Color.blurple(),
            ),
            wait=True,
        )

        request_id = await asyncio.to_thread(
            minimax.submit,
            prompt,
            duration.value,
            first_frame["data"] if first_frame else None,
            first_frame["filename"] if first_frame else None,
            first_frame["content_type"] if first_frame else None,
            image_refs=image_refs,
            video_ref=video_ref,
            audio_refs=audio_refs,
        )

        started = asyncio.get_running_loop().time()
        video_url = None

        while asyncio.get_running_loop().time() - started < 900:
            await asyncio.sleep(5)

            status_data = await asyncio.to_thread(
                minimax.get_status,
                request_id
            )

            if not isinstance(status_data, dict):
                raise MiniMaxError(
                    f"Неожиданный ответ статуса: {status_data}"
                )

            status = str(
                status_data.get("status", "processing")
            ).lower()

            if status in ("error", "failed"):
                raise MiniMaxError(
                    str(status_data.get("error", status_data))[:1200]
                )

            if status in ("done", "completed", "success", "succeeded"):
                video_url = (
                    status_data.get("result_url")
                    or status_data.get("video_url")
                )

                if not video_url:
                    result = status_data.get("result", {})

                    if isinstance(result, dict):
                        video_url = (
                            result.get("result_url")
                            or result.get("video_url")
                        )

                if not video_url:
                    raise MiniMaxError(
                        f"Ссылка на видео не найдена: {status_data}"
                    )

                break

            progress = status_data.get("progress")

            if status in ("pending", "queued"):
                description = (
                    "Ожидаем начала генерации...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            elif isinstance(progress, (int, float)):
                percent = max(0, min(100, int(progress)))
                filled = percent * 8 // 100
                bar = "■" * filled + "⬜" * (8 - filled)

                description = (
                    f"Видео готово на {percent}%\n\n"
                    f"{bar}\n\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            else:
                description = (
                    "Видео генерируется...\n\n"
                    "⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Режим: {mode}\n"
                    f"Статус: `{status}`"
                )

            await progress_message.edit(
                embed=discord.Embed(
                    title="MiniMax H3",
                    description=description,
                    color=discord.Color.blurple(),
                )
            )

        if not video_url:
            raise MiniMaxError(
                "Время ожидания истекло. Проверь задачу у провайдера."
            )

        await progress_message.edit(
            embed=discord.Embed(
                title="MiniMax H3",
                description="Скачиваем готовое видео...",
                color=discord.Color.green(),
            )
        )

        video_bytes = await asyncio.to_thread(
            minimax.download,
            video_url
        )

        if not video_bytes:
            raise MiniMaxError("Скачанное видео пустое.")
        await send_video_or_link(
            interaction, video_bytes, "minimax_h3.mp4",
            "MiniMax H3 — видео готово!"
        )

    except MiniMaxError as e:
        await interaction.followup.send(
            f"Ошибка MiniMax: {str(e)[:1500]}"
        )

    except discord.HTTPException as e:
        size_text = ""

        if video_bytes:
            size_text = (
                f"\nРазмер файла: "
                f"{len(video_bytes) / (1024 * 1024):.2f} МБ"
            )

        await interaction.followup.send(
            f"Ошибка отправки видео в Discord: "
            f"{str(e)[:1000]}{size_text}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Ошибка MiniMax: {str(e)[:1500]}"
        )



# -------------------------
# OTARI MINIMAX H3
# -------------------------
async def run_otari_video(
    interaction: discord.Interaction,
    prompt: str,
    first_frame: discord.Attachment = None,
    last_frame: discord.Attachment = None,
    images=None,
    audios=None,
    seconds: int = 5,
    resolution: str = "768P",
):
    images = images or []
    audios = audios or []

    frame_attachments = [
        item for item in (first_frame, last_frame)
        if item is not None
    ]

    all_images = frame_attachments + images
    all_attachments = all_images + audios

    for item in all_images:
        if not (item.content_type or "").startswith("image/"):
            await interaction.response.send_message(
                f"{item.filename}: нужен файл изображения.",
                ephemeral=True
            )
            return

    for item in audios:
        if not (item.content_type or "").startswith("audio/"):
            await interaction.response.send_message(
                f"{item.filename}: нужен аудиофайл.",
                ephemeral=True
            )
            return

    if len(images) > 9:
        await interaction.response.send_message(
            "Максимум 9 изображений-референсов.",
            ephemeral=True
        )
        return

    if len(audios) > 3:
        await interaction.response.send_message(
            "Максимум 3 аудио-референса.",
            ephemeral=True
        )
        return

    if (first_frame or last_frame) and (images or audios):
        await interaction.response.send_message(
            "Первый/последний кадр нельзя совмещать "
            "с обычными референсами.",
            ephemeral=True
        )
        return

    if audios and not images:
        await interaction.response.send_message(
            "Для аудио-референсов добавь хотя бы одно изображение.",
            ephemeral=True
        )
        return

    if any(item.size > 20 * 1024 * 1024 for item in all_attachments):
        await interaction.response.send_message(
            "Размер каждого вложения не должен превышать 20 МБ.",
            ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)

    last_message = None

    async def update_status(status, progress=None):
        nonlocal last_message

        status_names = {
            "queued": "Запрос поставлен в очередь",
            "in_progress": "Видео генерируется",
            "completed": "Генерация завершена",
            "failed": "Ошибка генерации",
        }

        status_text = status_names.get(
            status,
            f"Статус: {status}"
        )

        progress_text = ""

        if isinstance(progress, (int, float)):
            progress_text = f"\nПрогресс: {progress}%"

        message = (
            "🎬 **Otari MiniMax H3**\n"
            f"⏱️ Длительность: {seconds} сек.\n"
            f"🖥️ Качество: {resolution}\n"
            f"🔄 {status_text}"
            f"{progress_text}"
        )

        if message != last_message:
            await interaction.edit_original_response(
                content=message
            )
            last_message = message

    try:
        image_urls = [item.url for item in images]
        audio_urls = [item.url for item in audios]

        video_bytes = await otari.generate_video(
            prompt=prompt,
            seconds=seconds,
            resolution=resolution,
            first_frame=first_frame.url if first_frame else None,
            last_frame=last_frame.url if last_frame else None,
            reference_images=image_urls,
            reference_audios=audio_urls,
            on_status=update_status,
        )

        if not video_bytes:
            raise OtariError("Otari вернул пустое видео.")
        await interaction.edit_original_response(
            content="✅ **Otari MiniMax H3 — видео готово!**",
            attachments=[],
        )

        await send_video_or_link(
            interaction, video_bytes, "otari_minimax_h3.mp4",
            "Otari MiniMax H3 — видео готово!"
        )

    except OtariError as e:
        await interaction.edit_original_response(
            content=f"❌ **Ошибка Otari:** {str(e)[:1500]}"
        )

    except discord.HTTPException as e:
        await interaction.followup.send(
            f"❌ Discord не смог отправить видео: {str(e)[:1200]}"
        )

    except Exception as e:
        await interaction.edit_original_response(
            content=f"❌ Ошибка MiniMax H3: {str(e)[:1500]}"
        )



# -------------------------
# OTARI SLASH COMMANDS
# -------------------------
async def _otari_command_entry(
    interaction: discord.Interaction,
    prompt: str,
    seconds: int,
    resolution: str,
    first_frame=None,
    last_frame=None,
    image1=None,
    image2=None,
    image3=None,
    image4=None,
    image5=None,
    image6=None,
    image7=None,
    image8=None,
    image9=None,
    audio1=None,
    audio2=None,
    audio3=None,
):
    images = [
        item for item in (
            image1, image2, image3, image4, image5,
            image6, image7, image8, image9
        )
        if item is not None
    ]
    audios = [
        item for item in (audio1, audio2, audio3)
        if item is not None
    ]
    await run_otari_video(
        interaction=interaction,
        prompt=prompt,
        seconds=seconds,
        resolution=resolution,
        first_frame=first_frame,
        last_frame=last_frame,
        images=images,
        audios=audios,
    )


@app_commands.choices(
    seconds=[
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
        app_commands.Choice(name="8 секунд", value=8),
        app_commands.Choice(name="9 секунд", value=9),
        app_commands.Choice(name="10 секунд", value=10),
        app_commands.Choice(name="11 секунд", value=11),
        app_commands.Choice(name="12 секунд", value=12),
        app_commands.Choice(name="13 секунд", value=13),
        app_commands.Choice(name="14 секунд", value=14),
        app_commands.Choice(name="15 секунд", value=15),
    ],
    quality=[
        app_commands.Choice(name="768P", value="768P"),
        app_commands.Choice(name="2K", value="2K"),
    ],
)
@bot.tree.command(
    name="otarivideo",
    description="Создать видео через Otari MiniMax H3"
)
async def otarivideo(
    interaction: discord.Interaction,
    prompt: str,
    seconds: app_commands.Choice[int],
    quality: app_commands.Choice[str],
    first_frame: discord.Attachment = None,
    last_frame: discord.Attachment = None,
    image1: discord.Attachment = None,
    image2: discord.Attachment = None,
    image3: discord.Attachment = None,
    image4: discord.Attachment = None,
    image5: discord.Attachment = None,
    image6: discord.Attachment = None,
    image7: discord.Attachment = None,
    image8: discord.Attachment = None,
    image9: discord.Attachment = None,
    audio1: discord.Attachment = None,
    audio2: discord.Attachment = None,
    audio3: discord.Attachment = None,
):
    await _otari_command_entry(
        interaction, prompt, seconds.value, quality.value,
        first_frame, last_frame,
        image1, image2, image3, image4, image5,
        image6, image7, image8, image9,
        audio1, audio2, audio3
    )


@app_commands.choices(
    seconds=[
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
        app_commands.Choice(name="8 секунд", value=8),
        app_commands.Choice(name="9 секунд", value=9),
        app_commands.Choice(name="10 секунд", value=10),
        app_commands.Choice(name="11 секунд", value=11),
        app_commands.Choice(name="12 секунд", value=12),
        app_commands.Choice(name="13 секунд", value=13),
        app_commands.Choice(name="14 секунд", value=14),
        app_commands.Choice(name="15 секунд", value=15),
    ],
    quality=[
        app_commands.Choice(name="768P", value="768P"),
        app_commands.Choice(name="2K", value="2K"),
    ],
)
@bot.tree.command(
    name="minimaxh3",
    description="Создать видео через MiniMax H3 (Otari)"
)
async def minimaxh3(
    interaction: discord.Interaction,
    prompt: str,
    seconds: app_commands.Choice[int],
    quality: app_commands.Choice[str],
    first_frame: discord.Attachment = None,
    last_frame: discord.Attachment = None,
    image1: discord.Attachment = None,
    image2: discord.Attachment = None,
    image3: discord.Attachment = None,
    image4: discord.Attachment = None,
    image5: discord.Attachment = None,
    image6: discord.Attachment = None,
    image7: discord.Attachment = None,
    image8: discord.Attachment = None,
    image9: discord.Attachment = None,
    audio1: discord.Attachment = None,
    audio2: discord.Attachment = None,
    audio3: discord.Attachment = None,
):
    await _otari_command_entry(
        interaction, prompt, seconds.value, quality.value,
        first_frame, last_frame,
        image1, image2, image3, image4, image5,
        image6, image7, image8, image9,
        audio1, audio2, audio3
    )






# -------------------------
# VIVAGO SESSION CHECK
# -------------------------
@bot.tree.command(
    name="media_check",
    description="Проверить авторизацию и загрузку файла без запуска генерации",
)
@app_commands.describe(file="Необязательный файл для проверки загрузки (изображение, видео или аудио)")
async def media_check(
    interaction: discord.Interaction,
    file: discord.Attachment | None = None,
):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        if file is None:
            await vivago.check_session()
            message = (
                "Авторизация Сервис генерации работает. URL загрузки получен; "
                "файл не загружался, генерация не запускалась и кредиты не расходовались. "
                "Чтобы проверить саму загрузку, приложи файл к команде /media_check."
            )
        else:
            content_type = file.content_type or ""
            if content_type.startswith("image/"):
                media_type = "image"
            elif content_type.startswith("video/"):
                media_type = "video"
            elif content_type.startswith("audio/"):
                media_type = "audio"
            else:
                raise VivagoError("Для проверки приложи изображение, видео или аудио.")
            await vivago._upload(file, media_type)
            message = (
                f"Загрузка файла ({media_type}) и проверка публичной ссылки прошли успешно. "
                "Генерация не запускалась, кредиты на генерацию не расходовались."
            )
        await interaction.followup.send(message, ephemeral=True)
    except VivagoError as e:
        await interaction.followup.send(
            f"Проверка Сервис генерации не пройдена: {str(e)[:1200]}",
            ephemeral=True,
        )
    except Exception as e:
        await interaction.followup.send(
            f"Неожиданная ошибка Сервис генерации: {type(e).__name__}: {str(e)[:700]}",
            ephemeral=True,
        )


# -------------------------
# VIVAGO SEEDANCE 2.0
# -------------------------
async def run_vivago_seedance(
    interaction: discord.Interaction,
    prompt: str,
    model: str,
    mode: str,
    duration: int,
    resolution: str,
    aspect_ratio: str,
    generate_audio: bool,
    images=None,
    videos=None,
    audios=None,
):
    images = images or []
    videos = videos or []
    audios = audios or []

    await interaction.response.defer(thinking=True)

    progress_message = await interaction.followup.send(
        "Сервис генерации: подготавливаем файлы и отправляем запрос…",
        wait=True,
    )

    last_diagnostic = ""
    model_label = {
        "seedance_2.0": "Seedance 2.0",
        "seedance_2.0_mini": "Seedance 2.0 mini",
        "seedance_2.5": "Seedance 2.5",
        "happywan_prime": "HappyWan Prime",
    }.get(model, "Seedance")

    async def update_status(message, progress=None):
        nonlocal last_diagnostic
        last_diagnostic = str(message or "")

        percent = None
        if isinstance(progress, (int, float)):
            percent = float(progress)
            if 0 <= percent <= 1:
                percent *= 100
            percent = max(0, min(100, percent))

        if percent is None:
            bar = "░" * 20
            progress_line = "Прогресс: ожидаем данные от сервиса"
        else:
            filled = int(round(percent / 5))
            bar = "█" * filled + "░" * (20 - filled)
            progress_line = f"Прогресс: **{percent:.0f}%**"

        content = (
            f"**{model_label}**\n"
            f"{progress_line}\n"
            f"`{bar}`\n"
            f"{last_diagnostic[:1400]}"
        )
        await progress_message.edit(content=content)

    try:
        video_bytes = await vivago.generate_video(
            prompt=prompt,
            model_id=model,
            mode=mode,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            generate_audio=generate_audio,
            images=images,
            videos=videos,
            audios=audios,
            on_status=update_status,
        )

        await progress_message.edit(
            content=f"**{model_label} — видео готово!**",
            attachments=[],
        )
        await send_video_or_link(
            interaction, video_bytes, "generated_video.mp4",
            f"{model_label} — видео готово!"
        )
        await send_long_text(
            interaction,
            prompt,
            prefix="**Использованный промпт:**\n",
        )
        if last_diagnostic:
            await interaction.followup.send(
                "**Диагностика завершённой генерации**\n"
                + last_diagnostic[:1700]
            )

    except VivagoError as e:
        error_text = str(e)
        if last_diagnostic and "Диагностика:" not in error_text:
            error_text += "\n\nПоследний статус задачи:\n" + last_diagnostic
        await progress_message.edit(
            content=f"**Ошибка Сервис генерации:** {error_text[:1800]}"
        )
    except discord.HTTPException as e:
        await progress_message.edit(
            content=f"Discord не смог отправить видео: {str(e)[:1000]}"
        )
    except Exception as e:
        await progress_message.edit(
            content=f"Неожиданная ошибка Сервис генерации: {type(e).__name__}: {str(e)[:1000]}"
        )


@app_commands.choices(
    model=[
        app_commands.Choice(name="Seedance 2.0", value="seedance_2.0"),
        app_commands.Choice(name="Seedance 2.0 mini", value="seedance_2.0_mini"),
        app_commands.Choice(name="Seedance 2.5", value="seedance_2.5"),
        app_commands.Choice(name="HappyWan Prime", value="happywan_prime"),
    ],
    mode=[
        app_commands.Choice(name="Text-to-Video — только текст", value="text_to_video"),
        app_commands.Choice(name="Reference — референсы", value="reference"),
        app_commands.Choice(name="Keyframes — ключевые кадры", value="keyframes"),
        app_commands.Choice(name="Edit — редактирование видео", value="edit"),
        app_commands.Choice(name="Extend — продолжение видео", value="extend"),
    ],
    duration=[
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
        app_commands.Choice(name="8 секунд", value=8),
        app_commands.Choice(name="9 секунд", value=9),
        app_commands.Choice(name="10 секунд", value=10),
        app_commands.Choice(name="11 секунд", value=11),
        app_commands.Choice(name="12 секунд", value=12),
        app_commands.Choice(name="13 секунд", value=13),
        app_commands.Choice(name="14 секунд", value=14),
        app_commands.Choice(name="15 секунд", value=15),
        app_commands.Choice(name="16 секунд", value=16),
        app_commands.Choice(name="18 секунд", value=18),
        app_commands.Choice(name="20 секунд", value=20),
        app_commands.Choice(name="25 секунд", value=25),
        app_commands.Choice(name="30 секунд", value=30),
        app_commands.Choice(name="35 секунд", value=35),
        app_commands.Choice(name="40 секунд", value=40),
        app_commands.Choice(name="45 секунд", value=45),
    ],
    resolution=[
        app_commands.Choice(name="480p", value="480p"),
        app_commands.Choice(name="720p", value="720p"),
        app_commands.Choice(name="1080p", value="1080p"),
        app_commands.Choice(name="4K", value="4k"),
    ],
    aspect_ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
        app_commands.Choice(name="4:3", value="4:3"),
        app_commands.Choice(name="3:4", value="3:4"),
        app_commands.Choice(name="21:9", value="21:9"),
        app_commands.Choice(name="Как в исходнике", value="keep"),
    ],
)
@bot.tree.command(
    name="seedance2",
    description="Создать видео через Сервис генерации Seedance 2.0, 2.0 mini или 2.5",
)
@app_commands.describe(
    prompt="Описание видео",
    model="Модель",
    mode="Режим генерации",
    duration="Длительность",
    resolution="Разрешение",
    aspect_ratio="Соотношение сторон",
    generate_audio="Генерировать звук",
    image1="Изображение-референс 1",
    image2="Изображение-референс 2",
    image3="Изображение-референс 3",
    image4="Изображение-референс 4",
    image5="Изображение-референс 5",
    image6="Изображение-референс 6",
    image7="Изображение-референс 7",
    image8="Изображение-референс 8",
    image9="Изображение-референс 9",
    video1="Видео-референс 1",
    video2="Видео-референс 2",
    video3="Видео-референс 3",
    audio1="Аудио-референс 1",
    audio2="Аудио-референс 2",
    audio3="Аудио-референс 3",
)
async def seedance2(
    interaction: discord.Interaction,
    prompt: str,
    model: app_commands.Choice[str],
    mode: app_commands.Choice[str],
    duration: app_commands.Choice[int],
    resolution: app_commands.Choice[str],
    aspect_ratio: app_commands.Choice[str],
    generate_audio: bool = True,
    image1: discord.Attachment = None,
    image2: discord.Attachment = None,
    image3: discord.Attachment = None,
    image4: discord.Attachment = None,
    image5: discord.Attachment = None,
    image6: discord.Attachment = None,
    image7: discord.Attachment = None,
    image8: discord.Attachment = None,
    image9: discord.Attachment = None,
    video1: discord.Attachment = None,
    video2: discord.Attachment = None,
    video3: discord.Attachment = None,
    audio1: discord.Attachment = None,
    audio2: discord.Attachment = None,
    audio3: discord.Attachment = None,
):
    images = [x for x in (
        image1, image2, image3, image4, image5,
        image6, image7, image8, image9
    ) if x is not None]
    videos = [x for x in (video1, video2, video3) if x is not None]
    audios = [x for x in (audio1, audio2, audio3) if x is not None]

    await run_vivago_seedance(
        interaction=interaction,
        prompt=prompt,
        model=model.value,
        mode=mode.value,
        duration=duration.value,
        resolution=resolution.value,
        aspect_ratio=aspect_ratio.value,
        generate_audio=generate_audio,
        images=images,
        videos=videos,
        audios=audios,
    )


# -------------------------
# VIVAGO TASK STATUS
# -------------------------
@bot.tree.command(
    name="media_status",
    description="Проверить статус Сервис генерации и получить полный ответ в TXT",
)
@app_commands.describe(task_id="ID задачи Сервис генерации")
async def media_status(interaction: discord.Interaction, task_id: str):
    await interaction.response.defer(thinking=True)

    record = None
    diagnostic = {
        "task_id": task_id,
        "status_response": None,
        "download_error": None,
    }

    try:
        record = await vivago.get_task_status(task_id)
        diagnostic["status_response"] = record

        status = str(record.get("status", "unknown"))
        sub_assets = record.get("sub_assets") or []
        progress = record.get("progress")

        lines = [
            "**Сервис генерации — статус задачи**",
            f"ID: `{task_id}`",
            f"Статус: **{status}**",
            f"Количество sub_assets: **{len(sub_assets)}**",
        ]

        if isinstance(progress, (int, float)):
            lines.append(f"Прогресс от Сервис генерации: {progress}")

        ready = [
            item for item in sub_assets
            if isinstance(item, dict)
            and item.get("content_id")
            and item.get("status") in (1, "1", "approved", "completed", "success")
        ]
        if not ready and status.lower() in ("completed", "2"):
            ready = [
                item for item in sub_assets
                if isinstance(item, dict) and item.get("content_id")
            ]

        if status.lower() in ("3", "failed", "rejected", "moderated", "error"):
            lines.append(f"Детали ошибки: {vivago._task_error_details(record)}")

        if ready:
            lines.append("Файл найден в sub_assets. Проверяю скачивание…")
            try:
                video_bytes = await vivago.download_completed_video(task_id)
                source_url = vivago._direct_media_url(*ready)
                delivery = await send_video_or_link(
                    interaction, video_bytes, "generated_video.mp4",
                    "**Seedance — готовое видео:**",
                    source_url=source_url,
                )
                lines.append(
                    "Видео получено и отправлено: "
                    + ("Discord" if delivery == "discord" else delivery)
                    + "."
                )
            except Exception as download_exc:
                diagnostic["download_error"] = (
                    f"{type(download_exc).__name__}: {download_exc}"
                )
                lines.append(
                    "Скачивание видео не удалось. Полный ответ Сервис генерации "
                    "и текст ошибки приложены в TXT."
                )
        else:
            lines.append(
                "Подходящий готовый файл пока не определён. "
                "Полный ответ Сервис генерации приложен в TXT."
            )

        diagnostic_text = json.dumps(
            diagnostic,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        diagnostic_file = discord.File(
            io.BytesIO(diagnostic_text.encode("utf-8")),
            filename=f"media_status_{task_id[:40]}.txt",
        )

        await interaction.followup.send(
            content="\n".join(lines),
            file=diagnostic_file,
        )

    except VivagoError as e:
        diagnostic["status_error"] = f"{type(e).__name__}: {e}"
        diagnostic_text = json.dumps(
            diagnostic,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        diagnostic_file = discord.File(
            io.BytesIO(diagnostic_text.encode("utf-8")),
            filename=f"media_status_{task_id[:40]}.txt",
        )
        await interaction.followup.send(
            content=f"Ошибка проверки Сервис генерации: {str(e)[:1200]}\nПолная диагностика приложена файлом.",
            file=diagnostic_file,
        )
    except discord.HTTPException as e:
        await interaction.followup.send(
            f"Discord не смог отправить результат: {str(e)[:1000]}"
        )
    except Exception as e:
        diagnostic["unexpected_error"] = f"{type(e).__name__}: {e}"
        diagnostic_text = json.dumps(
            diagnostic,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        diagnostic_file = discord.File(
            io.BytesIO(diagnostic_text.encode("utf-8")),
            filename=f"media_status_{task_id[:40]}.txt",
        )
        await interaction.followup.send(
            content=f"Неожиданная ошибка: {type(e).__name__}: {str(e)[:900]}\nПолная диагностика приложена файлом.",
            file=diagnostic_file,
        )


# -------------------------
# VIVAGO TEXT-TO-VIDEO (ОТДЕЛЬНАЯ КОМАНДА)
# -------------------------
@app_commands.choices(
    model=[
        app_commands.Choice(name="Seedance 2.0", value="seedance_2.0"),
        app_commands.Choice(name="Seedance 2.0 mini", value="seedance_2.0_mini"),
        app_commands.Choice(name="Seedance 2.5", value="seedance_2.5"),
        app_commands.Choice(name="HappyWan Prime", value="happywan_prime"),
    ],
    duration=[
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
        app_commands.Choice(name="8 секунд", value=8),
        app_commands.Choice(name="9 секунд", value=9),
        app_commands.Choice(name="10 секунд", value=10),
        app_commands.Choice(name="11 секунд", value=11),
        app_commands.Choice(name="12 секунд", value=12),
        app_commands.Choice(name="13 секунд", value=13),
        app_commands.Choice(name="14 секунд", value=14),
        app_commands.Choice(name="15 секунд", value=15),
        app_commands.Choice(name="16 секунд", value=16),
        app_commands.Choice(name="18 секунд", value=18),
        app_commands.Choice(name="20 секунд", value=20),
        app_commands.Choice(name="25 секунд", value=25),
        app_commands.Choice(name="30 секунд", value=30),
        app_commands.Choice(name="35 секунд", value=35),
        app_commands.Choice(name="40 секунд", value=40),
        app_commands.Choice(name="45 секунд", value=45),
    ],
    resolution=[
        app_commands.Choice(name="480p", value="480p"),
        app_commands.Choice(name="720p", value="720p"),
        app_commands.Choice(name="1080p", value="1080p"),
        app_commands.Choice(name="4K", value="4k"),
    ],
    aspect_ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
        app_commands.Choice(name="4:3", value="4:3"),
        app_commands.Choice(name="3:4", value="3:4"),
        app_commands.Choice(name="21:9", value="21:9"),
    ],
)
@bot.tree.command(
    name="seedance2text",
    description="Сервис генерации Seedance: генерация видео только по тексту",
)
async def seedance2text(
    interaction: discord.Interaction,
    prompt: str,
    model: app_commands.Choice[str],
    duration: app_commands.Choice[int],
    resolution: app_commands.Choice[str],
    aspect_ratio: app_commands.Choice[str],
    generate_audio: bool = True,
):
    await run_vivago_seedance(
        interaction=interaction,
        prompt=prompt,
        model=model.value,
        mode="text_to_video",
        duration=duration.value,
        resolution=resolution.value,
        aspect_ratio=aspect_ratio.value,
        generate_audio=generate_audio,
        images=[],
        videos=[],
        audios=[],
    )


# -------------------------
# STOCKIMG STAGING DIAGNOSTIC
# -------------------------
@bot.tree.command(
    name="stockimgcheck",
    description="Проверить Stockimg staging endpoint без запуска генерации"
)
async def stockimgcheck(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)

    api_key = os.getenv("STOCKIMG_API_KEY")
    if not api_key:
        await interaction.followup.send(
            "Не задан STOCKIMG_API_KEY в переменных окружения хостинга.",
            ephemeral=True,
        )
        return

    url = "https://staging.stockimg.ai/v1"
    timeout = httpx.Timeout(15.0, connect=8.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(
                url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                },
            )

        content_type = response.headers.get("content-type", "не указан")
        body = response.text[:1000].strip() or "(пустое тело ответа)"
        message = (
            "**Проверка Stockimg staging /v1**\n"
            f"HTTP: **{response.status_code}**\n"
            f"Content-Type: {content_type}\n"
            f"Финальный URL: {str(response.url)[:250]}\n"
            "Генерация не запускалась, баланс не расходуется.\n\n"
            f"Ответ сервера:\n{body[:900]}"
        )
        await interaction.followup.send(message[:1900], ephemeral=True)
    except httpx.TimeoutException:
        await interaction.followup.send(
            "Stockimg staging /v1: превышено время ожидания. Генерация не запускалась.",
            ephemeral=True,
        )
    except httpx.HTTPError as e:
        await interaction.followup.send(
            f"Ошибка HTTP-подключения к Stockimg: {type(e).__name__}: {str(e)[:500]}",
            ephemeral=True,
        )
    except Exception as e:
        await interaction.followup.send(
            f"Ошибка проверки Stockimg: {type(e).__name__}: {str(e)[:500]}",
            ephemeral=True,
        )

# -------------------------
# BEGIN STUDIO
# -------------------------
@app_commands.choices(
    model=[
        app_commands.Choice(name="Seedance 2.5", value="dreamina-seedance-2-5"),
        app_commands.Choice(name="Seedance 2.0", value="dreamina-seedance-2-0"),
        app_commands.Choice(name="Seedance 2.0 Fast", value="dreamina-seedance-2-0-fast"),
        app_commands.Choice(name="Seedance 2.0 Mini", value="dreamina-seedance-2-0-mini"),
        app_commands.Choice(name="MiniMax H3", value="minimax-h3"),
        app_commands.Choice(name="Seedance 1.5 Pro", value="seedance-1-5-pro"),
        app_commands.Choice(name="HappyWAN", value="happywan"),
        app_commands.Choice(name="OmniHuman 2.0", value="omnihuman-2-0"),
    ],
    duration=[app_commands.Choice(name=f"{n} секунд", value=n) for n in (5,10,15,20,25,30)],
    resolution=[app_commands.Choice(name="720p", value="720p"), app_commands.Choice(name="1080p", value="1080p")],
    aspect_ratio=[app_commands.Choice(name=x, value=x) for x in ("16:9","9:16","1:1","4:3","3:4")],
)
@bot.tree.command(name="newprovik", description="Создать видео")
@app_commands.describe(
    prompt="Описание видео", model="Модель генерации", duration="Длительность видео",
    resolution="Качество видео", aspect_ratio="Соотношение сторон", generate_audio="Генерировать звук",
    photo1="Фото 1", photo2="Фото 2", photo3="Фото 3", photo4="Фото 4", photo5="Фото 5",
    video1="Видео 1", video2="Видео 2", audio1="Аудио 1",
)
async def newprovik_command(
    interaction: discord.Interaction, prompt: str, model: app_commands.Choice[str],
    duration: app_commands.Choice[int], resolution: app_commands.Choice[str],
    aspect_ratio: app_commands.Choice[str], generate_audio: bool = True,
    photo1: discord.Attachment = None, photo2: discord.Attachment = None,
    photo3: discord.Attachment = None, photo4: discord.Attachment = None,
    photo5: discord.Attachment = None, video1: discord.Attachment = None,
    video2: discord.Attachment = None, audio1: discord.Attachment = None,
):
    if not prompt.strip():
        await interaction.response.send_message("Описание видео не может быть пустым.", ephemeral=True)
        return
    photos=[x for x in (photo1,photo2,photo3,photo4,photo5) if x]
    videos=[x for x in (video1,video2) if x]
    audios=[x for x in (audio1,) if x]
    if model.value in ("minimax-h3","seedance-1-5-pro") and (photos or videos or audios):
        await interaction.response.send_message("Эта модель не поддерживает референсы.", ephemeral=True)
        return
    if audios and not photos:
        await interaction.response.send_message("Для аудио-референса добавь хотя бы одно фото.", ephemeral=True)
        return
    attachments=[(x,"reference_image") for x in photos]+[(x,"reference_video") for x in videos]+[(x,"reference_audio") for x in audios]
    await interaction.response.defer(thinking=True)
    progress=await interaction.followup.send("**Подготавливаю генерацию…**",wait=True)
    try:
        provider=BeginStudioProvider()
        reference_assets=[]
        for n,(attachment,purpose) in enumerate(attachments,1):
            await progress.edit(content=f"**Загружаю референсы…** ({n}/{len(attachments)})")
            raw=await attachment.read()
            mime=(attachment.content_type or "application/octet-stream").split(";")[0].lower()
            prefix={"reference_image":"image/","reference_video":"video/","reference_audio":"audio/"}[purpose]
            if not mime.startswith(prefix):
                raise BeginStudioError(f"Неверный тип файла {attachment.filename}: {mime}")
            if len(raw)>25*1024*1024:
                raise BeginStudioError(f"Файл {attachment.filename} больше 25 МБ.")
            reference_assets.append(await asyncio.to_thread(provider.upload_reference_asset,attachment.filename,mime,raw,purpose))
        loop=asyncio.get_running_loop()
        last={"value":None}
        def update_status(status,job):
            status=str(status or "processing").upper()
            if status==last["value"]: return
            last["value"]=status
            labels={"CREATED":"Задача создана","PENDING":"Ожидает запуска","QUEUED":"В очереди","PROCESSING":"Видео генерируется","RUNNING":"Видео генерируется","COMPLETED":"Получаю готовый файл","SUCCEEDED":"Получаю готовый файл","FAILED":"Ошибка"}
            future=asyncio.run_coroutine_threadsafe(progress.edit(content=f"**Генерация видео**\nСтатус: **{labels.get(status,'Обработка')}**"),loop)
            future.add_done_callback(lambda f:f.exception() if not f.cancelled() else None)
        result=await asyncio.to_thread(provider.generate_video,prompt=prompt,model=model.value,duration=duration.value,resolution=resolution.value,aspect_ratio=aspect_ratio.value,fps=24,watermark=False,generate_audio=generate_audio,prompt_enhancement_mode="OFF",reference_assets=reference_assets,on_status=update_status)
        video_url=result.get("video_url")
        if not video_url: raise BeginStudioError("Не удалось получить готовый видеофайл.")
        video_bytes=await download_video_url(video_url)
        await progress.edit(content="**Видео готово! Отправляю файл…**")
        await send_video_or_link(interaction,video_bytes,"generated_video.mp4","**Видео готово!**",hide_service_names=True)
        await send_long_text(interaction,prompt,prefix="**Использованный промпт:**\n")
        await progress.edit(content="**Генерация завершена!**")
    except Exception as exc:
        import traceback
        print(f"[BEGIN_NEWPROVIK_ERROR] {type(exc).__name__}: {str(exc)}\n{traceback.format_exc()}")
        await progress.edit(content="**Ошибка генерации или загрузки референсов. Полная диагностика отправлена в логи сервера.**")


# -------------------------
# UVERA SEEDANCE 2.5 FLASH
# -------------------------
@app_commands.choices(
    duration=[
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
        app_commands.Choice(name="8 секунд", value=8),
        app_commands.Choice(name="9 секунд", value=9),
        app_commands.Choice(name="10 секунд", value=10),
        app_commands.Choice(name="11 секунд", value=11),
        app_commands.Choice(name="12 секунд", value=12),
        app_commands.Choice(name="13 секунд", value=13),
        app_commands.Choice(name="14 секунд", value=14),
        app_commands.Choice(name="15 секунд", value=15),
    ],
    resolution=[
        app_commands.Choice(name="480p", value="480p"),
        app_commands.Choice(name="720p", value="720p"),
    ],
    ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
        app_commands.Choice(name="4:3", value="4:3"),
        app_commands.Choice(name="3:4", value="3:4"),
    ],
)
@bot.tree.command(
    name="uverseedance",
    description="Создать видео через Uvera Seedance 2.5 Flash",
)
async def uverseedance(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Choice[int],
    resolution: app_commands.Choice[str],
    ratio: app_commands.Choice[str],
    generate_audio: bool = True,
):
    await interaction.response.defer(thinking=True)
    progress = await interaction.followup.send(
        "**Uvera Seedance 2.5 Flash**\nЗадача отправляется…",
        wait=True,
    )
    last_status = None

    async def update_status(status):
        nonlocal last_status
        status = str(status or "unknown")
        if status != last_status:
            last_status = status
            labels = {
                "pending": "Ожидает запуска",
                "queued": "В очереди",
                "processing": "Генерация",
                "running": "Генерация",
                "completed": "Готово",
                "failed": "Ошибка",
            }
            await progress.edit(
                content=f"**Uvera Seedance 2.5 Flash**\nСтатус: **{labels.get(status.lower(), status[:80])}**"
            )

    try:
        video_bytes = await uvera.generate_video(
            prompt=prompt,
            duration=duration.value,
            resolution=resolution.value,
            ratio=ratio.value,
            generate_audio=generate_audio,
            on_status=update_status,
        )
        await progress.edit(content="**Uvera Seedance 2.5 Flash — видео готово!**")
        await send_video_or_link(
            interaction,
            video_bytes,
            "uvera_seedance_2_5_flash.mp4",
            "**Uvera Seedance 2.5 Flash — видео готово!**",
        )
        await send_long_text(
            interaction,
            prompt,
            prefix="**Использованный промпт:**\n",
        )
    except UveraError as exc:
        await progress.edit(content=f"**Ошибка Uvera:** {str(exc)[:1600]}")
    except discord.HTTPException as exc:
        await progress.edit(content=f"Discord не смог отправить результат: {str(exc)[:900]}")
    except Exception as exc:
        await progress.edit(
            content=f"Неожиданная ошибка Uvera: {type(exc).__name__}: {str(exc)[:900]}"
        )


# -------------------------
# WAN 2.1 / SEEDANCE 1 COMPATIBILITY TEST COMMANDS
# -------------------------
async def run_wan21_generation(interaction, mode, prompt, duration, ratio, negative_prompt="", seed=-1):
    await interaction.response.defer(thinking=True)
    label = "Wan2.1" if mode == "wan21" else "Seedance-compatible endpoint"
    progress = await interaction.followup.send(
        f"**{label}**\nОтправляю задачу…",
        wait=True,
    )
    last_status = None

    async def update_status(status):
        nonlocal last_status
        status = str(status or "processing").lower()
        if status == last_status:
            return
        last_status = status
        labels = {
            "pending": "Ожидает запуска",
            "queued": "В очереди",
            "processing": "Генерация",
            "running": "Генерация",
            "completed": "Готово",
            "complete": "Готово",
            "success": "Готово",
            "succeeded": "Готово",
            "failed": "Ошибка",
        }
        await progress.edit(
            content=f"**{label}**\nСтатус: **{labels.get(status, status[:80])}**"
        )

    try:
        video_bytes = await wan21_seedance.generate(
            mode=mode,
            prompt=prompt,
            duration=duration,
            ratio=ratio,
            negative_prompt=negative_prompt,
            seed=seed,
            on_status=update_status,
        )
        await progress.edit(content=f"**{label} — видео готово!**")
        filename = "wan21.mp4" if mode == "wan21" else "seedance1_compat.mp4"
        await send_video_or_link(
            interaction,
            video_bytes,
            filename,
            f"**{label} — видео готово!**",
        )
        await send_long_text(
            interaction, prompt, prefix="**Использованный промпт:**\n"
        )
    except Exception as exc:
        await progress.edit(
            content=f"**Ошибка {label}:** {type(exc).__name__}: {str(exc)[:1400]}"
        )


@bot.tree.command(name="wan21", description="Генерация видео Wan2.1")
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    ratio="Соотношение сторон",
    negative_prompt="Что исключить из генерации",
    seed="Seed; -1 означает случайный",
)
@app_commands.choices(
    duration=[
        app_commands.Choice(name="2 секунды", value=2),
        app_commands.Choice(name="3 секунды", value=3),
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
    ],
    ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
    ],
)
async def wan21(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Choice[int],
    ratio: app_commands.Choice[str],
    negative_prompt: str = "",
    seed: int = -1,
):
    await run_wan21_generation(
        interaction, "wan21", prompt, duration.value, ratio.value,
        negative_prompt, seed
    )


@bot.tree.command(name="seedance1", description="Проверка Seedance-совместимого API")
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    ratio="Соотношение сторон",
    negative_prompt="Что исключить из генерации",
)
@app_commands.choices(
    duration=[
        app_commands.Choice(name="2 секунды", value=2),
        app_commands.Choice(name="3 секунды", value=3),
        app_commands.Choice(name="4 секунды", value=4),
        app_commands.Choice(name="5 секунд", value=5),
        app_commands.Choice(name="6 секунд", value=6),
        app_commands.Choice(name="7 секунд", value=7),
    ],
    ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
    ],
)
async def seedance1(
    interaction: discord.Interaction,
    prompt: str,
    duration: app_commands.Choice[int],
    ratio: app_commands.Choice[str],
    negative_prompt: str = "",
):
    await run_wan21_generation(
        interaction, "seedance1", prompt, duration.value, ratio.value,
        negative_prompt, -1
    )




# -------------------------
# VIDEO GENERATION API DIAGNOSTIC
# -------------------------
@bot.tree.command(
    name="videogencheck",
    description="Проверить доступ к рабочему пространству генерации без запуска видео",
)
async def videogencheck_command(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        result = await videogen_provider.check_workspace()
        status = result.get("http_status")
        endpoint = result.get("api_endpoint") or videogen_provider.base_url
        body = str(result.get("response_body") or "(тело ответа отсутствует)")
        body = body.replace(videogen_provider.api_key, "[СКРЫТО]") if videogen_provider.api_key else body
        body = body.replace("`", "'")[:1100]
        content_type = result.get("content_type", "не указан")

        if result.get("ok"):
            workspace = result.get("workspace") or {}
            name = workspace.get("name") or workspace.get("title") or "не указано"
            workspace_id = workspace.get("id") or workspace.get("workspaceId") or "не указан"
            heading = (
                "**Проверка доступа пройдена**\n"
                f"HTTP: **{status}**\n"
                f"Рабочее пространство: **{str(name)[:120]}**\n"
                f"ID: `{str(workspace_id)[:120]}`\n"
            )
        else:
            details = {
                401: "Ключ не принят. Проверь PLAYCUT_API_KEY в переменных окружения.",
                403: "Ключ распознан, но ему запрещён доступ к рабочему пространству или этой операции.",
                404: "Операция не найдена по текущему Endpoint.",
                429: "Сработало ограничение частоты запросов.",
            }
            heading = (
                "**Проверка доступа не пройдена**\n"
                f"HTTP: **{status or 'нет ответа'}**\n"
                f"{details.get(status, 'Сервис вернул ошибку при проверке доступа.')}\n"
            )

        message = (
            heading
            + f"Endpoint: `{endpoint[:250]}`\n"
            + f"Content-Type: `{content_type[:100]}`\n"
            + f"Ответ API:\n```json\n{body}\n```\n"
            + "Генерация не запускалась, кредиты не расходовались."
        )
        await interaction.followup.send(message[:1950], ephemeral=True)
    except VideoGenError as exc:
        await interaction.followup.send(
            f"**Проверка не выполнена:** {str(exc)[:500]}",
            ephemeral=True,
        )
    except Exception as exc:
        print(f"VideoGen workspace diagnostic failed: {type(exc).__name__}: {str(exc)[:500]}")
        await interaction.followup.send(
            "Не удалось выполнить проверку. Подробности доступны в консоли хостинга.",
            ephemeral=True,
        )


# -------------------------
# VIDEO GENERATION
# -------------------------
videogen_provider = VideoGenProvider()


@app_commands.choices(
    model=[
        app_commands.Choice(name="Veo 3.1", value="veo-3.1-generate-preview"),
        app_commands.Choice(name="HappyHorse 1.1", value="happyhorse-1.1"),
        app_commands.Choice(name="Seedance 2.0", value="seedance-2.0"),
        app_commands.Choice(name="Grok Imagine Video", value="grok-imagine-video"),
        app_commands.Choice(name="Wan 2.7", value="wan-2.7"),
    ],
    duration=[
        app_commands.Choice(name=f"{n} сек.", value=n)
        for n in range(1, 16)
    ],
    aspect_ratio=[
        app_commands.Choice(name="16:9", value="16:9"),
        app_commands.Choice(name="9:16", value="9:16"),
        app_commands.Choice(name="1:1", value="1:1"),
        app_commands.Choice(name="4:3", value="4:3"),
        app_commands.Choice(name="3:4", value="3:4"),
        app_commands.Choice(name="21:9", value="21:9"),
    ],
    resolution=[
        app_commands.Choice(name="480p", value="480p"),
        app_commands.Choice(name="720p", value="720p"),
    ],
)
@bot.tree.command(
    name="videogen",
    description="Создать видео по тексту или изображению",
)
@app_commands.describe(
    prompt="Описание видео",
    model="Модель генерации",
    duration="Длительность видео",
    aspect_ratio="Соотношение сторон",
    resolution="Качество видео",
    image_asset_id="ID изображения, заранее добавленного в библиотеку",
    audio_asset_id="Необязательный ID аудиореференса",
    negative_prompt="Что исключить из генерации",
    seed="Число для воспроизводимой генерации; -1 — случайное",
)
async def videogen_command(
    interaction: discord.Interaction,
    prompt: str,
    model: app_commands.Choice[str],
    duration: app_commands.Choice[int],
    aspect_ratio: app_commands.Choice[str],
    resolution: app_commands.Choice[str],
    image_asset_id: str = None,
    audio_asset_id: str = None,
    negative_prompt: str = "",
    seed: int = -1,
):
    if not prompt.strip():
        await interaction.response.send_message(
            "Описание видео не может быть пустым.",
            ephemeral=True,
        )
        return

    if image_asset_id and len(image_asset_id) > 160:
        await interaction.response.send_message(
            "Некорректный ID изображения.",
            ephemeral=True,
        )
        return

    if audio_asset_id and len(audio_asset_id) > 160:
        await interaction.response.send_message(
            "Некорректный ID аудио.",
            ephemeral=True,
        )
        return

    await interaction.response.defer(thinking=True)

    progress = await interaction.followup.send(
        "**Генерация видео**\nПодготавливаем задачу...",
        wait=True,
    )

    async def update_progress(status):
        labels = {
            "PENDING": "Задача создана, ожидаем запуска",
            "QUEUED": "Задача в очереди",
            "PROCESSING": "Видео генерируется",
            "RUNNING": "Видео генерируется",
            "COMPLETED": "Генерация завершена, получаем файл",
        }
        await progress.edit(
            content=f"**Генерация видео**\n{labels.get(status, 'Статус: ' + status[:50])}"
        )

    try:
        video_bytes = await videogen_provider.generate_video(
            prompt=prompt,
            model=model.value,
            duration=duration.value,
            aspect_ratio=aspect_ratio.value,
            resolution=resolution.value,
            image_asset_id=image_asset_id,
            audio_asset_id=audio_asset_id,
            negative_prompt=negative_prompt,
            seed=seed,
            on_status=update_progress,
        )

        await progress.edit(content="**Видео готово! Отправляем файл...**")
        await send_video_or_link(
            interaction,
            video_bytes,
            "generated_video.mp4",
            "Видео готово!",
        )
        await send_long_text(
            interaction,
            prompt,
            prefix="**Использованный промпт:**\n",
        )
        await progress.edit(content="**Генерация завершена!**")

    except VideoGenError as exc:
        await progress.edit(content=f"**Не удалось создать видео:** {str(exc)[:700]}")
    except discord.HTTPException:
        await progress.edit(content="**Не удалось отправить видео в Discord.**")
    except Exception:
        await progress.edit(content="**Произошла непредвиденная ошибка генерации.**")


# -------------------------
# START
# -------------------------
print("Запуск Rudroid...")
bot.run(TOKEN)
