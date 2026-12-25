from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import string
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").casefold()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data)
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte))), buf


def _dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        # Only used by unit tests/non-Windows development. Production target is
        # Windows and uses DPAPI below.
        return b"TEST:" + base64.b64encode(data)
    in_blob, keep = _blob(data)
    out_blob = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        if data.startswith(b"TEST:"):
            return base64.b64decode(data[5:])
        raise RuntimeError("Credential vault test payload is invalid")
    in_blob, keep = _blob(data)
    out_blob = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def generate_password(length: int = 20) -> str:
    length = max(16, int(length))
    alphabet = string.ascii_letters + string.digits + "!@#$%*-_"
    # Ensure common password-policy classes exist.
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%*-_"),
    ]
    chars.extend(secrets.choice(alphabet) for _ in range(length - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


class CredentialVault:
    """Per-site credential storage encrypted with Windows DPAPI.

    Passwords are never printed to stdout or written in plaintext JSON.
    DPAPI binds decryption to the current Windows user profile.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, url: str) -> dict[str, str]:
        host = _host(url)
        if not host:
            return {}
        record = self._load().get(host)
        if not isinstance(record, dict):
            return {}
        token = str(record.get("secret") or "")
        email = str(record.get("email") or "").strip()
        if not token or not email:
            return {}
        try:
            raw = base64.b64decode(token)
            password = _dpapi_unprotect(raw).decode("utf-8")
        except Exception:
            return {}
        return {
            "email": email,
            "password": password,
            "status": str(record.get("status") or "stored"),
        }

    def set_default_password(self, password: str) -> None:
        value = str(password or "")
        if len(value) < 8:
            raise ValueError("Default External ATS password en az 8 karakter olmalı")
        data = self._load()
        now = _utc_now()
        data["__default_password__"] = {
            "secret": base64.b64encode(_dpapi_protect(value.encode("utf-8"))).decode("ascii"),
            "status": "configured",
            "created_at": str(data.get("__default_password__", {}).get("created_at") or now)
                if isinstance(data.get("__default_password__"), dict) else now,
            "updated_at": now,
        }
        self._save(data)

    def set(self, url: str, email: str, password: str, *, status: str = "stored") -> None:
        """Store this host's own password (e.g. lengthened to the portal's rule)."""
        host = _host(url)
        if not host or not password:
            return
        data = self._load()
        previous = data.get(host) if isinstance(data.get(host), dict) else {}
        data[host] = {
            "email": str(email or "").strip(),
            "secret": base64.b64encode(_dpapi_protect(str(password).encode("utf-8"))).decode("ascii"),
            "status": status,
            "created_at": str(previous.get("created_at") or _utc_now()),
            "updated_at": _utc_now(),
        }
        self._save(data)

    def security_answer(self, url: str, question: str) -> str:
        """This host's answer to a recovery question: random, made once, kept here.

        A portal that insists on "What was your first pet?" (Dayforce sign-up)
        gets a word nobody can guess instead of an invented fact.
        """
        host = _host(url)
        name = " ".join(str(question or "").split()).casefold()
        if not host or not name:
            return ""
        data = self._load()
        shelf = data.get("__security_answers__")
        shelf = shelf if isinstance(shelf, dict) else {}
        own = shelf.setdefault(host, {})
        try:
            return _dpapi_unprotect(base64.b64decode(str(own[name]))).decode("utf-8")
        except Exception:  # noqa: BLE001 - none yet, or another Windows user's
            answer = "".join(secrets.choice(string.ascii_lowercase) for _ in range(12))
        own[name] = base64.b64encode(_dpapi_protect(answer.encode("utf-8"))).decode("ascii")
        data["__security_answers__"] = shelf
        self._save(data)
        return answer

    def get_default_password(self) -> str:
        record = self._load().get("__default_password__")
        if not isinstance(record, dict):
            return ""
        token = str(record.get("secret") or "")
        if not token:
            return ""
        try:
            return _dpapi_unprotect(base64.b64decode(token)).decode("utf-8")
        except Exception:
            return ""

    def get_or_create(
        self,
        url: str,
        email: str,
        *,
        require_default_password: bool = False,
    ) -> dict[str, str]:
        existing = self.get(url)
        if existing:
            return existing
        host = _host(url)
        if not host:
            return {}
        password = self.get_default_password()
        if not password:
            if require_default_password:
                return {}
            password = generate_password()
        data = self._load()
        data[host] = {
            "email": str(email or "").strip(),
            "secret": base64.b64encode(_dpapi_protect(password.encode("utf-8"))).decode("ascii"),
            "status": "generated",
            "created_at": _utc_now(),
            "updated_at": _utc_now(),
        }
        self._save(data)
        return {"email": str(email or "").strip(), "password": password, "status": "generated"}

    def list_safe(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for host, record in sorted(self._load().items()):
            if host.startswith("__") or not isinstance(record, dict):
                continue
            rows.append({
                "host": str(host),
                "email": str(record.get("email") or ""),
                "status": str(record.get("status") or "stored"),
                "created_at": str(record.get("created_at") or ""),
                "updated_at": str(record.get("updated_at") or ""),
            })
        return rows

    def mark_status(self, url: str, status: str) -> None:
        host = _host(url)
        if not host:
            return
        data = self._load()
        record = data.get(host)
        if not isinstance(record, dict):
            return
        record["status"] = str(status)
        record["updated_at"] = _utc_now()
        data[host] = record
        self._save(data)
