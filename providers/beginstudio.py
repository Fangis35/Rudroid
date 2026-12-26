"""Begin Studio provider — decode implementation from split base64 parts."""
from __future__ import annotations
import base64
from pathlib import Path

_dir = Path(__file__).resolve().parent
_parts = sorted(_dir.glob("_beginstudio_b64_*.txt"))
if not _parts:
    raise ImportError("Missing _beginstudio_b64_*.txt next to beginstudio.py")
_src = base64.b64decode("".join(p.read_text() for p in _parts))
# write cache for inspect/debug
(_dir / "_beginstudio_impl.py").write_bytes(_src)
_code = compile(_src, str(_dir / "_beginstudio_impl.py"), "exec")
_ns: dict = {"__name__": "providers.beginstudio", "__file__": str(_dir / "_beginstudio_impl.py")}
exec(_code, _ns)
globals().update({k: v for k, v in _ns.items() if not k.startswith("_")})
