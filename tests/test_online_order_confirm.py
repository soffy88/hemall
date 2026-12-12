"""线上单柜台确认收款测试（feature/online-order-counter-confirm）。

覆盖 confirm_online_order_paid 的状态机与 _online_order_out 的
confirmable 判定，用假 pool/conn，不依赖真实 DB：
- draft → confirmed，写 payment_provider_name=counter:<方式> 与状态历史
- 已 confirmed 重复确认幂等返回 already_confirmed
- 称重金额未定版（pending_customer 等）409，不落账
- 已取消等其它状态 409；订单不存在 404
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.scale_pending import _online_order_out, confirm_online_order_paid


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Conn:
    def __init__(self, row):
        self.row = row
        self.executed = []

    def transaction(self):
        return _Tx()

    async def fetchrow(self, sql, *args):
        return self.row

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "UPDATE 1"


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *a):
        return False


class _Pool:
    def __init__(self, row):
        self.conn = _Conn(row)

    def acquire(self):
        return _Acquire(self.conn)


def _row(status="draft", weigh_status=None, total=2599):
    return {
        "id": "order-1",
        "status": status,
        "weigh_status": weigh_status,
        "grand_total_cents": total,
    }


@pytest.mark.asyncio
async def test_confirm_draft_order():
    pool = _Pool(_row())
    res = await confirm_online_order_paid(pool, "order-1", "wechat", "boss@test.dev")
    assert res == {
        "order_id": "order-1",
        "status": "confirmed",
        "grand_total_cents": 2599,
        "already_confirmed": False,
    }
    sqls = [s for s, _ in pool.conn.executed]
    assert any("UPDATE customer_order" in s for s in sqls)
    assert any("INSERT INTO order_status_history" in s for s in sqls)
    assert pool.conn.executed[0][1][0] == "counter:wechat"


@pytest.mark.asyncio
async def test_confirm_idempotent_when_already_confirmed():
    pool = _Pool(_row(status="confirmed"))
    res = await confirm_online_order_paid(pool, "order-1", "cash", "boss@test.dev")
    assert res["already_confirmed"] is True
    assert pool.conn.executed == []


@pytest.mark.asyncio
async def test_confirm_blocked_when_weigh_unsettled():
    pool = _Pool(_row(weigh_status="pending_customer"))
    with pytest.raises(HTTPException) as ei:
        await confirm_online_order_paid(pool, "order-1", "cash", "boss@test.dev")
    assert ei.value.status_code == 409
    assert pool.conn.executed == []


@pytest.mark.asyncio
async def test_confirm_rejected_for_cancelled_and_missing():
    pool = _Pool(_row(status="cancelled"))
    with pytest.raises(HTTPException) as ei:
        await confirm_online_order_paid(pool, "order-1", "cash", "boss@test.dev")
    assert ei.value.status_code == 409

    pool = _Pool(None)
    with pytest.raises(HTTPException) as ei:
        await confirm_online_order_paid(pool, "nope", "cash", "boss@test.dev")
    assert ei.value.status_code == 404


def test_online_order_out_confirmable_flag():
    base = {
        "id": "o1",
        "customer_id": None,
        "created_at": None,
        "line_items": "[]",
        "grand_total_cents": 100,
    }
    assert _online_order_out({**base, "weigh_status": None})["confirmable"] is True
    assert _online_order_out({**base, "weigh_status": "settled"})["confirmable"] is True
    assert _online_order_out({**base, "weigh_status": "disputed"})["confirmable"] is False
