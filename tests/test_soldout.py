"""沽清 (soldout) — 日期口径与查询助手测试 (内存 fake conn)。"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.soldout import fetch_soldout_ids, is_sold_out, shanghai_today

UTC = ZoneInfo("UTC")
TZ = ZoneInfo("Asia/Shanghai")


class StubConn:
    """只实现 soldout 助手用到的 execute/fetch/fetchval。"""

    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = rows
        self.ensured = 0

    async def execute(self, sql: str, *args: Any) -> str:
        self.ensured += 1
        return "OK"

    async def fetch(self, sql: str, on) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["soldout_date"] == on]

    async def fetchval(self, sql: str, product_id: str, on) -> Any:
        for r in self.rows:
            if r["product_id"] == product_id and r["soldout_date"] == on:
                return 1
        return None


def test_shanghai_today_uses_shanghai_date():
    # UTC 2026-12-02 17:30 = 上海 2026-12-03 01:30
    now_utc = datetime(2026, 12, 2, 17, 30, tzinfo=UTC)
    assert shanghai_today(now_utc).isoformat() == "2026-12-03"
    # 上海 2026-12-02 23:59 仍是 12-02
    now_sh = datetime(2026, 12, 2, 23, 59, tzinfo=TZ)
    assert shanghai_today(now_sh).isoformat() == "2026-12-02"


@pytest.mark.asyncio
async def test_fetch_ids_only_today():
    from datetime import date

    rows = [
        {"product_id": "p1", "soldout_date": date(2026, 12, 2)},
        {"product_id": "p2", "soldout_date": date(2026, 12, 1)},
    ]
    conn = StubConn(rows)
    ids = await fetch_soldout_ids(conn, on=date(2026, 12, 2))
    assert ids == {"p1"}
    assert conn.ensured >= 1


@pytest.mark.asyncio
async def test_is_sold_out_expires_next_day():
    from datetime import date

    rows = [{"product_id": "p1", "soldout_date": date(2026, 12, 2)}]
    conn = StubConn(rows)
    assert await is_sold_out(conn, "p1", on=date(2026, 12, 2)) is True
    assert await is_sold_out(conn, "p1", on=date(2026, 12, 3)) is False
    assert await is_sold_out(conn, "pX", on=date(2026, 12, 2)) is False
