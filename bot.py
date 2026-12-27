"""Rudroid launcher: execute the versioned bot implementation from the repository."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SOURCE = BASE_DIR / "_bot_restored.py"

if not SOURCE.is_file() or SOURCE.stat().st_size < 1000:
    raise SystemExit("Не найден актуальный файл _bot_restored.py")

source_text = SOURCE.read_text(encoding="utf-8")
code = compile(source_text, str(SOURCE), "exec")
exec(code, {"__name__": "__main__", "__file__": str(SOURCE)})
