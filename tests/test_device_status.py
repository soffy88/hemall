"""秤与外设状态页汇总 — 纯函数测试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.scale_pending import summarize_scale_status

_TZ = ZoneInfo("Asia/Shanghai")
_NOW = datetime(2026, 12, 2, 15, 0, 0, tzinfo=_TZ)


def _counts(**over):
    counts = {
        "pending_total": 0,
        "today_pending": 0,
        "today_settled": 0,
        "today_void": 0,
    }
    counts.update(over)
    return counts


def test_empty_pool():
    out = summarize_scale_status(_counts(), None, [], now=_NOW)
    assert out["pending"] == {
        "pending_total": 0,
        "today": {"pending": 0, "settled": 0, "void": 0},
        "last_pending_at": None,
    }
    assert out["bridge_hint"]["minutes_ago"] is None
    assert "心跳" in out["bridge_hint"]["note"]
    assert out["devices"] == []
    # 未传 recognition 时整段省略
    assert "recognition" not in out


def test_counts_devices_and_recognition():
    devices = [{"id": "d1", "name": "托利多主秤", "status": "connected"}]
    last = _NOW - timedelta(minutes=25, seconds=30)
    out = summarize_scale_status(
        _counts(pending_total=7, today_pending=3, today_settled=10, today_void=1),
        last,
        devices,
        recognition={"loaded": True, "index_size": 35},
        now=_NOW,
    )
    assert out["pending"]["pending_total"] == 7
    assert out["pending"]["today"] == {"pending": 3, "settled": 10, "void": 1}
    assert out["pending"]["last_pending_at"] == last.isoformat()
    # 25 分 30 秒按整分钟向下取
    assert out["bridge_hint"]["minutes_ago"] == 25
    assert out["devices"] == devices
    assert out["recognition"] == {"loaded": True, "index_size": 35}


def test_minutes_clamped_and_iso_string_input():
    future = (_NOW + timedelta(minutes=3)).isoformat()
    out = summarize_scale_status(_counts(), future, [], now=_NOW)
    # 时钟偏差导致未来时间时不报负数
    assert out["bridge_hint"]["minutes_ago"] == 0
    assert out["pending"]["last_pending_at"] == future
