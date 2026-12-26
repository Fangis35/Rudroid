"""Begin Studio provider loader: fetch last good source and patch Next-Action fallbacks at import time."""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path

_URL = (
    "https://raw.githubusercontent.com/Fangis35/Rudroid/"
    "48485bf2fff00269d8b84c4d1111830fd1bc74e0/providers/beginstudio.py"
)
_CACHE = Path(__file__).with_name("_beginstudio_impl.py")


def _load_source() -> str:
    if _CACHE.exists() and _CACHE.stat().st_size > 1000:
        src = _CACHE.read_text(encoding="utf-8")
        if "PLACEHOLDER" not in src and "class BeginStudioProvider" in src:
            return src
    print("[BEGIN] downloading beginstudio implementation...")
    data = urllib.request.urlopen(_URL, timeout=60).read().decode("utf-8")
    if "class BeginStudioProvider" not in data:
        raise ImportError("Failed to download valid beginstudio.py")
    _CACHE.write_text(data, encoding="utf-8")
    return data


def _patch(src: str) -> str:
    """Inject FALLBACK_NEXT_ACTIONS and multi-action create retry."""
    if "FALLBACK_NEXT_ACTIONS" in src and "BEGIN_CREATE_OK" in src:
        return src

    src = src.replace(
        'DEFAULT_NEXT_ACTION = "4071a764ac541669b47438a30277f4be1d75d6c3e1"',
        'DEFAULT_NEXT_ACTION = "4071a764ac541669b47438a30277f4be1d75d6c3e1"\n'
        "FALLBACK_NEXT_ACTIONS = [\n"
        '    "6096d7e3640f04557df4810547281bb5942241f96c",  # createWorkflowAction\n'
        "]",
        1,
    )

    # Wrap create_video_job body: after building body, try multiple actions/routes
    marker = 'body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))'
    i = src.find(marker)
    if i < 0:
        return src
    j = src.find("        return data\n", i)
    if j < 0:
        return src
    j_end = j + len("        return data\n")

    replacement = '''body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        body_bytes = body.encode("utf-8")

        if self.refresh_token:
            try:
                self.refresh_session()
            except BeginStudioError as exc:
                print(f"[BEGIN_REFRESH_WARN] {exc}")

        action_ids = []
        if self.next_action:
            action_ids.append(self.next_action)
        for hid in FALLBACK_NEXT_ACTIONS:
            if hid not in action_ids:
                action_ids.append(hid)

        routes = ["/app/video/new", "/app/workflows/new"]
        last_r = None
        last_action = self.next_action

        for action in action_ids:
            for route in routes:
                headers = self._headers_action()
                headers["Next-Action"] = action
                headers["Referer"] = f"{self.base_url}{route}"
                with self._client(90) as c:
                    r = c.post(route, headers=headers, content=body_bytes)
                if r.status_code in (401, 403) and self.refresh_token:
                    try:
                        self.refresh_session()
                    except BeginStudioError:
                        pass
                    headers = self._headers_action()
                    headers["Next-Action"] = action
                    headers["Referer"] = f"{self.base_url}{route}"
                    with self._client(90) as c:
                        r = c.post(route, headers=headers, content=body_bytes)
                last_r, last_action = r, action
                if r.status_code in (401, 403):
                    continue
                data = self._extract_job_from_rsc(r.text or "")
                if data and data.get("id"):
                    self.next_action = action
                    print(f"[BEGIN_CREATE_OK] {route} action={action[:12]}… job={data['id']}")
                    return data
                print(
                    f"[BEGIN_CREATE_TRY] {route} action={action[:12]}… "
                    f"HTTP {r.status_code} ct={r.headers.get('content-type', '-')} "
                    f"len={len(r.text or '')}"
                )

        # Discover action ids from page JS (after frontend deploy hash changes)
        try:
            found, seen = [], set()
            hdrs = {
                "Accept": "text/html,application/xhtml+xml",
                "Cookie": self._cookie_header(),
                "User-Agent": self._ua(),
            }
            with self._client(45) as c:
                page = c.get("/app/video/new", headers=hdrs)
                scripts = re.findall(r'src="(/_next/static/[^"]+\.js)"', page.text or "")
                for script_path in scripts:
                    try:
                        js = c.get(script_path, headers={"User-Agent": self._ua()}).text
                    except Exception:
                        continue
                    for m in re.finditer(
                        r'createServerReference\\)?\\("([a-f0-9]{40,64})"', js
                    ):
                        hid = m.group(1)
                        if hid not in seen:
                            seen.add(hid)
                            found.append(hid)
            print(f"[BEGIN_DISCOVER] {found[:8]}")
            for action in found:
                if action in action_ids:
                    continue
                for route in routes:
                    headers = self._headers_action()
                    headers["Next-Action"] = action
                    headers["Referer"] = f"{self.base_url}{route}"
                    with self._client(90) as c:
                        r = c.post(route, headers=headers, content=body_bytes)
                    last_r, last_action = r, action
                    data = self._extract_job_from_rsc(r.text or "")
                    if data and data.get("id"):
                        self.next_action = action
                        print(f"[BEGIN_CREATE_OK] discovered {route} action={action[:12]}…")
                        return data
        except Exception as exc:
            print(f"[BEGIN_DISCOVER_ERR] {exc}")

        text_out = (last_r.text if last_r is not None else "") or ""
        status = last_r.status_code if last_r is not None else "-"
        ctype = last_r.headers.get("content-type", "-") if last_r is not None else "-"
        raise BeginStudioError(
            f"Не удалось извлечь job из ответа create.\\n"
            f"HTTP {status}; Content-Type: {ctype}\\n"
            f"Next-Action: {last_action}; Router-State-Tree: отправлен\\n"
            f"Ответ: {text_out[:800]}"
        )
'''

    # Fix regex escaping for real Python source inside the loader string
    replacement = replacement.replace(
        r"src=\"(/_next/static/[^\"]+\\.js)\"",
        r"src=\"(/_next/static/[^\"]+\\.js)\"",
    )
    return src[:i] + replacement + src[j_end:]


_src = _patch(_load_source())
_code = compile(_src, str(_CACHE), "exec")
_ns: dict = {"__name__": "providers.beginstudio", "__file__": str(_CACHE)}
exec(_code, _ns)
globals().update({k: v for k, v in _ns.items() if not k.startswith("_")})
