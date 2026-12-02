"""效期看板分桶与汇总 — 纯函数测试 (上海日历日口径)。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.core4_expiry import expiry_bucket, summarize_expiry_board

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 2, 15, 0, tzinfo=TZ)


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def test_bucket_boundaries():
    assert expiry_bucket(_dt("2026-12-01T23:59:00+08:00"), NOW) == "expired"
    assert expiry_bucket(_dt("2026-12-02T00:01:00+08:00"), NOW) == "today"
    assert expiry_bucket(_dt("2026-12-02T23:59:00+08:00"), NOW) == "today"
    assert expiry_bucket(_dt("2026-12-03T00:00:00+08:00"), NOW) == "d3"
    assert expiry_bucket(_dt("2026-12-05T12:00:00+08:00"), NOW) == "d3"
    assert expiry_bucket(_dt("2026-12-06T12:00:00+08:00"), NOW) == "d7"
    assert expiry_bucket(_dt("2026-12-09T23:59:00+08:00"), NOW) == "d7"
    assert expiry_bucket(_dt("2026-12-10T00:00:00+08:00"), NOW) == "later"


def test_bucket_uses_shanghai_date_not_utc():
    """UTC 12-01 17:30 = 上海 12-02 01:30 → 按上海日期算今天到期。"""
    exp = datetime(2026, 12, 1, 17, 30)  # naive 视为 UTC 语境外传入亦可
    exp = exp.replace(tzinfo=ZoneInfo("UTC"))
    assert expiry_bucket(exp, NOW) == "today"


def _row(**over):
    row = {
        "id": "b1",
        "batch_no": "B001",
        "title": "燕塘酸奶",
        "sku_code": "DRK-01",
        "stock_qty": 10,
        "reserved_qty": 2,
        "cost_price_cents": 300,
        "retail_price_cents": 450,
        "discount_label": None,
        "expiration_time": _dt("2026-12-01T08:00:00+08:00"),
    }
    row.update(over)
    return row


def test_summarize_buckets_and_values():
    rows = [
        _row(),  # expired, available 8, value 2400
        _row(
            id="b2",
            batch_no="B002",
            expiration_time=_dt("2026-12-04T08:00:00+08:00"),
            stock_qty=5,
            reserved_qty=0,
            cost_price_cents=None,
        ),  # d3, available 5, unvalued
        _row(
            id="b3",
            batch_no="B003",
            expiration_time=_dt("2026-12-20T08:00:00+08:00"),
            stock_qty=3,
            reserved_qty=1,
            cost_price_cents=100,
        ),  # later, available 2, value 200
    ]
    board = summarize_expiry_board(rows, NOW)

    assert board["buckets"]["expired"] == {
        "count": 1,
        "total_qty": 8,
        "total_value_cents": 2400,
        "unvalued_count": 0,
    }
    assert board["buckets"]["d3"]["count"] == 1
    assert board["buckets"]["d3"]["unvalued_count"] == 1
    assert board["buckets"]["d3"]["total_value_cents"] == 0
    assert board["buckets"]["later"]["total_value_cents"] == 200
    assert board["buckets"]["today"]["count"] == 0

    items = board["items"]
    assert items[0]["bucket"] == "expired"
    assert items[0]["days_remaining"] == -1
    assert items[0]["available_qty"] == 8
    assert items[0]["stock_value_cents"] == 2400
    assert items[1]["stock_value_cents"] is None
    assert items[2]["days_remaining"] == 18


def test_summarize_empty():
    board = summarize_expiry_board([], NOW)
    assert board["items"] == []
    assert all(b["count"] == 0 for b in board["buckets"].values())
