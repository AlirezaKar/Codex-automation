from __future__ import annotations
import asyncio, json, logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Awaitable
from sqlalchemy.orm import Session
from database.models import UsageSnapshot as UsageSnapshotRecord, UsageWindowRecord
from core.exceptions import UsageUnavailable
from core.security import redact_secrets

log = logging.getLogger(__name__)

@dataclass(frozen=True)
class UsageWindow:
    limit_id: str
    window_duration_minutes: int
    used_percent: float
    remaining_percent: float
    resets_at: datetime | None

@dataclass(frozen=True)
class UsageSnapshot:
    timestamp: datetime
    windows: list[UsageWindow]
    authenticated: bool
    valid: bool
    raw: dict
    account_scope: str | None = None

# Backwards-friendly explicit name used by internal tests and integrations.
UsageSnapshotData = UsageSnapshot

class UsageMonitor:
    def __init__(self, app_server, session_factory, interval_seconds=300, max_age_seconds=360, on_event=None):
        self.app_server, self.session_factory = app_server, session_factory
        self.interval_seconds, self.max_age_seconds = interval_seconds, max_age_seconds
        self.on_event = on_event
        self.current: UsageSnapshotData | None = None
        self._stop = asyncio.Event()

    async def poll_once(self) -> UsageSnapshotData:
        account = await self.app_server.get_account()
        authenticated = _is_authenticated(account)
        raw = await self.app_server.get_rate_limits()
        windows = normalize_rate_limits(raw)
        # Auth, at least one complete window and all percentage values are mandatory.
        valid = authenticated and bool(windows) and all(0 <= w.used_percent <= 100 and 0 <= w.remaining_percent <= 100 for w in windows)
        scope = _account_scope(account)
        snapshot = UsageSnapshotData(datetime.now(timezone.utc), windows, authenticated, valid, raw, scope)
        with self.session_factory() as session:
            record = UsageSnapshotRecord(timestamp=snapshot.timestamp, authenticated=authenticated, valid=valid, raw_response=json.dumps(raw, default=str))
            session.add(record)
            session.flush()
            record.windows.extend(UsageWindowRecord(limit_id=w.limit_id, window_duration_minutes=w.window_duration_minutes,
                used_percent=w.used_percent, remaining_percent=w.remaining_percent, resets_at=w.resets_at) for w in windows)
            session.commit()
        previous = self.current
        self.current = snapshot
        await self._emit("usage.updated", {"valid": valid, "windows": len(windows)})
        if not valid:
            await self._emit("usage.unavailable", {"reason": "unauthenticated or incomplete rate-limit data"})
        elif windows and any(w.remaining_percent <= 0 for w in windows):
            await self._emit("usage.exhausted", {"windows": [w.limit_id for w in windows if w.remaining_percent <= 0]})
        elif windows and all(w.remaining_percent > 0 for w in windows):
            await self._emit("usage.available", {"windows": len(windows)})
        if valid and previous and previous.valid:
            old = _short_window(previous.windows)
            new = _short_window(windows)
            if old and new and old.remaining_percent < 100 <= new.remaining_percent:
                await self._emit("usage.reset", {"window": new.limit_id})
        if authenticated is False and (previous is None or previous.authenticated):
            await self._emit("auth.expired", {})
        return snapshot

    async def _emit(self, name, payload):
        if self.on_event:
            result = self.on_event(name, payload)
            if asyncio.iscoroutine(result):
                await result

    async def run(self):
        self._stop.clear()
        reconnect_delay=1
        while not self._stop.is_set():
            try:
                await self.poll_once()
                reconnect_delay=1
            except Exception as exc:
                message=redact_secrets(exc)
                log.warning("Usage poll failed: %s", message)
                self.current = None
                await self._emit("usage.unavailable", {"reason": message})
                try:
                    await asyncio.sleep(reconnect_delay)
                    await self.app_server.reconnect()
                    reconnect_delay=min(reconnect_delay*2,60)
                except asyncio.CancelledError:
                    raise
                except Exception as reconnect_error:
                    log.warning("Codex App Server reconnect failed: %s",redact_secrets(reconnect_error))
                    reconnect_delay=min(reconnect_delay*2,60)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass

    def stop(self):
        self._stop.set()

    def fresh(self) -> bool:
        return bool(self.current and self.current.valid and (datetime.now(timezone.utc) - self.current.timestamp).total_seconds() <= self.max_age_seconds)

def normalize_rate_limits(data: dict) -> list[UsageWindow]:
    """Normalize known App Server rate-limit forms; missing/ambiguous usage is rejected."""
    root = data.get("rateLimits", data.get("rate_limits", data))
    if isinstance(root, list):
        candidates = root
        root = {}
    elif isinstance(root, dict):
        candidates = root.get("rateLimits", root.get("rate_limits"))
    else:
        return []
    account_scope = root.get("accountId") or root.get("account_id")
    if candidates is None:
        candidates = [root] if any(k in root for k in ("primary", "usedPercent", "used_percent")) else []
    if isinstance(candidates, dict):
        candidates = [candidates]
    result = []
    for item in candidates or []:
        if not isinstance(item, dict):
            continue
        lid = item.get("limitId") or item.get("limit_id") or item.get("id") or "codex"
        groups = [item.get("primary"), item.get("secondary")]
        flat = not any(group is not None for group in groups)
        if flat:
            groups = [item]
        for idx, group in enumerate(groups):
            if not isinstance(group, dict):
                continue
            used = group.get("usedPercent", group.get("used_percent"))
            if used is None:
                remaining = group.get("remainingPercent", group.get("remaining_percent"))
                used = 100 - float(remaining) if remaining is not None else None
            if used is None:
                continue
            used = float(used)
            duration = group.get("windowDurationMins", group.get("window_duration_mins", group.get("windowDurationMinutes", group.get("window_duration_minutes", 0))))
            if not duration and idx == 0 and not flat:
                duration = 300
            reset = group.get("resetsAt", group.get("resets_at"))
            result.append(UsageWindow(f"{lid}:{'primary' if idx == 0 and not flat else 'secondary' if not flat else 'window'}", int(duration or 0), used, max(0.0, min(100.0, 100.0-used)), _parse_datetime(reset)))
    # A duplicate limit may produce one main window per rate limit, keep actual windows.
    return result

def _parse_datetime(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if abs(value) > 100_000_000_000 else value
        return datetime.fromtimestamp(seconds, timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None

def _short_window(windows):
    return min(windows, key=lambda w: w.window_duration_minutes or 10**9) if windows else None

def _is_authenticated(account):
    data = account.get("account", account) if isinstance(account, dict) else {}
    mode = data.get("authMode") or data.get("auth_mode")
    # Fail closed unless Codex explicitly identifies the existing ChatGPT session.
    return str(mode or "").lower().replace("-", "_") in {"chatgpt", "chatgpt_auth", "chatgptauth"}

def _account_scope(account):
    data = account.get("account", account) if isinstance(account, dict) else {}
    return str(data.get("id") or data.get("accountId") or data.get("email") or "unknown-account")
