"""盘点 (stocktake) 服务层测试 — fake 连接, 不连真库。

钉住的规矩:
- 建单快照全部 active 批次的账面数/预留数/成本价;
- 录数: 负数在触库之前拒绝; 非 draft 单据拒绝; 只更新本单的行;
- 确认: 盘盈写 adjustment_up、盘亏写 adjustment_down, 未盘行与
  无差异行跳过; 任一行调整被 reserved/负库存守卫拦截 → 整单中止
  (回滚且不置 confirmed), 异常消息带出问题批次;
- 重复确认、取消已确认单据都必须拒绝。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.inventory.service import (
    InventoryService,
    StocktakeConflictError,
    StocktakeNotFoundError,
)
from tests.service_fakes import FakeConn, FakePool

pytestmark = pytest.mark.asyncio


def _svc(conn: FakeConn) -> InventoryService:
    return InventoryService(FakePool(conn))


def _session(**over):
    row = {
        "id": "st-1",
        "status": "draft",
        "note": "月末盘点",
        "operator_id": "staff-1",
        "created_at": "2026-12-02T20:00:00+08:00",
        "confirmed_at": None,
        "confirmed_by": None,
    }
    row.update(over)
    return row


def _batch(**over):
    row = {
        "id": "batch-1",
        "variant_id": "var-1",
        "location_id": "loc-1",
        "stock_qty": 100,
        "reserved_qty": 10,
        "cost_price_cents": 250,
        "product_id": "prod-1",
    }
    row.update(over)
    return row


def _count(**over):
    row = {
        "session_id": "st-1",
        "batch_id": "batch-1",
        "product_id": "prod-1",
        "variant_id": "var-1",
        "location_id": "loc-1",
        "book_qty": 100,
        "reserved_qty": 10,
        "cost_price_cents": 250,
        "counted_qty": None,
    }
    row.update(over)
    return row


def _script_session(conn: FakeConn, *rows) -> None:
    conn.on(r"SELECT \* FROM stocktake_session WHERE id", *rows)


async def test_create_stocktake_snapshots_active_batches():
    conn = FakeConn()
    conn.on(
        r"FROM inventory_batch b JOIN product_variant",
        [
            _batch(),
            _batch(
                id="batch-2",
                variant_id="var-2",
                product_id="prod-2",
                stock_qty=0,
                reserved_qty=0,
                cost_price_cents=None,
            ),
        ],
    )
    _script_session(conn, _session())
    svc = _svc(conn)

    result = await svc.create_stocktake(operator_id="staff-1", note="月末盘点")

    assert result["id"] == "st-1"
    assert result["status"] == "draft"
    assert result["line_count"] == 2
    assert result["counted_count"] == 0
    inserts = conn.issued(r"INSERT INTO stocktake_count")
    assert len(inserts) == 2
    args = inserts[0][1]
    assert args[1] == "batch-1" and args[2] == "prod-1"
    assert args[5] == 100 and args[6] == 10 and args[7] == 250
    assert inserts[1][1][7] is None  # 成本缺失 → 快照为 None
    assert conn.committed == 1


async def test_set_counts_rejects_negative_before_touching_db():
    conn = FakeConn()
    svc = _svc(conn)

    with pytest.raises(ValueError):
        await svc.set_counts(
            "st-1", [{"batch_id": "batch-1", "counted_qty": -1}]
        )

    assert conn.statements == []


async def test_set_counts_rejects_non_draft_session():
    conn = FakeConn()
    _script_session(conn, _session(status="confirmed"))
    svc = _svc(conn)

    with pytest.raises(StocktakeConflictError):
        await svc.set_counts(
            "st-1", [{"batch_id": "batch-1", "counted_qty": 3}]
        )

    assert not conn.did_issue(r"UPDATE stocktake_count")


async def test_set_counts_updates_rows_and_returns_detail():
    conn = FakeConn()
    _script_session(conn, _session())
    conn.on(
        r"FROM stocktake_count c",
        [
            _count(
                counted_qty=95,
                product_title="土豆",
                sku_code="VEG-011",
                batch_no="B-1",
            )
        ],
    )
    svc = _svc(conn)

    result = await svc.set_counts(
        "st-1", [{"batch_id": "batch-1", "counted_qty": 95}]
    )

    updates = conn.issued(r"UPDATE stocktake_count SET counted_qty")
    assert len(updates) == 1
    assert updates[0][1] == (95, "st-1", "batch-1")
    assert result["summary"]["counted_count"] == 1
    assert result["items"][0]["variance"] == -5


async def test_get_stocktake_computes_variance_and_summary():
    conn = FakeConn()
    _script_session(conn, _session())
    conn.on(
        r"FROM stocktake_count c",
        [
            _count(batch_id="batch-1", counted_qty=105),
            _count(
                batch_id="batch-2",
                book_qty=50,
                counted_qty=40,
                cost_price_cents=None,
            ),
            _count(batch_id="batch-3", book_qty=7, counted_qty=None),
        ],
    )
    svc = _svc(conn)

    result = await svc.get_stocktake("st-1")

    items = {i["batch_id"]: i for i in result["items"]}
    assert items["batch-1"]["variance"] == 5
    assert items["batch-1"]["variance_value_cents"] == 1250
    assert items["batch-2"]["variance"] == -10
    assert items["batch-2"]["variance_value_cents"] is None  # 未计价
    assert items["batch-3"]["variance"] is None  # 未盘
    assert result["summary"] == {
        "line_count": 3,
        "counted_count": 2,
        "total_variance_qty": -5,
        "total_variance_value_cents": 1250,
        "valued_count": 1,
    }


async def test_get_stocktake_missing_raises_not_found():
    conn = FakeConn()
    _script_session(conn, None)
    svc = _svc(conn)

    with pytest.raises(StocktakeNotFoundError):
        await svc.get_stocktake("nope")


async def test_list_stocktakes_returns_items_with_counts():
    conn = FakeConn()
    conn.on(
        r"FROM stocktake_session s",
        [_session(line_count=12, counted_count=5)],
    )
    svc = _svc(conn)

    result = await svc.list_stocktakes()

    assert result["items"][0]["line_count"] == 12
    assert result["items"][0]["counted_count"] == 5


async def test_confirm_adjusts_up_and_down_and_skips_rest():
    conn = FakeConn()
    _script_session(
        conn,
        _session(),
        _session(status="confirmed", confirmed_by="staff-9"),
    )
    conn.on(
        r"SELECT \* FROM stocktake_count WHERE session_id",
        [
            _count(batch_id="batch-1", counted_qty=105),  # 盘盈 +5
            _count(
                batch_id="batch-2",
                product_id="prod-2",
                variant_id="var-2",
                book_qty=50,
                reserved_qty=0,
                cost_price_cents=None,
                counted_qty=40,
            ),  # 盘亏 -10
            _count(batch_id="batch-3", book_qty=7, counted_qty=7),  # 无差异
            _count(batch_id="batch-4", book_qty=3, counted_qty=None),  # 未盘
        ],
    )
    conn.on(r"UPDATE inventory_batch SET stock_qty = stock_qty \+", {"id": "ok"})
    conn.on(
        r"FROM stocktake_count c",
        [
            _count(batch_id="batch-1", counted_qty=105),
            _count(batch_id="batch-2", counted_qty=40),
        ],
    )
    svc = _svc(conn)

    result = await svc.confirm_stocktake("st-1", operator_id="staff-9")

    updates = conn.issued(r"UPDATE inventory_batch SET stock_qty = stock_qty \+")
    assert [u[1] for u in updates] == [(5, "batch-1"), (-10, "batch-2")]
    movements = conn.issued(r"INSERT INTO stock_movement")
    assert len(movements) == 2
    up = movements[0][1]
    assert up[3] == "batch-1"
    assert up[4] == "adjustment_up" and up[5] == 5
    assert up[6] == Decimal("2.5")  # 成本快照 250 分 → 2.5 元
    assert up[7] == "stocktake" and up[8] == "st-1"
    down = movements[1][1]
    assert down[4] == "adjustment_down" and down[5] == 10
    assert down[6] is None  # 成本缺失 → unit_cost 为 None
    assert conn.did_issue(r"UPDATE stocktake_session SET status = 'confirmed'")
    assert result["status"] == "confirmed"
    assert conn.committed == 1
    assert conn.rolled_back == 0


async def test_confirm_guard_failure_aborts_whole_stocktake():
    conn = FakeConn()
    _script_session(conn, _session())
    conn.on(
        r"SELECT \* FROM stocktake_count WHERE session_id",
        [
            _count(batch_id="batch-1", counted_qty=90),  # -10, 先行成功
            _count(
                batch_id="batch-2",
                product_id="prod-2",
                variant_id="var-2",
                book_qty=50,
                reserved_qty=48,
                counted_qty=40,
            ),  # 调整后 40 < 预留 48 → 守卫拦截
        ],
    )
    conn.on(
        r"UPDATE inventory_batch SET stock_qty = stock_qty \+",
        {"id": "batch-1"},
        None,
    )
    svc = _svc(conn)

    with pytest.raises(StocktakeConflictError) as excinfo:
        await svc.confirm_stocktake("st-1", operator_id="staff-9")

    assert "batch-2" in str(excinfo.value)
    assert conn.rolled_back == 1
    assert not conn.did_issue(r"UPDATE stocktake_session SET status = 'confirmed'")


async def test_confirm_rejects_already_confirmed():
    conn = FakeConn()
    _script_session(conn, _session(status="confirmed"))
    svc = _svc(conn)

    with pytest.raises(StocktakeConflictError):
        await svc.confirm_stocktake("st-1", operator_id="staff-9")

    assert not conn.did_issue(r"UPDATE inventory_batch")
    assert not conn.did_issue(r"INSERT INTO stock_movement")


async def test_cancel_draft_session():
    conn = FakeConn()
    _script_session(conn, _session(), _session(status="cancelled"))
    conn.on(r"FROM stocktake_count c", [])
    svc = _svc(conn)

    result = await svc.cancel_stocktake("st-1")

    assert conn.did_issue(r"UPDATE stocktake_session SET status = 'cancelled'")
    assert result["status"] == "cancelled"


async def test_cancel_confirmed_session_rejected():
    conn = FakeConn()
    _script_session(conn, _session(status="confirmed"))
    svc = _svc(conn)

    with pytest.raises(StocktakeConflictError):
        await svc.cancel_stocktake("st-1")

    assert not conn.did_issue(r"SET status = 'cancelled'")
