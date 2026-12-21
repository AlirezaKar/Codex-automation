from __future__ import annotations
import asyncio
import itertools
import json
import logging
from typing import Any
from core.exceptions import AppServerError
from core.security import redact_secrets

log = logging.getLogger(__name__)

class CodexAppServer:
    """Small JSON-RPC client for Codex App Server's newline-delimited stdio protocol."""
    def __init__(self, executable="codex", timeout=30):
        self.executable = executable
        self.timeout = timeout
        self.process: asyncio.subprocess.Process | None = None
        self._reader_task = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._write_lock = asyncio.Lock()
        self.account: dict | None = None
        self.last_error: str | None = None

    async def start(self):
        if self.process and self.process.returncode is None:
            return
        try:
            self.process = await asyncio.create_subprocess_exec(
                self.executable, "app-server", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self._reader_task = asyncio.create_task(self._read_loop())
            # Drain stderr separately to avoid blocking the subprocess pipe.
            asyncio.create_task(self._drain_stderr())
            await self.request("initialize", {"clientInfo": {"name": "codex-workflow-manager", "version": "0.1.0"}, "capabilities": {"experimentalApi": True}})
            await self._notify("initialized")
        except Exception as exc:
            await self.stop()
            raise AppServerError(f"Could not initialize Codex App Server: {exc}") from exc

    async def _drain_stderr(self):
        proc = self.process
        if not proc or not proc.stderr:
            return
        while line := await proc.stderr.readline():
            log.debug("Codex App Server: %s", redact_secrets(line.decode(errors="replace").rstrip()))

    async def _read_loop(self):
        proc = self.process
        if not proc or not proc.stdout:
            return
        try:
            while line := await proc.stdout.readline():
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    log.warning("Ignoring malformed App Server response")
                    continue
                if "id" in message and isinstance(message["id"], int):
                    future = self._pending.pop(message["id"], None)
                    if future and not future.done():
                        if "error" in message:
                            future.set_exception(AppServerError(str(message["error"].get("message", message["error"]))))
                        else:
                            future.set_result(message.get("result", {}))
                else:
                    await self._on_notification(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
        finally:
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(AppServerError("App Server connection closed"))
            self._pending.clear()

    async def _on_notification(self, message: dict):
        # Notifications are intentionally not interpreted as usage; only explicit reads are trusted.
        log.debug("App Server notification: %s", message.get("method", "unknown"))

    async def _notify(self, method: str, params: dict | None = None):
        if not self.process or not self.process.stdin:
            raise AppServerError("App Server is not running")
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        async with self._write_lock:
            self.process.stdin.write((json.dumps(payload) + "\n").encode())
            await self.process.stdin.drain()

    async def request(self, method: str, params: dict | None = None) -> dict:
        if not self.process or self.process.returncode is not None or not self.process.stdin:
            raise AppServerError("App Server is not running")
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        try:
            async with self._write_lock:
                self.process.stdin.write((json.dumps(message) + "\n").encode())
                await self.process.stdin.drain()
            return await asyncio.wait_for(future, timeout=self.timeout)
        except (asyncio.TimeoutError, OSError) as exc:
            self._pending.pop(request_id, None)
            raise AppServerError(f"App Server request {method} failed: {exc}") from exc

    async def get_account(self) -> dict:
        self.account = await self.request("account/read", {"refresh": True})
        return self.account

    async def get_rate_limits(self) -> dict:
        return await self.request("account/rateLimits/read", {})

    async def is_authenticated(self) -> bool:
        try:
            account = await self.get_account()
        except AppServerError:
            return False
        return _authenticated(account)

    async def reconnect(self):
        await self.stop()
        await self.start()

    async def stop(self):
        proc, self.process = self.process, None
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

def _authenticated(data: dict) -> bool:
    # App Server schemas have represented auth as either account.authMode or authStatus.
    account = data.get("account") if isinstance(data.get("account"), dict) else data
    mode = account.get("authMode") or account.get("auth_mode")
    # Require an explicit ChatGPT session. A generic authenticated flag is not enough:
    # App Server can also be signed in with separately billed API credentials.
    return str(mode or "").lower().replace("-", "_") in {"chatgpt", "chatgpt_auth", "chatgptauth"}
