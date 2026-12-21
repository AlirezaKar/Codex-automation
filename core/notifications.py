from __future__ import annotations
import asyncio
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from sqlalchemy import select, desc
from database.models import Notification
from core.security import redact_secrets

log = logging.getLogger(__name__)

# Only these events are useful as outbound phone alerts. Routine polling events stay in-app only.
PHONE_EVENTS = {
    "usage.reset", "auth.expired", "execution.started", "execution.completed",
    "execution.failed", "execution.interrupted", "validation.failed",
}

class NotificationManager:
    """Persists in-app notices and optionally sends Telegram and ntfy alerts.

    Provider credentials are read only from environment variables and never persisted.
    """
    def __init__(self, session_factory, environ=None, timeout_seconds=8):
        self.session_factory = session_factory
        self.environ = os.environ if environ is None else environ
        self.timeout_seconds = timeout_seconds

    async def publish(self, event_type: str, message: str):
        safe_message = redact_secrets(message)[:4000]
        with self.session_factory() as session:
            notice = Notification(event_type=event_type, message=safe_message)
            session.add(notice)
            session.commit()
            session.refresh(notice)
            result = self._out(notice)
        if event_type in PHONE_EVENTS:
            outcomes=await asyncio.gather(*(asyncio.to_thread(send) for send in result if send), return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome,BaseException):
                    # Do not log provider exception text; it may contain a credential-bearing URL.
                    log.warning("Phone notification delivery failed (%s)",type(outcome).__name__)
        return {"id": notice.id, "event_type": notice.event_type, "message": notice.message,
                "created_at": notice.created_at, "read_at": notice.read_at}

    def _out(self, notice):
        text = f"Codex Workflow Manager · {notice.event_type}\n{notice.message}"
        telegram_token = self.environ.get("CWM_TELEGRAM_BOT_TOKEN", "").strip()
        telegram_chat = self.environ.get("CWM_TELEGRAM_CHAT_ID", "").strip()
        ntfy_url = self.environ.get("CWM_NTFY_URL", "").strip()
        ntfy_token = self.environ.get("CWM_NTFY_TOKEN", "").strip()
        senders = []
        if telegram_token and telegram_chat:
            senders.append(lambda: _telegram(telegram_token, telegram_chat, text, self.timeout_seconds))
        if ntfy_url:
            senders.append(lambda: _ntfy(ntfy_url, ntfy_token, text, self.timeout_seconds))
        return senders

    def list(self, limit=50, unread_only=False):
        with self.session_factory() as session:
            query = select(Notification).order_by(desc(Notification.created_at)).limit(min(max(limit, 1), 200))
            if unread_only:
                query = query.where(Notification.read_at.is_(None))
            return [{"id": n.id, "event_type": n.event_type, "message": n.message,
                     "created_at": n.created_at, "read_at": n.read_at}
                    for n in session.scalars(query).all()]

    def mark_read(self, notification_id):
        with self.session_factory() as session:
            notice = session.get(Notification, notification_id)
            if not notice:
                return False
            notice.read_at = datetime.now(timezone.utc)
            session.commit()
            return True


def _telegram(token, chat_id, text, timeout):
    # Telegram requires the bot token in its HTTPS URL. Never log or return this URL.
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": text, "disable_web_page_preview": True}).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status >= 300:
            raise RuntimeError(f"Telegram notification returned HTTP {response.status}")


def _ntfy(url, token, text, timeout):
    if not url.startswith("https://"):
        raise ValueError("CWM_NTFY_URL must use HTTPS")
    headers = {"Content-Type": "text/plain; charset=utf-8", "Title": "Codex Workflow Manager",
               "Tags": "computer,robot"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=text.encode(), headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status >= 300:
            raise RuntimeError(f"ntfy notification returned HTTP {response.status}")
