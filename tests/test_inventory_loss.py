"""报损 (stock loss) 服务层测试 — fake 连接, 不连真库。

钉住的规矩:
- 报损只扣未预留库存 (stock_qty - reserved_qty), 扣预留部分必须拒绝;
- 批次不存在/非 active → InventoryBatchNotFoundError, 且不写任何流水;
- 成功时必须同时写 stock_loss_record 台账与 damage stock_movement,
  价值按批次 cost_price_cents 快照计; 成本缺失时价值为 None (未计价);
- 类别/数量校验在触库之前完成。
"""

from __future__ import annotations

import pytest

from app.inventory.service import (
    InsufficientStockError,
    InventoryBatchNotFoundError,
    InventoryService,
)
from tests.service_fakes import FakeConn, FakePool

pytestmark = pytest.mark.asyncio


def _svc(conn: FakeConn) -> InventoryService:
    return InventoryService(FakePool(conn))


def _batch(**over):
    row = {
        "id": "batch-1",
        "variant_id": "var-1",
        "location_id": "loc-1",
        "stock_qty": 100,
        "reserved_qty": 10,
        "status": "active",
        "cost_price_cents": 250,
        "product_id": "prod-1",
    }
    row.update(over)
    return row


def _script_batch(conn: FakeConn, batch_row) -> None:
    conn.on(r"SELECT b\.id, b\.variant_id", batch_row)


async def test_record_loss_happy_path_writes_record_and_damage_movement():
    conn = FakeConn()
    _script_batch(conn, _batch())
    conn.on(r"UPDATE inventory_batch SET stock_qty = stock_qty -", {"id": "batch-1"})
    conn.on(
        r"SELECT \* FROM stock_loss_record WHERE id",
        {
            "id": "loss-x",
            "batch_id": "batch-1",
            "product_id": "prod-1",
            "variant_id": "var-1",
            "location_id": "loc-1",
            "quantity": 5,
            "category": "damaged",
            "cost_price_cents": 250,
            "loss_value_cents": 1250,
            "note": "压坏外箱",
            "operator_id": "staff-9",
            "created_at": "2026-12-02T10:00:00+08:00",
        },
    )
    svc = _svc(conn)

    record = await svc.record_loss(
        batch_id="batch-1",
        quantity=5,
        category="damaged",
        note="压坏外箱",
        operator_id="staff-9",
    )

    assert record["loss_value_cents"] == 1250
    assert record["category"] == "damaged"
    loss_inserts = conn.issued(r"INSERT INTO stock_loss_record")
    assert len(loss_inserts) == 1
    args = loss_inserts[0][1]
    assert args[5] == 5 and args[6] == "damaged" and args[8] == 1250
    movements = conn.issued(r"INSERT INTO stock_movement")
    assert len(movements) == 1
    m_args = movements[0][1]
    assert m_args[4] == "damage"
    assert m_args[5] == 5
    assert m_args[7] == "stock_loss"
    assert conn.committed == 1


async def test_record_loss_rejects_quantity_beyond_available():
    """stock 10, reserved 8 → 可报损只有 2; 报 5 必须拒绝且不落库。"""
    conn = FakeConn()
    _script_batch(conn, _batch(stock_qty=10, reserved_qty=8))
    svc = _svc(conn)

    with pytest.raises(InsufficientStockError):
        await svc.record_loss(batch_id="batch-1", quantity=5, category="expired")

    assert not conn.did_issue(r"UPDATE inventory_batch")
    assert not conn.did_issue(r"INSERT INTO stock_loss_record")
    assert not conn.did_issue(r"INSERT INTO stock_movement")


async def test_record_loss_missing_batch_raises_and_writes_nothing():
    conn = FakeConn()
    _script_batch(conn, None)
    svc = _svc(conn)

    with pytest.raises(InventoryBatchNotFoundError):
        await svc.record_loss(batch_id="nope", quantity=1, category="other")

    assert not conn.did_issue(r"INSERT INTO stock_movement")
    assert not conn.did_issue(r"INSERT INTO stock_loss_record")


async def test_record_loss_inactive_batch_raises():
    conn = FakeConn()
    _script_batch(conn, _batch(status="archived"))
    svc = _svc(conn)

    with pytest.raises(InventoryBatchNotFoundError):
        await svc.record_loss(batch_id="batch-1", quantity=1, category="other")

    assert not conn.did_issue(r"UPDATE inventory_batch")


async def test_record_loss_validates_before_touching_db():
    conn = FakeConn()
    svc = _svc(conn)

    with pytest.raises(ValueError):
        await svc.record_loss(batch_id="b", quantity=1, category="stolen")
    with pytest.raises(ValueError):
        await svc.record_loss(batch_id="b", quantity=0, category="expired")

    assert conn.statements == []


async def test_record_loss_without_cost_records_null_value():
    conn = FakeConn()
    _script_batch(conn, _batch(cost_price_cents=None))
    conn.on(r"UPDATE inventory_batch SET stock_qty = stock_qty -", {"id": "batch-1"})
    conn.on(
        r"SELECT \* FROM stock_loss_record WHERE id",
        {
            "id": "loss-y",
            "batch_id": "batch-1",
            "product_id": "prod-1",
            "variant_id": "var-1",
            "location_id": "loc-1",
            "quantity": 2,
            "category": "expired",
            "cost_price_cents": None,
            "loss_value_cents": None,
            "note": None,
            "operator_id": None,
            "created_at": "2026-12-02T10:00:00+08:00",
        },
    )
    svc = _svc(conn)

    record = await svc.record_loss(batch_id="batch-1", quantity=2, category="expired")

    assert record["loss_value_cents"] is None
    loss_args = conn.issued(r"INSERT INTO stock_loss_record")[0][1]
    assert loss_args[7] is None and loss_args[8] is None
    movement_args = conn.issued(r"INSERT INTO stock_movement")[0][1]
    assert movement_args[6] is None  # unit_cost


async def test_list_losses_returns_items_and_summary():
    conn = FakeConn()
    conn.on(
        r"COUNT\(\*\) AS record_count",
        {
            "record_count": 3,
            "total_qty": 17,
            "total_value_cents": 4250,
            "valued_count": 2,
        },
    )
    conn.on(
        r"FROM stock_loss_record l",
        [
            {
                "id": "loss-1",
                "batch_id": "batch-1",
                "product_id": "prod-1",
                "variant_id": "var-1",
                "location_id": "loc-1",
                "quantity": 5,
                "category": "damaged",
                "cost_price_cents": 250,
                "loss_value_cents": 1250,
                "note": None,
                "operator_id": "staff-9",
                "created_at": "2026-12-02T10:00:00+08:00",
                "product_title": "土豆",
                "sku_code": "VEG-011",
            }
        ],
    )
    svc = _svc(conn)

    result = await svc.list_losses(category="damaged", limit=50, offset=0)

    assert result["summary"] == {
        "record_count": 3,
        "total_qty": 17,
        "total_value_cents": 4250,
        "valued_count": 2,
    }
    assert result["items"][0]["product_title"] == "土豆"
    assert result["items"][0]["sku_code"] == "VEG-011"


def test_loss_categories_match_core4_expiry_labels():
    """两处类别字典不许漂移 (core4 临期损耗与库存报损同口径)。"""
    from app.core4_expiry import LOSS_LABELS
    from app.inventory.models import LOSS_CATEGORIES

    assert LOSS_CATEGORIES == LOSS_LABELS
