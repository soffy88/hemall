"""线上单柜台确认收款测试（feature/online-order-counter-confirm）。

覆盖 confirm_online_order_paid 的状态机与 _online_order_out 的
confirmable 判定，用假 pool/conn，不依赖真实 DB：
- draft → confirmed，写 payment_provider_name=counter:<方式> 与状态历史，
  并同事务建 counter_ticket + counter_settlement 链回订单（小票/日结
  只认这两张表，2026-12-14 P1 补全），提交后补跑持有券核销
- 已 confirmed 重复确认幂等返回 already_confirmed，不重复建结算单
- 称重金额未定版（pending_customer 等）409，不落账
- 已取消等其它状态 409；订单不存在 404；非法支付方式 422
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
        self.fetched = []

    def transaction(self):
        return _Tx()

    async def fetchrow(self, sql, *args):
        self.fetched.append((sql, args))
        if "INSERT INTO counter_ticket" in sql:
            return {"id": "ticket-1"}
        if "INSERT INTO" in sql and "counter_settlement" in sql:
            return {"id": "settlement-1"}
        if "voucher_ledger" in sql or "cash_voucher_ledger" in sql:
            return {"id": "ledger-1"}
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


def _row(status="draft", weigh_status=None, total=2599, ticket_id=None):
    return {
        "id": "order-1",
        "status": status,
        "weigh_status": weigh_status,
        "grand_total_cents": total,
        "customer_id": "cust-1",
        "counter_ticket_id": ticket_id,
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
        "counter_ticket_id": "ticket-1",
        "counter_settlement_id": "settlement-1",
        "payment_method": "wechat",
        "voucher_finalized": True,
    }
    sqls = [s for s, _ in pool.conn.executed]
    assert any("UPDATE customer_order" in s for s in sqls)
    assert any("INSERT INTO order_status_history" in s for s in sqls)
    update_args = next(a for s, a in pool.conn.executed if "UPDATE customer_order" in s)
    assert update_args[0] == "counter:wechat"
    assert update_args[2] == "ticket-1"
    fetched = pool.conn.fetched
    ticket_sql, ticket_args = next(
        (s, a) for s, a in fetched if "INSERT INTO counter_ticket" in s
    )
    assert "'settled'" in ticket_sql
    assert ticket_args[0] == "cust-1"
    _, settle_args = next(
        (s, a) for s, a in fetched if "counter_settlement" in s and "INSERT" in s
    )
    # ticket_id, cashier, method, due=received=订单总额（找零在 SQL 里写死 0）
    assert settle_args == ("ticket-1", "boss@test.dev", "wechat", 2599, 2599)
    # 提交后补跑持有券核销（购物券 + 代金券 held → posted）
    assert any("voucher_ledger" in s for s, _ in fetched)
    assert any("cash_voucher_ledger" in s for s, _ in fetched)


@pytest.mark.asyncio
async def test_confirm_idempotent_when_already_confirmed():
    pool = _Pool(_row(status="confirmed", ticket_id="ticket-9"))
    res = await confirm_online_order_paid(pool, "order-1", "cash", "boss@test.dev")
    assert res["already_confirmed"] is True
    assert res["counter_ticket_id"] == "ticket-9"
    assert pool.conn.executed == []
    assert not any("INSERT" in s for s, _ in pool.conn.fetched)


@pytest.mark.asyncio
async def test_confirm_rejects_unknown_payment_method():
    pool = _Pool(_row())
    with pytest.raises(HTTPException) as ei:
        await confirm_online_order_paid(pool, "order-1", "bitcoin", "boss@test.dev")
    assert ei.value.status_code == 422
    assert pool.conn.executed == []
    assert pool.conn.fetched == []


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
