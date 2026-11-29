import os
import io
import json
import asyncio
import discord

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
from providers.inferhold import InferholdProvider, InferholdError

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
            json.dump(sorted(allowed_servers), f, ensure_ascii=False, indent=4)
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
inferhold = InferholdProvider()

# -------------------------
# DISCORD BOT / WHITELIST
# -------------------------
intents = discord.Intents.default()


class WhitelistTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        command = interaction.command
        command_name = command.name if command else ""
        admin_commands = {"allowserver", "denyserver", "serverlist"}

        if command_name in admin_commands:
            if interaction.user.id != OWNER_ID:
                await interaction.response.send_message(
                    "У тебя нет доступа к этой команде.", ephemeral=True
                )
                return False
            return True

        if interaction.guild is None:
            await interaction.response.send_message(
                "Бот работает только на разрешённых серверах.", ephemeral=True
            )
            return False

        if str(interaction.guild.id) not in allowed_servers:
            await interaction.response.send_message(
                "Этот сервер не имеет доступа к Rudroid.", ephemeral=True
            )
            return False

        return True


class MyBot(commands.Bot):
    async def setup_hook(self):
        await self.tree.sync()
        print("Slash-команды синхронизированы!")


bot = MyBot(
    command_prefix="!",
    intents=intents,
    tree_cls=WhitelistTree,
)


@bot.event
async def on_ready():
    print(f"Rudroid запущен: {bot.user}")
    print(f"Разрешённых серверов: {len(allowed_servers)}")


# -------------------------
# HELPERS
# -------------------------
async def send_long_text(interaction: discord.Interaction, text: str, prefix: str = ""):
    text = str(text or "").strip()
    if not text:
        await interaction.followup.send("Модель вернула пустой ответ.")
        return

    first = True
    for start in range(0, len(text), 1900):
        part = text[start:start + 1900]
        if first and prefix:
            part = prefix + part
        await interaction.followup.send(part)
        first = False


def attachment_is_image(attachment: discord.Attachment, allowed=None) -> bool:
    content_type = attachment.content_type or ""
    if allowed is not None:
        return content_type in allowed
    return content_type.startswith("image/")


# -------------------------
# SERVER WHITELIST COMMANDS
# -------------------------
@bot.tree.command(name="allowserver", description="Разрешить серверу пользоваться Rudroid")
@app_commands.describe(server_id="ID Discord-сервера")
async def allowserver(interaction: discord.Interaction, server_id: str):
    server_id = server_id.strip()
    if not server_id.isdigit():
        await interaction.response.send_message(
            "ID сервера должен состоять только из цифр.", ephemeral=True
        )
        return

    if server_id in allowed_servers:
        await interaction.response.send_message(
            "Этот сервер уже имеет доступ.", ephemeral=True
        )
        return

    allowed_servers.add(server_id)
    try:
        save_allowed_servers()
    except Exception:
        allowed_servers.discard(server_id)
        await interaction.response.send_message(
            "Не удалось сохранить список серверов.", ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"Доступ разрешён для сервера `{server_id}`."
    )


@bot.tree.command(name="denyserver", description="Запретить серверу пользоваться Rudroid")
@app_commands.describe(server_id="ID Discord-сервера")
async def denyserver(interaction: discord.Interaction, server_id: str):
    server_id = server_id.strip()
    if not server_id.isdigit():
        await interaction.response.send_message(
            "ID сервера должен состоять только из цифр.", ephemeral=True
        )
        return

    if server_id not in allowed_servers:
        await interaction.response.send_message(
            "Этого сервера нет в списке разрешённых.", ephemeral=True
        )
        return

    allowed_servers.remove(server_id)
    try:
        save_allowed_servers()
    except Exception:
        allowed_servers.add(server_id)
        await interaction.response.send_message(
            "Не удалось сохранить список серверов.", ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"Доступ заблокирован для сервера `{server_id}`."
    )


@bot.tree.command(name="serverlist", description="Показать разрешённые серверы")
async def serverlist(interaction: discord.Interaction):
    if not allowed_servers:
        await interaction.response.send_message(
            "Пока нет разрешённых серверов.", ephemeral=True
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
    await interaction.response.send_message(result[:1900], ephemeral=True)


# -------------------------
# BASIC COMMANDS
# -------------------------
@bot.tree.command(name="ping", description="Проверить бота")
async def ping(interaction: discord.Interaction):
    ms = round(bot.latency * 1000)
    await interaction.response.send_message(f"Pong! Задержка: {ms}ms")


@bot.tree.command(name="hello", description="Приветствие")
async def hello(interaction: discord.Interaction):
    await interaction.response.send_message(f"Привет, {interaction.user.mention}!")


@bot.tree.command(name="info", description="Информация о сервере")
async def info(interaction: discord.Interaction):
    if interaction.guild is None:
        await interaction.response.send_message("Команда доступна только на сервере.")
        return

    embed = discord.Embed(
        title="Информация о сервере",
        description=interaction.guild.name,
        color=discord.Color.blue(),
    )
    embed.add_field(name="Участников", value=interaction.guild.member_count or "Неизвестно")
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
@bot.tree.command(name="ask", description="Вопрос DeepSeek, фото или текстовый файл")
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
    await interaction.response.defer(thinking=True)
    try:
        if photo and file:
            await interaction.followup.send("Отправляй либо фото, либо файл.", ephemeral=True)
            return

        if photo:
            if photo.size > 8 * 1024 * 1024:
                await interaction.followup.send("Фото слишком большое. Максимум 8 МБ.")
                return
            allowed = ("image/jpeg", "image/png", "image/webp", "image/gif")
            if not attachment_is_image(photo, allowed):
                await interaction.followup.send("Неподдерживаемый формат изображения.")
                return
            image_bytes = await photo.read()
            answer = await asyncio.to_thread(
                deepseek.ask_image, prompt, image_bytes, photo.content_type
            )

        elif file:
            if file.size > 1024 * 1024:
                await interaction.followup.send("Файл слишком большой. Максимум 1 МБ.")
                return
            allowed_extensions = (".txt", ".md", ".py", ".json", ".csv")
            extension = Path(file.filename).suffix.lower()
            if extension not in allowed_extensions:
                await interaction.followup.send(
                    "Поддерживаются TXT, MD, PY, JSON и CSV."
                )
                return
            file_bytes = await file.read()
            answer = await asyncio.to_thread(
                deepseek.ask_file, prompt, file.filename, file_bytes
            )
        else:
            answer = await asyncio.to_thread(deepseek.ask, prompt)

        await send_long_text(interaction, answer)

    except DeepSeekError as e:
        await interaction.followup.send(f"Ошибка DeepSeek: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1500]}")


# -------------------------
# QWEN IMAGE 3 - SMERTAPI
# -------------------------
@bot.tree.command(name="qwenimage", description="Создать изображение через Qwen Image 3")
@app_commands.describe(prompt="Описание изображения")
async def qwenimage_command(interaction: discord.Interaction, prompt: str):
    if not prompt.strip():
        await interaction.response.send_message(
            "Промпт не должен быть пустым.", ephemeral=True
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
        )# -------------------------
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
        await interaction.followup.send(f"Видео готово!\n{video_url}")
    except SeedanceError as e:
        await interaction.followup.send(f"Ошибка Seedance: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1500]}")


# -------------------------
# VIDEOMINI - DDD AI
# -------------------------
@bot.tree.command(name="videomini", description="Создать видео через Seedance 2.0 Mini")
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
        await interaction.followup.send(f"Seedance 2.0 Mini готов!\n{video_url}")
    except DDDAIError as e:
        await interaction.followup.send(f"Ошибка DDD AI: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1500]}")


# -------------------------
# GROK IMAGINE VIDEO
# -------------------------
@bot.tree.command(name="grokvideo", description="Создать видео через Grok Imagine")
@app_commands.describe(
    prompt="Описание видео",
    duration="Длительность видео",
    aspect_ratio="Формат видео",
    photo1="Первая фотография",
    photo2="Вторая фотография",
    photo3="Третья фотография",
)
@app_commands.choices(
    duration=[app_commands.Choice(name=f"{i} секунд", value=i) for i in range(1, 11)],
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
                "Поддерживаются JPG, PNG и WEBP.", ephemeral=True
            )
            return
        if photo_item.size > 8 * 1024 * 1024:
            await interaction.response.send_message(
                "Максимальный размер фотографии — 8 МБ.", ephemeral=True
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
        video_file = discord.File(io.BytesIO(video_bytes), filename="grok_imagine.mp4")
        await interaction.followup.send(
            content="Grok Imagine — видео готово!", file=video_file
        )
    except GrokError as e:
        await interaction.followup.send(f"Ошибка Grok: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1500]}")


# -------------------------
# SD25 - DEAPI SEEDANCE 2.5
# -------------------------
@bot.tree.command(name="sd25", description="Создать видео через Seedance 2.5")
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
                await interaction.followup.send("Поддерживаются JPG, PNG и WEBP.")
                return
            if photo.size > 10 * 1024 * 1024:
                await interaction.followup.send("Фотография слишком большая. Максимум 10 МБ.")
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
        video_file = discord.File(io.BytesIO(video_bytes), filename="seedance25.mp4")
        await interaction.followup.send(
            content="Seedance 2.5 — видео готово!", file=video_file
        )
    except Seedance25Error as e:
        await interaction.followup.send(f"Ошибка Seedance 2.5: {str(e)[:1800]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1800]}")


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
                await interaction.followup.send("Фото слишком большое. Максимум 8 МБ.")
                return
            allowed = ("image/jpeg", "image/png", "image/webp")
            if not attachment_is_image(photo, allowed):
                await interaction.followup.send("Поддерживаются JPG, PNG и WEBP.")
                return
            image_bytes = await photo.read()
            answer = await asyncio.to_thread(
                mimo.ask_image, prompt, image_bytes, photo.content_type
            )
        else:
            answer = await asyncio.to_thread(mimo.ask, prompt)

        await send_long_text(interaction, answer, prefix="Luffy Bot:\n")
    except MiMoError as e:
        await interaction.followup.send(f"Ошибка Luffy Bot: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка: {str(e)[:1500]}")
        # -------------------------
# LTX VIDEO - 2.3 / 2.5
# -------------------------
@bot.tree.command(name="ltxvid", description="Создать видео через LTX 2.3 или LTX 2.5")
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
                await interaction.followup.send("Изображение больше 10 МБ.")
                return
            allowed = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"}
            if not attachment_is_image(photo, allowed):
                await interaction.followup.send("Поддерживаются JPG, PNG, WEBP, GIF и BMP.")
                return
            image_bytes = await photo.read()
            filename = photo.filename
            content_type = photo.content_type

        progress_message = await interaction.followup.send(
            embed=discord.Embed(
                title=error_name,
                description="Отправляем запрос на генерацию...\n\n⬜⬜⬜⬜⬜⬜⬜⬜",
                color=discord.Color.blurple(),
            ),
            wait=True,
        )

        request_id = await asyncio.to_thread(
            provider.submit, prompt, frames.value, image_bytes, filename, content_type
        )
        mode = "Изображение -> Видео" if photo else "Текст -> Видео"
        started = asyncio.get_running_loop().time()
        video_url = None

        while asyncio.get_running_loop().time() - started < 900:
            await asyncio.sleep(3)
            status_data = await asyncio.to_thread(provider.get_status, request_id)
            if not isinstance(status_data, dict):
                raise RuntimeError(f"Неожиданный ответ статуса: {status_data}")

            status = str(status_data.get("status", "processing")).lower()
            progress = status_data.get("progress")

            if status in ("error", "failed"):
                raise RuntimeError(str(status_data.get("error", status_data))[:1200])

            if status in ("done", "completed", "success", "succeeded"):
                video_url = status_data.get("result_url") or status_data.get("video_url")
                if not video_url:
                    result = status_data.get("result", {})
                    if isinstance(result, dict):
                        video_url = result.get("result_url") or result.get("video_url")
                if not video_url:
                    raise RuntimeError(f"Ссылка на видео не найдена: {status_data}")
                break

            if status in ("pending", "queued"):
                description = (
                    "Ожидаем начала генерации...\n\n⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Модель: {error_name}\nРежим: {mode}\nСтатус: `{status}`"
                )
            elif isinstance(progress, (int, float)):
                percent = max(0, min(100, int(progress)))
                filled = min(8, percent // 13)
                bar = "■" * filled + "⬜" * (8 - filled)
                description = (
                    f"Видео готово на {percent}%\n\n{bar}\n\n"
                    f"Модель: {error_name}\nРежим: {mode}\nСтатус: `{status}`"
                )
            else:
                description = (
                    "Видео генерируется...\n\n⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Модель: {error_name}\nРежим: {mode}\nСтатус: `{status}`"
                )

            await progress_message.edit(
                embed=discord.Embed(
                    title=error_name,
                    description=description,
                    color=discord.Color.blurple(),
                )
            )

        if not video_url:
            raise RuntimeError("Время ожидания истекло. Проверь задачу в DeAPI.")

        await progress_message.edit(
            embed=discord.Embed(
                title=error_name,
                description="Скачиваем готовое видео...",
                color=discord.Color.green(),
            )
        )
        video_bytes = await asyncio.to_thread(provider.download, video_url)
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
            video_file = discord.File(io.BytesIO(video_bytes), filename=f"{model.value}.mp4")
            await interaction.followup.send(content=f"{error_name}: видео готово!", file=video_file)
        except discord.HTTPException as e:
            await interaction.followup.send(
                f"Не удалось отправить видео в Discord. "
                f"Размер файла: {len(video_bytes) / (1024 * 1024):.2f} МБ. "
                f"Ошибка: {str(e)[:1000]}\n\nСсылка на видео: {video_url}"
            )

    except error_class as e:
        await interaction.followup.send(f"Ошибка {error_name}: {str(e)[:1500]}")
    except Exception as e:
        await interaction.followup.send(f"Ошибка {error_name}: {str(e)[:1500]}")


# -------------------------
# MINIMAX H3
# -------------------------
@bot.tree.command(name="minimax", description="Создать видео через MiniMax H3")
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
            "Описание видео не может быть пустым.", ephemeral=True
        )
        return

    photos = [item for item in (photo1, photo2, photo3) if item is not None]
    audios = [item for item in (audio1, audio2, audio3) if item is not None]
    total_refs = len(photos) + (1 if video else 0) + len(audios)

    if total_refs > 3:
        await interaction.response.send_message(
            "Максимум 3 референсных файла суммарно.", ephemeral=True
        )
        return
    if photo and total_refs:
        await interaction.response.send_message(
            "Первый кадр photo нельзя совмещать с референсами. Используй photo1-photo3 вместо photo.",
            ephemeral=True,
        )
        return
    if audios and not (photos or video):
        await interaction.response.send_message(
            "Для аудиореференсов нужно добавить хотя бы одно фото или видео.",
            ephemeral=True,
        )
        return
    if photo and not attachment_is_image(photo, ("image/jpeg", "image/png", "image/webp")):
        await interaction.response.send_message(
            "Первый кадр должен быть JPG, PNG или WEBP.", ephemeral=True
        )
        return
    for item in photos:
        if not (item.content_type or "").startswith("image/"):
            await interaction.response.send_message(
                "В поля photo1-photo3 можно добавлять только изображения.", ephemeral=True
            )
            return
    if video and not (video.content_type or "").startswith("video/"):
        await interaction.response.send_message(
            "В поле video нужно добавить видеофайл.", ephemeral=True
        )
        return
    for item in audios:
        if not (item.content_type or "").startswith("audio/"):
            await interaction.response.send_message(
                "В поля audio1-audio3 можно добавлять только аудиофайлы.", ephemeral=True
            )
            return

    attachments = ([photo] if photo else []) + photos + ([video] if video else []) + audios
    if any(item.size > 20 * 1024 * 1024 for item in attachments):
        await interaction.response.send_message(
            "Размер каждого вложения не должен превышать 20 МБ.", ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)
    video_bytes = None
    try:
        async def read_attachment(item):
            return {
                "data": await item.read(),
                "filename": item.filename,
                "content_type": item.content_type or "application/octet-stream",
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
                description="Отправляем запрос на генерацию...\n\n⬜⬜⬜⬜⬜⬜⬜⬜",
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
            status_data = await asyncio.to_thread(minimax.get_status, request_id)
            if not isinstance(status_data, dict):
                raise MiniMaxError(f"Неожиданный ответ статуса: {status_data}")
            status = str(status_data.get("status", "processing")).lower()

            if status in ("error", "failed"):
                raise MiniMaxError(str(status_data.get("error", status_data))[:1200])

            if status in ("done", "completed", "success", "succeeded"):
                video_url = status_data.get("result_url") or status_data.get("video_url")
                if not video_url:
                    result = status_data.get("result", {})
                    if isinstance(result, dict):
                        video_url = result.get("result_url") or result.get("video_url")
                if not video_url:
                    raise MiniMaxError(f"Ссылка на видео не найдена: {status_data}")
                break

            progress = status_data.get("progress")
            if status in ("pending", "queued"):
                description = (
                    "Ожидаем начала генерации...\n\n⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Режим: {mode}\nСтатус: `{status}`"
                )
            elif isinstance(progress, (int, float)):
                percent = max(0, min(100, int(progress)))
                filled = percent * 8 // 100
                bar = "■" * filled + "⬜" * (8 - filled)
                description = (
                    f"Видео готово на {percent}%\n\n{bar}\n\n"
                    f"Режим: {mode}\nСтатус: `{status}`"
                )
            else:
                description = (
                    "Видео генерируется...\n\n⬜⬜⬜⬜⬜⬜⬜⬜\n\n"
                    f"Режим: {mode}\nСтатус: `{status}`"
                )

            await progress_message.edit(
                embed=discord.Embed(
                    title="MiniMax H3",
                    description=description,
                    color=discord.Color.blurple(),
                )
            )

        if not video_url:
            raise MiniMaxError("Время ожидания истекло. Проверь задачу в DeAPI.")

        await progress_message.edit(
            embed=discord.Embed(
                title="MiniMax H3",
                description="Скачиваем готовое видео...",
                color=discord.Color.green(),
            )
        )
        video_bytes = await asyncio.to_thread(minimax.download, video_url)
        if not video_bytes:
            raise MiniMaxError("Скачанное видео пустое.")

        video_file = discord.File(io.BytesIO(video_bytes), filename="minimax_h3.mp4")
        await interaction.followup.send(content="MiniMax H3 — видео готово!", file=video_file)

    except MiniMaxError as e:
        await interaction.followup.send(f"Ошибка MiniMax: {str(e)[:1500]}")
    except discord.HTTPException as e:
        size_text = ""
        if video_bytes:
            size_text = f"\nРазмер файла: {len(video_bytes) / (1024 * 1024):.2f} МБ"
        await interaction.followup.send(
            f"Ошибка отправки видео в Discord: {str(e)[:1000]}{size_text}"
        )
    except Exception as e:
        await interaction.followup.send(f"Ошибка MiniMax: {str(e)[:1500]}")

@bot.tree.command(name="gptimage", description="Генерация изображений через GPT Image 2.6 Flare")
@app_commands.describe(prompt="Опиши изображение, которое нужно создать")
async def gptimage(interaction: discord.Interaction, prompt: str):
    await interaction.response.defer(thinking=True)

    try:
        image_bytes = await asyncio.to_thread(
            inferhold.generate_image,
            prompt
        )

        image_file = discord.File(
            io.BytesIO(image_bytes),
            filename="gpt_image_2_6_flare.png"
        )

        await interaction.followup.send(
            content="Готово! GPT Image 2.6 Flare создал изображение.",
            file=image_file
        )

    except InferholdError as e:
        await interaction.followup.send(
            f"Ошибка Inferhold: {e}"
        )

    except Exception as e:
        await interaction.followup.send(
            f"Неожиданная ошибка: {e}"
        )


# -------------------------
# START
# -------------------------
print("Запуск Rudroid...")
bot.run(TOKEN)
