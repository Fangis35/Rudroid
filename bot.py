"""Temporary bootstrap: load last known-good bot.py from git history.
Replace this file by checking out 290f64e:bot.py once the host can push large files.
"""
import pathlib
import urllib.request

_URL = (
    "https://raw.githubusercontent.com/Fangis35/Rudroid/"
    "290f64e6f3789a039370726fc7bc417fa5e18aec/bot.py"
)
_CACHE = pathlib.Path(__file__).with_name("_bot_restored.py")

if not _CACHE.exists() or _CACHE.stat().st_size < 1000:
    print("Restoring bot.py from git history (290f64e)...")
    data = urllib.request.urlopen(_URL, timeout=60).read()
    if b"PLACEHOLDER" in data[:50] or len(data) < 1000:
        raise SystemExit("Restore failed: downloaded file is invalid")
    _CACHE.write_bytes(data)
    print(f"Restored {len(data)} bytes -> {_CACHE.name}")

code = compile(_CACHE.read_text(encoding="utf-8"), str(_CACHE), "exec")
exec(code, {"__name__": "__main__", "__file__": str(_CACHE)})
