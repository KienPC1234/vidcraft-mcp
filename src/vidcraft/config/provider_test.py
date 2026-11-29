"""Provider connectivity checks. Key stays in-process; results carry no secret material."""
from __future__ import annotations

import time
import urllib.request
from typing import Any

_CHECKS = {
    "pexels": ("https://api.pexels.com/v1/search?query=test&per_page=1", "Authorization", "{key}"),
    "pixabay": ("https://pixabay.com/api/?key={key}&q=test&per_page=3", None, ""),
    "openai": ("https://api.openai.com/v1/models", "Authorization", "Bearer {key}"),
    "groq": ("https://api.groq.com/openai/v1/models", "Authorization", "Bearer {key}"),
}


def test_provider(provider: str, key: str, timeout: int = 10) -> dict[str, Any]:
    """GET a cheap endpoint. Returns status only — the key never appears in output."""
    from vidcraft.config.schema import PROVIDER_IDS

    if provider not in PROVIDER_IDS:
        return {"ok": False, "code": "UNKNOWN_PROVIDER", "latency_ms": 0}
    if not (key or "").strip():
        return {"ok": False, "code": "NOT_CONFIGURED", "latency_ms": 0}
    url_tpl, header, value_tpl = _CHECKS[provider]
    url = url_tpl.format(key="")
    # pixabay embeds the key in query; build carefully without ever echoing it
    if provider == "pixabay":
        url = f"https://pixabay.com/api/?key={key.strip()}&q=test&per_page=3"
    req = urllib.request.Request(url, method="GET")
    if header:
        req.add_header(header, value_tpl.format(key=key.strip()))
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = r.status
    except Exception as e:  # noqa: BLE001 — never str(e): messages may echo the pixabay URL (key)
        ms = int((time.monotonic() - t0) * 1000)
        http_code = getattr(e, "code", None)
        if http_code in (401, 403):
            return {"ok": False, "code": "INVALID_KEY", "latency_ms": ms}
        if http_code == 404:
            return {"ok": False, "code": "ENDPOINT_CHANGED", "latency_ms": ms}
        return {"ok": False, "code": "CONNECTION_FAILED", "latency_ms": ms}
    ms = int((time.monotonic() - t0) * 1000)
    if 200 <= code < 300:
        return {"ok": True, "code": "OK", "latency_ms": ms}
    if code in (401, 403):
        return {"ok": False, "code": "INVALID_KEY", "latency_ms": ms}
    return {"ok": False, "code": f"HTTP_{code}", "latency_ms": ms}
