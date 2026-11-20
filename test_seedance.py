import os
from dotenv import load_dotenv

load_dotenv("/storage/emulated/0/Download/.env")

if os.getenv("FAL_KEY"):
    print("FAL_KEY найден! Всё готово.")
else:
    print("Ошибка: FAL_KEY не найден.")