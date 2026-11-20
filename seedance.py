
import os
from pathlib import Path

import fal_client
from dotenv import load_dotenv

# Загружаем .env из главной папки Rudroid
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(ENV_PATH)

MODEL = "bytedance/seedance-2.0/fast/text-to-video"


class SeedanceError(Exception):
    pass


class SeedanceProvider:

    def __init__(self):
        if not os.getenv("FAL_KEY"):
            raise SeedanceError("FAL_KEY не найден в .env")

    def generate_video(
        self,
        prompt: str,
        duration: str = "5",
        resolution: str = "720p",
        aspect_ratio: str = "16:9"
    ):
        try:
            result = fal_client.subscribe(
                MODEL,
                arguments={
                    "prompt": prompt,
                    "duration": duration,
                    "resolution": resolution,
                    "aspect_ratio": aspect_ratio,
                    "generate_audio": True
                }
            )

            return result["video"]["url"]

        except Exception as e:
            raise SeedanceError(str(e)) from e
