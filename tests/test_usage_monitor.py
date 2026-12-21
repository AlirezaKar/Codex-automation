from datetime import datetime, timezone
from core.usage_monitor import normalize_rate_limits, UsageMonitor

def test_normalize_app_server_primary_secondary():
    result=normalize_rate_limits({"rateLimits":{"limitId":"codex","primary":{"usedPercent":0,"windowDurationMins":300,"resetsAt":"2026-12-22T10:00:00Z"},"secondary":{"usedPercent":50,"windowDurationMins":10080,"resetsAt":1766400000}}})
    assert len(result)==2
    assert result[0].remaining_percent==100
    assert result[0].window_duration_minutes==300
    assert result[0].resets_at.tzinfo is not None
    assert result[1].remaining_percent==50

def test_normalize_rejects_missing_percentages():
    assert normalize_rate_limits({"rateLimits":{"primary":{"windowDurationMins":300}}})==[]

def test_normalize_remaining_variant():
    windows=normalize_rate_limits({"rate_limits":[{"id":"short","used_percent":25,"window_duration_minutes":60}]})
    assert windows[0].remaining_percent==75

def test_freshness_is_false_without_successful_poll(db):
    monitor=UsageMonitor(None,db)
    assert not monitor.fresh()

def test_chatgpt_auth_mode_is_required():
    from core.app_server import _authenticated
    assert _authenticated({'account':{'authMode':'chatgpt'}})
    assert not _authenticated({'account':{'authMode':'apiKey','authenticated':True}})
    assert not _authenticated({'account':{'authenticated':True}})
