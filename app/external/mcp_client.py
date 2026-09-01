from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from .. import obs


class MCPError(RuntimeError):
    pass


@dataclass(slots=True)
class MCPTool:
    name: str
    description: str
    input_schema: dict[str, Any]


class MCPStdioClient:
    """Small synchronous MCP stdio client for mcp-remote.

    We intentionally keep this dependency-free. mcp-remote owns OAuth and HTTP
    transport; this class only speaks JSON-RPC over its stdin/stdout.
    """

    PROTOCOL_CANDIDATES = (
        "2026-07-28",
        "2025-06-18",
        "2025-03-26",
        "2024-11-05",
    )

    def __init__(
        self,
        remote_url: str,
        *,
        project_root: Path,
        command: list[str] | None = None,
        request_timeout: float = 45.0,
    ) -> None:
        self.remote_url = remote_url
        self.project_root = project_root
        self.command = command or self._default_command(remote_url)
        self.request_timeout = request_timeout
        self.process: subprocess.Popen[str] | None = None
        self._request_id = 0
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._closed = threading.Event()
        self.protocol_version = "2025-06-18"
        self.server_info: dict[str, Any] = {}
        self.stderr_tail: list[str] = []
        self.log_dir = project_root / "data" / "external_debug"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_log = self.log_dir / "mcp_remote.stderr.log"

    @staticmethod
    def _default_command(remote_url: str) -> list[str]:
        if os.name == "nt":
            # cmd.exe is required for npx.cmd resolution on Windows.
            return [
                "cmd.exe",
                "/d",
                "/s",
                "/c",
                f"npx -y mcp-remote@latest {remote_url}",
            ]
        return ["npx", "-y", "mcp-remote@latest", remote_url]

    def __enter__(self) -> "MCPStdioClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.close()

    def connect(self) -> None:
        if self.process is not None:
            return
        self._start_process()
        last_error: Exception | None = None
        for version in self.PROTOCOL_CANDIDATES:
            try:
                self.protocol_version = version
                result = self.request(
                    "initialize",
                    {
                        "protocolVersion": version,
                        "capabilities": {},
                        "clientInfo": {
                            "name": "linkedin-external-shortlist",
                            "version": "3.2.0",
                        },
                    },
                    include_meta=False,
                    timeout=60.0,
                )
                negotiated = str(result.get("protocolVersion") or version)
                self.protocol_version = negotiated
                self.server_info = dict(result.get("serverInfo") or {})
                self.notify("notifications/initialized", {})
                return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                # Most servers keep the connection alive on unsupported version.
                # If the process died, restart before trying the next version.
                if self.process is None or self.process.poll() is not None:
                    self._stop_process()
                    self._start_process()
        self.close()
        detail = f" Son stderr: {' | '.join(self.stderr_tail[-8:])}" if self.stderr_tail else ""
        raise MCPError(f"Shortlist MCP initialize başarısız: {last_error}.{detail}")

    def _start_process(self) -> None:
        creationflags = 0
        if os.name == "nt":
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            self.process = subprocess.Popen(  # noqa: S603
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(self.project_root),
                creationflags=creationflags,
            )
        except FileNotFoundError as exc:
            raise MCPError(
                "Node/npx bulunamadı. External Apply için Node.js gerekli. "
                "Terminalde `node --version` ve `npx --version` çalışmalı."
            ) from exc
        self._closed.clear()
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._stderr_thread = threading.Thread(target=self._stderr_loop, daemon=True)
        self._reader_thread.start()
        self._stderr_thread.start()

    def _stop_process(self) -> None:
        proc = self.process
        self.process = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_stop_process")
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_stop_process")

    def close(self) -> None:
        self._closed.set()
        self._stop_process()
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for q in pending:
            q.put({"jsonrpc": "2.0", "error": {"code": -32000, "message": "MCP connection closed"}})

    def _reader_loop(self) -> None:
        proc = self.process
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in proc.stdout:
                if self._closed.is_set():
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    # stdout must be protocol-only. Keep unexpected lines for diagnostics.
                    self._append_stderr(f"[unexpected stdout] {line}")
                    continue
                self._dispatch_message(message)
        finally:
            if not self._closed.is_set():
                self._closed.set()

    def _stderr_loop(self) -> None:
        proc = self.process
        if proc is None or proc.stderr is None:
            return
        for raw in proc.stderr:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            self._append_stderr(line)
            lowered = line.casefold()
            # Surface only useful auth/status messages, not the entire noisy proxy log.
            if any(token in lowered for token in ("auth", "login", "browser", "oauth", "error", "failed")):
                print(f"[Shortlist MCP] {line}")

    def _append_stderr(self, line: str) -> None:
        self.stderr_tail.append(line)
        if len(self.stderr_tail) > 120:
            del self.stderr_tail[:-120]
        try:
            with self.stderr_log.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as _obs_exc:
            obs.swallowed(_obs_exc, "_append_stderr")

    def _dispatch_message(self, message: dict[str, Any]) -> None:
        if "id" in message and ("result" in message or "error" in message):
            try:
                request_id = int(message["id"])
            except (TypeError, ValueError):
                return
            with self._pending_lock:
                q = self._pending.get(request_id)
            if q is not None:
                q.put(message)
            return

        # Basic server->client requests. Shortlist normally does not need these,
        # but responding makes the client robust to pings/root discovery.
        if "id" in message and "method" in message:
            method = str(message.get("method") or "")
            if method == "ping":
                self._send({"jsonrpc": "2.0", "id": message["id"], "result": {}})
            elif method == "roots/list":
                self._send({"jsonrpc": "2.0", "id": message["id"], "result": {"roots": []}})
            else:
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": f"Client method not supported: {method}"},
                    }
                )

    def _meta(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": self.protocol_version,
            "io.modelcontextprotocol/clientInfo": {
                "name": "linkedin-external-shortlist",
                "version": "3.2.0",
            },
            "io.modelcontextprotocol/clientCapabilities": {},
        }

    def _send(self, message: dict[str, Any]) -> None:
        proc = self.process
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise MCPError("MCP prosesi çalışmıyor")
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload = dict(params or {})
        payload.setdefault("_meta", self._meta())
        self._send({"jsonrpc": "2.0", "method": method, "params": payload})

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        include_meta: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self._request_id += 1
        request_id = self._request_id
        payload = dict(params or {})
        if include_meta:
            payload.setdefault("_meta", self._meta())
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[request_id] = q
        try:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": payload,
                }
            )
            try:
                message = q.get(timeout=timeout or self.request_timeout)
            except queue.Empty as exc:
                detail = " | ".join(self.stderr_tail[-8:])
                raise MCPError(f"MCP timeout: {method}. {detail}") from exc
            if "error" in message:
                error = message.get("error") or {}
                raise MCPError(f"{method}: {error.get('code')} {error.get('message')}")
            result = message.get("result")
            return dict(result) if isinstance(result, dict) else {"value": result}
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def list_tools(self) -> list[MCPTool]:
        tools: list[MCPTool] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            result = self.request("tools/list", params)
            for raw in result.get("tools") or []:
                if not isinstance(raw, dict):
                    continue
                tools.append(
                    MCPTool(
                        name=str(raw.get("name") or ""),
                        description=str(raw.get("description") or ""),
                        input_schema=dict(raw.get("inputSchema") or {"type": "object", "properties": {}}),
                    )
                )
            cursor = str(result.get("nextCursor") or "") or None
            if not cursor:
                break
        dump = [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema}
            for t in tools
        ]
        try:
            (self.log_dir / "shortlist_tools.json").write_text(
                json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as _obs_exc:
            obs.swallowed(_obs_exc, "list_tools")
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float = 90.0) -> dict[str, Any]:
        return self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )


def tool_result_text(result: dict[str, Any]) -> str:
    """Convert an MCP CallToolResult to useful readable text."""
    chunks: list[str] = []
    structured = result.get("structuredContent")
    if structured is not None:
        chunks.append(json.dumps(structured, ensure_ascii=False, indent=2))
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            chunks.append(str(item.get("text") or ""))
        elif item.get("type") == "resource":
            chunks.append(json.dumps(item, ensure_ascii=False))
    if not chunks and result:
        chunks.append(json.dumps(result, ensure_ascii=False, indent=2))
    return "\n".join(x for x in chunks if x).strip()
