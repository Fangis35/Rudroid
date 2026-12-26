"""Begin Studio provider loader with optional asset-upload + multi-action create patches."""
from __future__ import annotations

import base64
import urllib.request
from pathlib import Path

_URL = (
    "https://raw.githubusercontent.com/Fangis35/Rudroid/"
    "48485bf2fff00269d8b84c4d1111830fd1bc74e0/providers/beginstudio.py"
)
_DIR = Path(__file__).resolve().parent
_CACHE = _DIR / "_beginstudio_impl.py"


def _b64_file(name: str) -> str:
    return (_DIR / name).read_text(encoding="utf-8").strip()


def _load_source() -> str:
    if _CACHE.exists() and _CACHE.stat().st_size > 1000:
        src = _CACHE.read_text(encoding="utf-8")
        if "class BeginStudioProvider" in src and "BEGIN_CREATE_OK" in src:
            return src
    print("[BEGIN] downloading base beginstudio + applying patches...")
    data = urllib.request.urlopen(_URL, timeout=60).read().decode("utf-8")
    if "class BeginStudioProvider" not in data:
        raise ImportError("Failed to download valid beginstudio.py")
    patched = _patch(data)
    _CACHE.write_text(patched, encoding="utf-8")
    return patched


def _patch(src: str) -> str:
    # constants (required)
    if (_DIR / "_bs_consts.b64").exists():
        consts = base64.b64decode(_b64_file("_bs_consts.b64")).decode("utf-8")
        needle = 'DEFAULT_NEXT_ACTION = "4071a764ac541669b47438a30277f4be1d75d6c3e1"'
        if "ASSET_NEXT_ACTION" not in src and needle in src:
            src = src.replace(needle, needle + "\n" + consts, 1)

    # create method (required for multi-action)
    create = None
    if (_DIR / "_bs_create.b64").exists():
        create = base64.b64decode(_b64_file("_bs_create.b64")).decode("utf-8")

    # upload method (optional until parts are pushed)
    upload = None
    if (_DIR / "_bs_upload.b64").exists():
        upload = base64.b64decode(_b64_file("_bs_upload.b64")).decode("utf-8")
    elif (_DIR / "_bs_upload_a.b64").exists() and (_DIR / "_bs_upload_b.b64").exists():
        upload = base64.b64decode(
            _b64_file("_bs_upload_a.b64") + _b64_file("_bs_upload_b.b64")
        ).decode("utf-8")

    u = src.find("    def upload_reference_asset")
    c = src.find("    def create_video_job")
    w = src.find("    def wait_for_job")
    if u < 0 or c < 0 or w < 0 or not (u < c < w):
        raise ImportError("method markers not found: u=%s c=%s w=%s" % (u, c, w))

    if upload and create:
        src = src[:u] + upload + create + src[w:]
    elif create:
        src = src[:c] + create + src[w:]
        print("[BEGIN] upload patch missing — refs still use old /api/assets path")
    return src


_src = _load_source()
_code = compile(_src, str(_CACHE), "exec")
_ns: dict = {"__name__": "providers.beginstudio", "__file__": str(_CACHE)}
exec(_code, _ns)
globals().update({k: v for k, v in _ns.items() if not k.startswith("_")})
