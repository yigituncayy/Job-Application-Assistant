"""Isolated blocking HTTP operation. Parent owns its wall-clock lifetime."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path

MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def post_worker(output: str, url: str, headers: dict[str, str], body: bytes,
                timeout: float, disable_proxy: bool) -> None:
    try:
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if disable_proxy else urllib.request.build_opener()
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ValueError("HTTP response exceeds 16 MiB")
            result = {"status": response.code,
                      "headers": {k.lower(): v for k, v in response.headers.items()},
                      "body": base64.b64encode(content).decode("ascii")}
    except (TimeoutError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", exc)
        result = {"error": "timeout" if isinstance(reason, TimeoutError) else "unavailable"}
    except Exception:
        # Do not persist exception strings containing headers or URL tokens.
        result = {"error": "unavailable"}
    Path(output).write_text(json.dumps(result), encoding="utf-8")
