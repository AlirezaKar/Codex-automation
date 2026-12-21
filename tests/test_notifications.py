import asyncio
from core.notifications import NotificationManager


def test_in_app_notifications_persist_and_can_be_marked_read(db):
    manager=NotificationManager(db,environ={})
    notice=asyncio.run(manager.publish('execution.completed','Build finished'))
    assert notice['message']=='Build finished'
    assert manager.list(unread_only=True)[0]['id']==notice['id']
    assert manager.mark_read(notice['id'])
    assert manager.list(unread_only=True)==[]


def test_notification_messages_redact_common_secrets(db):
    manager=NotificationManager(db,environ={})
    asyncio.run(manager.publish('execution.failed','credential Bearer abcdefghijklmnop and sk-12345678901234567890'))
    message=manager.list()[0]['message']
    assert 'abcdefghijklmnop' not in message
    assert 'sk-12345678901234567890' not in message
    assert '[REDACTED]' in message


def test_phone_alerts_use_both_configured_providers(monkeypatch,db):
    import core.notifications as module
    delivered=[]
    monkeypatch.setattr(module,'_telegram',lambda *args:delivered.append(('telegram',args[1])))
    monkeypatch.setattr(module,'_ntfy',lambda *args:delivered.append(('ntfy',args[0])))
    env={'CWM_TELEGRAM_BOT_TOKEN':'bot-token','CWM_TELEGRAM_CHAT_ID':'42','CWM_NTFY_URL':'https://ntfy.sh/private-topic','CWM_NTFY_TOKEN':'ntfy-token'}
    manager=NotificationManager(db,environ=env)
    asyncio.run(manager.publish('usage.reset','Allowance restored'))
    assert sorted(provider for provider,_ in delivered)==['ntfy','telegram']
    assert all('bot-token' not in str(args) and 'ntfy-token' not in str(args) for _,args in delivered)
