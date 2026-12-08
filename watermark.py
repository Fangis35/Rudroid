import asyncio
import json
import shutil
import tempfile
from pathlib import Path

import discord
from discord import app_commands

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    import static_ffmpeg

    static_ffmpeg.add_paths()  # при первом запуске скачает FFmpeg

ASSETS = Path(__file__).parent / "assets"
OVERLAYS = {
    "square": ASSETS / "watermark_1x1.mp4",
    "4:3": ASSETS / "watermark_4x3.mp4",
}
MAX_INPUT = 25 * 1024 * 1024
MAX_SECONDS = 120
_queue = asyncio.Semaphore(1)


async def _run(*args: str) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 300)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("ffmpeg работал слишком долго")
    if proc.returncode:
        raise RuntimeError(err.decode(errors="ignore")[-700:])
    return out


async def apply_watermark(src: Path, dst: Path) -> None:
    info = json.loads(await _run(
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:stream_side_data=rotation:format=duration",
        "-of", "json", str(src),
    ))
    if not info.get("streams"):
        raise ValueError("В файле нет видео.")

    stream = info["streams"][0]
    w, h = int(stream["width"]), int(stream["height"])
    if any(abs(int(d.get("rotation", 0))) % 180 == 90
           for d in stream.get("side_data_list", [])):
        w, h = h, w

    ratio = w / h
    if abs(ratio - 1.0) <= 0.03:
        overlay_path = OVERLAYS["square"]
        format_name = "квадратного 1:1"
    elif abs(ratio - 4 / 3) <= 0.04:
        overlay_path = OVERLAYS["4:3"]
        format_name = "формата 4:3"
    else:
        raise ValueError(
            "Поддерживаются только квадратные видео 1:1 и видео 4:3."
        )

    if float(info.get("format", {}).get("duration", 0)) > MAX_SECONDS:
        raise ValueError(f"Видео длиннее {MAX_SECONDS} секунд.")

    if not overlay_path.is_file():
        raise RuntimeError(
            f"Не найден файл водяного знака: {overlay_path.relative_to(Path(__file__).parent)}. "
            "Добавь оба MP4-файла в папку assets репозитория."
        )

    out_w = min(w, 720) // 2 * 2
    out_h = round(out_w * h / w / 2) * 2

    # Удаляем ярко-зелёный фон хромакеем, оставляя саму анимацию.
    graph = (
        f"[0:v]scale={out_w}:{out_h},setsar=1[base];"
        f"[1:v]scale={out_w}:{out_h}:flags=lanczos,"
        "chromakey=0x00ff00:0.18:0.08,format=yuva420p[wm];"
        "[base][wm]overlay=0:0:shortest=1,format=yuv420p[v]"
    )

    await _run(
        "ffmpeg", "-y", "-v", "error", "-filter_complex_threads", "1",
        "-threads", "1", "-i", str(src),
        "-stream_loop", "-1", "-threads", "1", "-i", str(overlay_path),
        "-filter_complex", graph,
        "-map", "[v]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
        "-threads", "1", "-c:a", "aac", "-movflags", "+faststart",
        str(dst),
    )


def setup_watermark(tree: app_commands.CommandTree) -> None:
    @tree.command(
        name="watermark",
        description="Наложить анимированную водянку на видео 1:1 или 4:3",
    )
    @app_commands.describe(video="Квадратное видео 1:1 или видео 4:3")
    async def watermark(interaction: discord.Interaction, video: discord.Attachment):
        if not (video.content_type or "").startswith("video/") or video.size > MAX_INPUT:
            await interaction.response.send_message(
                "Нужно видео до 25 МБ.", ephemeral=True
            )
            return

        await interaction.response.defer(thinking=True)
        try:
            async with _queue:
                with tempfile.TemporaryDirectory() as tmp:
                    src = Path(tmp) / "input"
                    dst = Path(tmp) / "larp_ai.mp4"
                    await video.save(src)
                    await apply_watermark(src, dst)

                    limit = (
                        interaction.guild.filesize_limit
                        if interaction.guild
                        else 10 * 1024 * 1024
                    )
                    if dst.stat().st_size > limit:
                        await interaction.followup.send(
                            "Готовое видео слишком большое для этого сервера."
                        )
                        return

                    await interaction.followup.send(
                        file=discord.File(dst, filename="larp_ai.mp4")
                    )
        except ValueError as e:
            await interaction.followup.send(str(e))
        except Exception as e:
            print(f"watermark error: {e}")
            await interaction.followup.send(
                "Не получилось обработать видео. Проверь лог хостинга."
            )
