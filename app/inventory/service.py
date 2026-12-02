"""库存服务层 — 实时库存查询、预留/扣减/释放、出入库流水、安全库存预警。

与 obase inventory_batch 表的集成:
    inventory_batch 表已有 stock_qty / reserved_qty 字段, 本服务在其之上
    构建"出入库流水 (stock_movement)"层, 所有库存变动先写流水再更新批次表,
    保证审计可追溯性。

调用方式:
    from app.inventory.service import InventoryService

    svc = InventoryService(pool)
    snapshot = await svc.get_stock(product_id="p1", location_id=loc_id)
    await svc.reserve_stock(order_id="o1", product_id="p1", qty=2, ...)
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any

from obase.persistence.pool import PgPool

from ..events import fire_event
from .models import (
    LOSS_CATEGORIES,
    StockAlert,
    StockMovementType,
    StockSnapshot,
)

logger = logging.getLogger("hemall.inventory")


class InsufficientStockError(Exception):
    """库存不足。"""

    def __init__(
        self, product_id: str, variant_id: str | None, requested: int, available: int
    ) -> None:
        self.product_id = product_id
        self.variant_id = variant_id
        self.requested = requested
        self.available = available
        super().__init__(
            f"insufficient stock for {product_id} (variant={variant_id}): "
            f"requested {requested}, available {available}"
        )


class ReservationConflictError(Exception):
    """预留记录与库存账本不一致。"""


class InventoryBatchNotFoundError(Exception):
    """目标批次不存在，或不处于可入库的 active 状态。

    入库必须以批次更新成功为前提：否则会写出"账面入库、库存不变"的假流水，
    使 stock_movement 台账与 inventory_batch 真实余量永久分叉。
    """

    def __init__(self, batch_id: str | None, reason: str = "not found or not active") -> None:
        self.batch_id = batch_id
        super().__init__(f"inventory batch {batch_id} {reason}")


class StocktakeNotFoundError(Exception):
    """盘点单不存在。"""

    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id
        super().__init__(f"stocktake session {session_id} not found")


class StocktakeConflictError(Exception):
    """盘点单状态不允许该操作, 或确认时批次调整被库存守卫拦截。"""


class InventoryService:
    """库存服务 — 封装所有库存相关操作。"""

    def __init__(self, pool: PgPool, event_engine: Any | None = None) -> None:
        self._pool = pool
        self._event_engine = event_engine

    # ── 实时库存查询 ─────────────────────────────────────────────

    async def get_stock(
        self,
        product_id: str,
        location_id: str,
        variant_id: str | None = None,
    ) -> list[StockSnapshot]:
        """查询商品在指定仓库的库存快照 (支持多批次)。"""
        async with self._pool.acquire() as conn:
            if variant_id:
                rows = await conn.fetch(
                    """
                    SELECT ib.id as batch_id, pv.product_id, ib.variant_id,
                           ib.location_id, ib.stock_qty, ib.reserved_qty,
                           sl.name as location_name
                    FROM inventory_batch ib
                    JOIN product_variant pv ON pv.id = ib.variant_id
                    JOIN stock_location sl ON sl.id = ib.location_id
                    WHERE pv.product_id = $1 AND ib.variant_id = $2
                      AND ib.location_id = $3 AND ib.stock_qty > 0
                    ORDER BY ib.created_at ASC  -- FIFO: 老批次优先
                    """,
                    product_id,
                    variant_id,
                    location_id,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT ib.id as batch_id, pv.product_id, ib.variant_id,
                           ib.location_id, ib.stock_qty, ib.reserved_qty,
                           sl.name as location_name
                    FROM inventory_batch ib
                    JOIN product_variant pv ON pv.id = ib.variant_id
                    JOIN stock_location sl ON sl.id = ib.location_id
                    WHERE pv.product_id = $1
                      AND ib.location_id = $2 AND ib.stock_qty > 0
                    ORDER BY ib.created_at ASC
                    """,
                    product_id,
                    location_id,
                )

        return [
            StockSnapshot(
                product_id=str(r["product_id"]),
                variant_id=(str(r["variant_id"]) if r["variant_id"] else None),
                location_id=str(r["location_id"]),
                location_name=r["location_name"],
                total_qty=r["stock_qty"],
                available_qty=r["stock_qty"] - r["reserved_qty"],
                reserved_qty=r["reserved_qty"],
                batch_id=str(r["batch_id"]),
            )
            for r in rows
        ]

    async def get_available_stock(
        self,
        product_id: str,
        location_id: str,
        variant_id: str | None = None,
    ) -> int:
        """查询可用库存总量 (跨批次汇总)。"""
        snapshots = await self.get_stock(product_id, location_id, variant_id)
        return sum(s.available_qty for s in snapshots)

    async def check_availability(
        self,
        product_id: str,
        location_id: str,
        quantity: int,
        variant_id: str | None = None,
    ) -> bool:
        """检查库存是否充足。"""
        available = await self.get_available_stock(product_id, location_id, variant_id)
        return available >= quantity

    async def get_stock_summary(
        self,
        product_id: str | None = None,
        location_id: str | None = None,
        low_stock_only: bool = False,
    ) -> list[dict[str, Any]]:
        """库存汇总查询 (支持按商品/仓库/低库存过滤)。"""
        conditions = ["ib.stock_qty > 0"]
        params: list[Any] = []
        param_idx = 1

        if product_id:
            conditions.append(f"pv.product_id = ${param_idx}")
            params.append(product_id)
            param_idx += 1

        if location_id:
            conditions.append(f"ib.location_id = ${param_idx}")
            params.append(location_id)
            param_idx += 1

        where = " AND ".join(conditions)
        having = ""
        if low_stock_only:
            having = (
                "HAVING SUM(ib.stock_qty - ib.reserved_qty) <= COALESCE("
                "(SELECT safety_threshold FROM product_safety_stock "
                "WHERE product_id = pv.product_id::text "
                "AND variant_id IS NOT DISTINCT FROM ib.variant_id::text "
                "AND location_id = ib.location_id), 10)"
            )

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT pv.product_id, ib.variant_id, ib.location_id,
                       SUM(ib.stock_qty) as total_qty,
                       SUM(ib.reserved_qty) as reserved_qty,
                       SUM(ib.stock_qty - ib.reserved_qty) as available_qty,
                       sl.name as location_name,
                       COUNT(*) as batch_count
                FROM inventory_batch ib
                JOIN product_variant pv ON pv.id = ib.variant_id
                JOIN stock_location sl ON sl.id = ib.location_id
                WHERE {where}
                GROUP BY pv.product_id, ib.variant_id, ib.location_id, sl.name
                {having}
                ORDER BY available_qty ASC
                """,
                *params,
            )

        return [dict(r) for r in rows]

    # ── 库存预留 (下单时调用) ────────────────────────────────────

    async def reserve_stock(
        self,
        *,
        order_id: str,
        product_id: str,
        quantity: int,
        location_id: str,
        variant_id: str | None = None,
        reservation_key: str | None = None,
    ) -> list[str]:
        """为订单预留库存 (FIFO: 老批次优先)。

        返回被预留的 batch_id 列表。
        库存不足时抛出 InsufficientStockError。
        """
        allocations = await self.reserve_stock_allocations(
            order_id=order_id,
            product_id=product_id,
            quantity=quantity,
            location_id=location_id,
            variant_id=variant_id,
            reservation_key=reservation_key,
        )

        logger.info(
            "reserved %d units of %s for order %s across %d batches",
            quantity,
            product_id,
            order_id,
            len(allocations),
        )
        return [str(allocation["batch_id"]) for allocation in allocations]

    async def reserve_stock_allocations(
        self,
        *,
        order_id: str,
        product_id: str,
        quantity: int,
        location_id: str,
        variant_id: str | None = None,
        reservation_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """原子 FIFO 预留，并返回每个 batch 的精确 allocation。

        库存检查和扣 reserved_qty 必须在同一事务、同一批次行锁内完成；
        ``get_stock`` 后再更新会在并发下产生 TOCTOU 超卖。
        """
        if quantity <= 0:
            raise ValueError("quantity must be positive")

        base_key = reservation_key or (
            f"order:{order_id}:product:{product_id}:"
            f"variant:{variant_id or '-'}:location:{location_id}"
        )
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                # Serialize retries using the same idempotency key before the
                # batch scan. A unique constraint alone is too late: a second
                # transaction could increment reserved_qty before its INSERT
                # hits ON CONFLICT.
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext($1))",
                    base_key,
                )
                existing = await conn.fetch(
                    """
                    SELECT id AS reservation_id, batch_id, location_id, quantity,
                           product_id, variant_id
                    FROM inventory_reservation
                    WHERE left(idempotency_key, length($1) + 1) = $1 || ':'
                    ORDER BY created_at, id
                    """,
                    base_key,
                )
                if existing:
                    existing_qty = sum(int(row["quantity"]) for row in existing)
                    if existing_qty != quantity:
                        raise ReservationConflictError(
                            "reservation key already used for quantity "
                            f"{existing_qty}, requested {quantity}"
                        )
                    return [
                        {
                            "reservation_id": str(row["reservation_id"]),
                            "batch_id": str(row["batch_id"]),
                            "location_id": str(row["location_id"]),
                            "quantity": int(row["quantity"]),
                            "product_id": str(row["product_id"]),
                            "variant_id": (str(row["variant_id"]) if row["variant_id"] else None),
                        }
                        for row in existing
                    ]

                if variant_id is None:
                    rows = await conn.fetch(
                        """
                        SELECT ib.id, ib.stock_qty, ib.reserved_qty, ib.location_id, ib.variant_id
                        FROM inventory_batch ib
                        JOIN product_variant pv ON pv.id = ib.variant_id
                        WHERE pv.product_id = $1
                          AND ib.location_id = $2 AND ib.status = 'active'
                          AND ib.stock_qty > 0
                        ORDER BY ib.created_at ASC, ib.id ASC
                        FOR UPDATE
                        """,
                        product_id,
                        location_id,
                    )
                else:
                    rows = await conn.fetch(
                        """
                        SELECT ib.id, ib.stock_qty, ib.reserved_qty, ib.location_id, ib.variant_id
                        FROM inventory_batch ib
                        JOIN product_variant pv ON pv.id = ib.variant_id
                        WHERE pv.product_id = $1 AND ib.variant_id = $2
                          AND ib.location_id = $3 AND ib.status = 'active'
                          AND ib.stock_qty > 0
                        ORDER BY ib.created_at ASC, ib.id ASC
                        FOR UPDATE
                        """,
                        product_id,
                        variant_id,
                        location_id,
                    )

                total_available = sum(
                    max(0, int(row["stock_qty"]) - int(row["reserved_qty"] or 0)) for row in rows
                )
                if total_available < quantity:
                    raise InsufficientStockError(product_id, variant_id, quantity, total_available)

                allocations: list[dict[str, Any]] = []
                remaining = quantity
                for row in rows:
                    if remaining <= 0:
                        break
                    available = int(row["stock_qty"]) - int(row["reserved_qty"] or 0)
                    to_reserve = min(available, remaining)
                    if to_reserve <= 0:
                        continue
                    batch_id = str(row["id"])
                    result = await conn.fetchrow(
                        """
                        UPDATE inventory_batch
                        SET reserved_qty = reserved_qty + $1, updated_at = NOW()
                        WHERE id = $2 AND stock_qty - reserved_qty >= $1
                        RETURNING id, location_id, variant_id
                        """,
                        to_reserve,
                        row["id"],
                    )
                    if result is None:
                        raise ReservationConflictError(
                            f"batch {batch_id} changed while reserving stock"
                        )
                    allocation_key = f"{base_key}:{batch_id}"
                    reservation_id = await conn.fetchval(
                        """
                        INSERT INTO inventory_reservation
                            (order_id, product_id, variant_id, location_id, batch_id,
                             quantity, idempotency_key)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        ON CONFLICT (idempotency_key) DO UPDATE
                        SET updated_at = inventory_reservation.updated_at
                        RETURNING id
                        """,
                        order_id,
                        product_id,
                        str(result["variant_id"]) if result["variant_id"] else None,
                        result["location_id"],
                        result["id"],
                        to_reserve,
                        allocation_key,
                    )
                    await conn.execute(
                        """
                        INSERT INTO stock_movement
                            (product_id, variant_id, location_id, batch_id,
                             movement_type, quantity, reference_type, reference_id,
                             idempotency_key)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                            ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL
                            DO NOTHING
                        """,
                        product_id,
                        str(result["variant_id"]) if result["variant_id"] else None,
                        result["location_id"],
                        result["id"],
                        StockMovementType.RESERVE.value,
                        to_reserve,
                        "order",
                        order_id,
                        f"movement:{allocation_key}",
                    )
                    allocations.append(
                        {
                            "reservation_id": str(reservation_id),
                            "batch_id": batch_id,
                            "location_id": str(result["location_id"]),
                            "quantity": to_reserve,
                            "product_id": product_id,
                            "variant_id": (
                                str(result["variant_id"]) if result["variant_id"] else None
                            ),
                        }
                    )
                    remaining -= to_reserve

        await self._check_safety_stock(product_id, variant_id, location_id, self._event_engine)
        return allocations

    # ── 库存扣减 (发货时调用) ────────────────────────────────────

    async def deduct_stock(
        self,
        *,
        order_id: str,
        product_id: str,
        quantity: int,
        location_id: str,
        variant_id: str | None = None,
    ) -> None:
        """扣减已预留库存 (发货时调用)。"""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                already_shipped = int(
                    await conn.fetchval(
                        """
                        SELECT COALESCE(SUM(quantity), 0)
                        FROM stock_movement
                        WHERE reference_type = 'order' AND reference_id = $1
                          AND movement_type = 'shipment'
                          AND product_id = $2 AND location_id = $3
                          AND ($4::text IS NULL OR variant_id = $4::text)
                        """,
                        order_id,
                        product_id,
                        location_id,
                        variant_id,
                    )
                    or 0
                )
                remaining = max(0, quantity - already_shipped)
                if remaining == 0:
                    return
                reservations = await conn.fetch(
                    """
                    SELECT * FROM inventory_reservation
                    WHERE order_id = $1 AND product_id = $2
                      AND location_id = $3
                      AND ($4::text IS NULL OR variant_id = $4::text)
                      AND status IN ('reserved', 'partially_released')
                    ORDER BY created_at, id
                    FOR UPDATE
                    """,
                    order_id,
                    product_id,
                    location_id,
                    variant_id,
                )
                available = sum(
                    int(row["quantity"]) - int(row["consumed_qty"]) - int(row["released_qty"])
                    for row in reservations
                )
                if available < remaining:
                    raise ReservationConflictError(
                        f"order {order_id} has {available} reserved units, needs {remaining}"
                    )
                for reservation in reservations:
                    if remaining <= 0:
                        break
                    free = (
                        int(reservation["quantity"])
                        - int(reservation["consumed_qty"])
                        - int(reservation["released_qty"])
                    )
                    to_consume = min(free, remaining)
                    if to_consume <= 0:
                        continue
                    updated = await conn.fetchrow(
                        """
                        UPDATE inventory_batch
                        SET stock_qty = stock_qty - $1, reserved_qty = reserved_qty - $1,
                            updated_at = NOW()
                        WHERE id = $2 AND stock_qty >= $1 AND reserved_qty >= $1
                        RETURNING id
                        """,
                        to_consume,
                        reservation["batch_id"],
                    )
                    if updated is None:
                        raise ReservationConflictError(
                            f"batch {reservation['batch_id']} reservation is inconsistent"
                        )
                    new_consumed = int(reservation["consumed_qty"]) + to_consume
                    new_status = (
                        "consumed"
                        if new_consumed + int(reservation["released_qty"])
                        >= int(reservation["quantity"])
                        else "reserved"
                    )
                    reservation_updated = await conn.fetchrow(
                        """
                        UPDATE inventory_reservation
                        SET consumed_qty = $1, status = $2, updated_at = NOW()
                        WHERE id = $3
                        RETURNING id
                        """,
                        new_consumed,
                        new_status,
                        reservation["id"],
                    )
                    if reservation_updated is None:
                        raise ReservationConflictError(
                            f"reservation {reservation['id']} could not be marked consumed"
                        )
                    await conn.execute(
                        """
                        INSERT INTO stock_movement
                            (product_id, variant_id, location_id, batch_id,
                             movement_type, quantity, reference_type, reference_id,
                             idempotency_key)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                            ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL
                            DO NOTHING
                        """,
                        product_id,
                        reservation["variant_id"],
                        reservation["location_id"],
                        reservation["batch_id"],
                        StockMovementType.SHIPMENT.value,
                        to_consume,
                        "order",
                        order_id,
                        f"shipment:{order_id}:{reservation['id']}:{new_consumed}",
                    )
                    remaining -= to_consume
                if remaining:
                    raise ReservationConflictError(
                        f"could not allocate shipment for order {order_id}"
                    )

        logger.info(
            "deducted %d units of %s for order %s",
            quantity,
            product_id,
            order_id,
        )

    # ── 释放预留 (取消订单时调用) ───────────────────────────────

    async def release_reservation(
        self,
        *,
        order_id: str,
        product_id: str,
        quantity: int,
        location_id: str,
        variant_id: str | None = None,
    ) -> None:
        """释放订单预留 (取消订单/超时未支付时调用)。"""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                already_released = int(
                    await conn.fetchval(
                        """
                        SELECT COALESCE(SUM(quantity), 0)
                        FROM stock_movement
                        WHERE reference_type = 'order' AND reference_id = $1
                          AND movement_type = 'unreserve'
                          AND product_id = $2 AND location_id = $3
                          AND ($4::text IS NULL OR variant_id = $4::text)
                        """,
                        order_id,
                        product_id,
                        location_id,
                        variant_id,
                    )
                    or 0
                )
                remaining = max(0, quantity - already_released)
                if remaining == 0:
                    return
                reservations = await conn.fetch(
                    """
                    SELECT * FROM inventory_reservation
                    WHERE order_id = $1 AND product_id = $2
                      AND location_id = $3
                      AND ($4::text IS NULL OR variant_id = $4::text)
                      AND status IN ('reserved', 'partially_released')
                    ORDER BY created_at, id
                    FOR UPDATE
                    """,
                    order_id,
                    product_id,
                    location_id,
                    variant_id,
                )
                available = sum(
                    int(row["quantity"]) - int(row["consumed_qty"]) - int(row["released_qty"])
                    for row in reservations
                )
                if available < remaining:
                    raise ReservationConflictError(
                        f"order {order_id} has {available} releasable units, needs {remaining}"
                    )
                for reservation in reservations:
                    if remaining <= 0:
                        break
                    free = (
                        int(reservation["quantity"])
                        - int(reservation["consumed_qty"])
                        - int(reservation["released_qty"])
                    )
                    to_release = min(free, remaining)
                    if to_release <= 0:
                        continue
                    updated = await conn.fetchrow(
                        """
                        UPDATE inventory_batch
                        SET reserved_qty = reserved_qty - $1, updated_at = NOW()
                        WHERE id = $2 AND reserved_qty >= $1
                        RETURNING id
                        """,
                        to_release,
                        reservation["batch_id"],
                    )
                    if updated is None:
                        raise ReservationConflictError(
                            f"batch {reservation['batch_id']} reservation is inconsistent"
                        )
                    new_released = int(reservation["released_qty"]) + to_release
                    consumed = int(reservation["consumed_qty"])
                    status = (
                        "released"
                        if consumed + new_released >= int(reservation["quantity"])
                        else "partially_released"
                    )
                    reservation_updated = await conn.fetchrow(
                        """
                        UPDATE inventory_reservation
                        SET released_qty = $1, status = $2, updated_at = NOW()
                        WHERE id = $3
                        RETURNING id
                        """,
                        new_released,
                        status,
                        reservation["id"],
                    )
                    if reservation_updated is None:
                        raise ReservationConflictError(
                            f"reservation {reservation['id']} could not be marked released"
                        )
                    await conn.execute(
                        """
                        INSERT INTO stock_movement
                            (product_id, variant_id, location_id, batch_id,
                             movement_type, quantity, reference_type, reference_id,
                             reason, idempotency_key)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                        ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL
                        DO NOTHING
                        """,
                        product_id,
                        reservation["variant_id"],
                        reservation["location_id"],
                        reservation["batch_id"],
                        StockMovementType.UNRESERVE.value,
                        to_release,
                        "order",
                        order_id,
                        "order cancelled or timed out",
                        f"unreserve:{order_id}:{reservation['id']}:{new_released}",
                    )
                    remaining -= to_release
                if remaining:
                    raise ReservationConflictError(
                        f"could not release reservation for order {order_id}"
                    )

        logger.info(
            "released %d units reservation of %s for order %s",
            quantity,
            product_id,
            order_id,
        )

    # ── 入库 (采购入库 / 退货入库) ───────────────────────────────

    async def receive_stock(
        self,
        *,
        product_id: str,
        quantity: int,
        location_id: str,
        movement_type: StockMovementType = StockMovementType.RECEIPT,
        variant_id: str | None = None,
        unit_cost: Decimal | None = None,
        reference_type: str | None = None,
        reference_id: str | None = None,
        reason: str | None = None,
        operator_id: str | None = None,
        batch_id: str | None = None,
    ) -> str:
        """入库操作 (增加库存)。

        返回 movement_id。
        """
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                # 增加库存。必须确认命中行：asyncpg 的 execute() 只返回
                # "UPDATE n" 状态串，忽略它会让不存在的/已归档的批次也写出
                # receipt 流水，造成台账与真实余量静默分叉。
                updated = await conn.fetchrow(
                    """
                    UPDATE inventory_batch
                    SET stock_qty = stock_qty + $1, updated_at = NOW()
                    WHERE id = $2 AND status = 'active'
                    RETURNING id
                    """,
                    quantity,
                    batch_id,
                )
                if updated is None:
                    raise InventoryBatchNotFoundError(batch_id)

                # 写流水
                movement_id = await conn.fetchval(
                    """
                    INSERT INTO stock_movement (
                        product_id, variant_id, location_id, batch_id,
                        movement_type, quantity, unit_cost,
                        reference_type, reference_id, reason, operator_id
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    RETURNING id
                    """,
                    product_id,
                    variant_id,
                    location_id,
                    batch_id,
                    movement_type.value,
                    quantity,
                    unit_cost,
                    reference_type,
                    reference_id,
                    reason,
                    operator_id,
                )

        logger.info(
            "received %d units of %s (type=%s, ref=%s)",
            quantity,
            product_id,
            movement_type.value,
            reference_id,
        )
        return str(movement_id)

    # ── 报损 (stock loss) ────────────────────────────────────────────

    async def _ensure_loss_schema(self) -> None:
        """报损台账表 (首次使用时建)。DDL 不含字符串内分号。"""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_loss_record (
                    id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    variant_id TEXT,
                    location_id TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    cost_price_cents INTEGER,
                    loss_value_cents INTEGER,
                    note TEXT,
                    operator_id TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_stock_loss_created "
                "ON stock_loss_record (created_at DESC)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_stock_loss_product "
                "ON stock_loss_record (product_id, created_at DESC)"
            )

    async def record_loss(
        self,
        *,
        batch_id: str,
        quantity: int,
        category: str,
        note: str | None = None,
        operator_id: str | None = None,
    ) -> dict[str, Any]:
        """报损出库: 扣减批次可用库存, 写 damage 流水 + 报损台账。

        只扣未被预留的部分 (stock_qty - reserved_qty); 报损价值按批次
        成本价 cost_price_cents 快照计算, 成本缺失时 loss_value 为 None
        (台账里可区分"未计价"与"零损耗")。
        """
        if quantity <= 0:
            raise ValueError("loss quantity must be positive")
        if category not in LOSS_CATEGORIES:
            raise ValueError(f"unknown loss category: {category}")
        await self._ensure_loss_schema()
        loss_id = str(uuid.uuid4())
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                batch = await conn.fetchrow(
                    """
                    SELECT b.id, b.variant_id, b.location_id, b.stock_qty,
                           b.reserved_qty, b.status, b.cost_price_cents,
                           pv.product_id
                    FROM inventory_batch b
                    JOIN product_variant pv ON pv.id = b.variant_id
                    WHERE b.id = $1 AND b.deleted_at IS NULL
                    FOR UPDATE OF b
                    """,
                    batch_id,
                )
                if batch is None:
                    raise InventoryBatchNotFoundError(batch_id)
                if batch["status"] != "active":
                    raise InventoryBatchNotFoundError(batch_id, "not active")
                product_id = str(batch["product_id"])
                variant_id = (
                    str(batch["variant_id"]) if batch["variant_id"] else None
                )
                location_id = str(batch["location_id"])
                available = int(batch["stock_qty"]) - int(batch["reserved_qty"])
                if quantity > available:
                    raise InsufficientStockError(
                        product_id, variant_id, quantity, available
                    )
                updated = await conn.fetchrow(
                    """
                    UPDATE inventory_batch
                    SET stock_qty = stock_qty - $1, updated_at = NOW()
                    WHERE id = $2 AND status = 'active'
                      AND (stock_qty - reserved_qty) >= $1
                    RETURNING id
                    """,
                    quantity,
                    batch_id,
                )
                if updated is None:
                    raise InsufficientStockError(
                        product_id, variant_id, quantity, available
                    )
                cost_raw = batch["cost_price_cents"]
                cost_cents = int(cost_raw) if cost_raw is not None else None
                loss_value = (
                    cost_cents * quantity if cost_cents is not None else None
                )
                await conn.execute(
                    """
                    INSERT INTO stock_loss_record (
                        id, batch_id, product_id, variant_id, location_id,
                        quantity, category, cost_price_cents, loss_value_cents,
                        note, operator_id
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    """,
                    loss_id,
                    str(batch["id"]),
                    product_id,
                    variant_id,
                    location_id,
                    quantity,
                    category,
                    cost_cents,
                    loss_value,
                    note,
                    operator_id,
                )
                await conn.execute(
                    """
                    INSERT INTO stock_movement (
                        product_id, variant_id, location_id, batch_id,
                        movement_type, quantity, unit_cost,
                        reference_type, reference_id, reason, operator_id
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                    """,
                    product_id,
                    variant_id,
                    location_id,
                    str(batch["id"]),
                    StockMovementType.DAMAGE.value,
                    quantity,
                    (Decimal(cost_cents) / 100)
                    if cost_cents is not None
                    else None,
                    "stock_loss",
                    loss_id,
                    note,
                    operator_id,
                )
                record = await conn.fetchrow(
                    "SELECT * FROM stock_loss_record WHERE id = $1", loss_id
                )
        logger.info(
            "stock loss %s: batch=%s qty=%d category=%s value_cents=%s",
            loss_id,
            batch_id,
            quantity,
            category,
            loss_value,
        )
        return dict(record)

    async def list_losses(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        category: str | None = None,
        product_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """报损台账: 明细 (含商品名/SKU) + 同口径汇总。"""
        await self._ensure_loss_schema()
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            params.append(date_from)
            clauses.append(f"l.created_at >= ${len(params)}::date")
        if date_to:
            params.append(date_to)
            clauses.append(
                f"l.created_at < (${len(params)}::date + INTERVAL '1 day')"
            )
        if category:
            params.append(category)
            clauses.append(f"l.category = ${len(params)}")
        if product_id:
            params.append(product_id)
            clauses.append(f"l.product_id = ${len(params)}")
        where = " AND ".join(clauses) if clauses else "TRUE"
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT l.*, p.title AS product_title, pv.sku_code,
                       b.batch_no
                FROM stock_loss_record l
                LEFT JOIN product p ON p.id::text = l.product_id
                LEFT JOIN product_variant pv ON pv.id::text = l.variant_id
                LEFT JOIN inventory_batch b ON b.id::text = l.batch_id
                WHERE {where}
                ORDER BY l.created_at DESC
                LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
                """,
                *params,
                limit,
                offset,
            )
            summary = await conn.fetchrow(
                f"""
                SELECT COUNT(*) AS record_count,
                       COALESCE(SUM(quantity), 0) AS total_qty,
                       COALESCE(SUM(loss_value_cents), 0) AS total_value_cents,
                       COUNT(loss_value_cents) AS valued_count
                FROM stock_loss_record l
                WHERE {where}
                """,
                *params,
            )
        return {
            "items": [dict(r) for r in rows],
            "summary": {
                "record_count": int(summary["record_count"]),
                "total_qty": int(summary["total_qty"]),
                "total_value_cents": int(summary["total_value_cents"]),
                "valued_count": int(summary["valued_count"]),
            },
        }


    # ── 盘点 (stocktake) ─────────────────────────────────────────

    async def _ensure_stocktake_schema(self) -> None:
        """盘点单/盘点行表 (首次使用时建)。DDL 不含字符串内分号。"""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stocktake_session (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'draft',
                    note TEXT,
                    operator_id TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    confirmed_at TIMESTAMPTZ,
                    confirmed_by TEXT
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stocktake_count (
                    session_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    variant_id TEXT,
                    location_id TEXT NOT NULL,
                    book_qty INTEGER NOT NULL,
                    reserved_qty INTEGER NOT NULL DEFAULT 0,
                    cost_price_cents INTEGER,
                    counted_qty INTEGER,
                    PRIMARY KEY (session_id, batch_id)
                )
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_stocktake_session_created "
                "ON stocktake_session (created_at DESC)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_stocktake_count_session "
                "ON stocktake_count (session_id)"
            )

    async def create_stocktake(
        self,
        *,
        operator_id: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """新建盘点单: 快照全部 active 批次的账面数/预留数/成本价。

        快照后批次库存再变动不影响本单账面口径; 确认时以快照账面数
        与实盘数之差调整批次现库存 (见 confirm_stocktake)。
        """
        await self._ensure_stocktake_schema()
        session_id = str(uuid.uuid4())
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO stocktake_session (id, status, note, operator_id)
                    VALUES ($1, 'draft', $2, $3)
                    """,
                    session_id,
                    note,
                    operator_id,
                )
                batches = await conn.fetch(
                    """
                    SELECT b.id, b.variant_id, b.location_id, b.stock_qty,
                           b.reserved_qty, b.cost_price_cents, pv.product_id
                    FROM inventory_batch b
                    JOIN product_variant pv ON pv.id = b.variant_id
                    WHERE b.status = 'active' AND b.deleted_at IS NULL
                    ORDER BY b.created_at ASC, b.id ASC
                    """
                )
                for b in batches:
                    await conn.execute(
                        """
                        INSERT INTO stocktake_count (
                            session_id, batch_id, product_id, variant_id,
                            location_id, book_qty, reserved_qty,
                            cost_price_cents, counted_qty
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NULL)
                        """,
                        session_id,
                        str(b["id"]),
                        str(b["product_id"]),
                        str(b["variant_id"]) if b["variant_id"] else None,
                        str(b["location_id"]),
                        int(b["stock_qty"]),
                        int(b["reserved_qty"]),
                        int(b["cost_price_cents"])
                        if b["cost_price_cents"] is not None
                        else None,
                    )
                session = await conn.fetchrow(
                    "SELECT * FROM stocktake_session WHERE id = $1", session_id
                )
        logger.info(
            "stocktake %s created: %d batches snapshotted",
            session_id,
            len(batches),
        )
        result = dict(session)
        result["line_count"] = len(batches)
        result["counted_count"] = 0
        return result

    async def set_counts(
        self,
        session_id: str,
        counts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """录入/修改实盘数 (仅 draft)。数量校验先于触库。

        只更新属于该盘点单的行; 不在本单内的 batch_id 静默跳过
        (UPDATE 命中 0 行), 避免跨单串改。
        """
        for item in counts:
            qty = item.get("counted_qty")
            if qty is None or int(qty) < 0:
                raise ValueError("counted_qty must be >= 0")
        await self._ensure_stocktake_schema()
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                session = await conn.fetchrow(
                    "SELECT * FROM stocktake_session WHERE id = $1 FOR UPDATE",
                    session_id,
                )
                if session is None:
                    raise StocktakeNotFoundError(session_id)
                if session["status"] != "draft":
                    raise StocktakeConflictError(
                        f"stocktake {session_id} is {session['status']}, "
                        "counts are read-only"
                    )
                for item in counts:
                    await conn.execute(
                        """
                        UPDATE stocktake_count
                        SET counted_qty = $1
                        WHERE session_id = $2 AND batch_id = $3
                        """,
                        int(item["counted_qty"]),
                        session_id,
                        str(item["batch_id"]),
                    )
        return await self.get_stocktake(session_id)

    async def get_stocktake(self, session_id: str) -> dict[str, Any]:
        """盘点单详情: 明细行 (含商品名/SKU/批次号) 带差异与汇总。

        variance = counted_qty - book_qty (未盘为 None);
        variance_value_cents = variance * 成本快照 (成本缺失为 None)。
        """
        await self._ensure_stocktake_schema()
        async with self._pool.acquire() as conn:
            session = await conn.fetchrow(
                "SELECT * FROM stocktake_session WHERE id = $1", session_id
            )
            if session is None:
                raise StocktakeNotFoundError(session_id)
            rows = await conn.fetch(
                """
                SELECT c.*, p.title AS product_title, pv.sku_code,
                       b.batch_no
                FROM stocktake_count c
                LEFT JOIN product p ON p.id::text = c.product_id
                LEFT JOIN product_variant pv ON pv.id::text = c.variant_id
                LEFT JOIN inventory_batch b ON b.id::text = c.batch_id
                WHERE c.session_id = $1
                ORDER BY p.title NULLS LAST, c.batch_id
                """,
                session_id,
            )
        items: list[dict[str, Any]] = []
        counted_count = 0
        total_variance_qty = 0
        total_variance_value_cents = 0
        valued_count = 0
        for r in rows:
            item = dict(r)
            counted = item["counted_qty"]
            if counted is None:
                item["variance"] = None
                item["variance_value_cents"] = None
            else:
                counted_count += 1
                variance = int(counted) - int(item["book_qty"])
                item["variance"] = variance
                total_variance_qty += variance
                cost = item["cost_price_cents"]
                if cost is None:
                    item["variance_value_cents"] = None
                else:
                    value = variance * int(cost)
                    item["variance_value_cents"] = value
                    total_variance_value_cents += value
                    valued_count += 1
            items.append(item)
        result = dict(session)
        result["items"] = items
        result["summary"] = {
            "line_count": len(items),
            "counted_count": counted_count,
            "total_variance_qty": total_variance_qty,
            "total_variance_value_cents": total_variance_value_cents,
            "valued_count": valued_count,
        }
        return result

    async def list_stocktakes(
        self, *, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        """盘点单列表 (创建时间倒序, 带行数/已盘数)。"""
        await self._ensure_stocktake_schema()
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT s.*,
                       COUNT(c.batch_id) AS line_count,
                       COUNT(c.counted_qty) AS counted_count
                FROM stocktake_session s
                LEFT JOIN stocktake_count c ON c.session_id = s.id
                GROUP BY s.id
                ORDER BY s.created_at DESC
                LIMIT $1 OFFSET $2
                """,
                limit,
                offset,
            )
        return {"items": [dict(r) for r in rows]}

    async def confirm_stocktake(
        self,
        session_id: str,
        *,
        operator_id: str | None = None,
    ) -> dict[str, Any]:
        """确认盘点: 按实盘数调整批次库存并写 adjustment 流水 (单事务)。

        盘盈写 adjustment_up、盘亏写 adjustment_down, 数量取差值绝对值,
        unit_cost 取建单时的成本快照。调整后库存不得低于已预留数
        (reserved_qty) 且不得为负; 任一行守卫失败 (UPDATE 命中 0 行)
        整单回滚。未盘行与无差异行跳过不调整。
        """
        await self._ensure_stocktake_schema()
        adjusted = 0
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                session = await conn.fetchrow(
                    "SELECT * FROM stocktake_session WHERE id = $1 FOR UPDATE",
                    session_id,
                )
                if session is None:
                    raise StocktakeNotFoundError(session_id)
                if session["status"] != "draft":
                    raise StocktakeConflictError(
                        f"stocktake {session_id} is {session['status']}, "
                        "cannot confirm"
                    )
                rows = await conn.fetch(
                    """
                    SELECT * FROM stocktake_count
                    WHERE session_id = $1 AND counted_qty IS NOT NULL
                    ORDER BY batch_id
                    """,
                    session_id,
                )
                for row in rows:
                    if row["counted_qty"] is None:
                        continue
                    delta = int(row["counted_qty"]) - int(row["book_qty"])
                    if delta == 0:
                        continue
                    batch_id = str(row["batch_id"])
                    updated = await conn.fetchrow(
                        """
                        UPDATE inventory_batch
                        SET stock_qty = stock_qty + $1, updated_at = NOW()
                        WHERE id = $2
                          AND stock_qty + $1 >= reserved_qty
                          AND stock_qty + $1 >= 0
                        RETURNING id
                        """,
                        delta,
                        batch_id,
                    )
                    if updated is None:
                        raise StocktakeConflictError(
                            f"stocktake {session_id} aborted: adjusting batch "
                            f"{batch_id} by {delta} would breach the "
                            "reserved/negative stock guard"
                        )
                    cost_cents = (
                        int(row["cost_price_cents"])
                        if row["cost_price_cents"] is not None
                        else None
                    )
                    await conn.execute(
                        """
                        INSERT INTO stock_movement (
                            product_id, variant_id, location_id, batch_id,
                            movement_type, quantity, unit_cost,
                            reference_type, reference_id, reason, operator_id
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                        """,
                        str(row["product_id"]),
                        str(row["variant_id"]) if row["variant_id"] else None,
                        str(row["location_id"]),
                        batch_id,
                        (
                            StockMovementType.ADJUSTMENT_UP
                            if delta > 0
                            else StockMovementType.ADJUSTMENT_DOWN
                        ).value,
                        abs(delta),
                        (Decimal(cost_cents) / 100)
                        if cost_cents is not None
                        else None,
                        "stocktake",
                        session_id,
                        session["note"],
                        operator_id,
                    )
                    adjusted += 1
                await conn.execute(
                    """
                    UPDATE stocktake_session
                    SET status = 'confirmed', confirmed_at = NOW(),
                        confirmed_by = $1
                    WHERE id = $2
                    """,
                    operator_id,
                    session_id,
                )
        logger.info(
            "stocktake %s confirmed: %d lines adjusted", session_id, adjusted
        )
        return await self.get_stocktake(session_id)

    async def cancel_stocktake(self, session_id: str) -> dict[str, Any]:
        """取消盘点单 (仅 draft; 已确认单据不可取消)。"""
        await self._ensure_stocktake_schema()
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                session = await conn.fetchrow(
                    "SELECT * FROM stocktake_session WHERE id = $1 FOR UPDATE",
                    session_id,
                )
                if session is None:
                    raise StocktakeNotFoundError(session_id)
                if session["status"] != "draft":
                    raise StocktakeConflictError(
                        f"stocktake {session_id} is {session['status']}, "
                        "cannot cancel"
                    )
                await conn.execute(
                    "UPDATE stocktake_session "
                    "SET status = 'cancelled' WHERE id = $1",
                    session_id,
                )
        logger.info("stocktake %s cancelled", session_id)
        return await self.get_stocktake(session_id)

    # ── 安全库存预警 ─────────────────────────────────────────────

    async def _check_safety_stock(
        self,
        product_id: str,
        variant_id: str | None,
        location_id: str,
        event_engine: Any | None = None,
    ) -> list[StockAlert] | None:
        """检查安全库存 (内部调用, 出入库后触发)。

        如果 available <= threshold，派发 safety_stock_alert 事件；
        派发失败会记录指标并抛出异常，不静默吞掉。
        """
        available = await self.get_available_stock(product_id, location_id, variant_id)

        # 查询安全库存阈值 (默认 10)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT safety_threshold FROM product_safety_stock
                WHERE product_id = $1
                  AND variant_id IS NOT DISTINCT FROM $2
                  AND location_id = $3
                """,
                product_id,
                variant_id,
                location_id,
            )

        threshold = row["safety_threshold"] if row else 10

        if available <= threshold:
            alert_type = "critical" if available <= 0 else "warning"
            alert = StockAlert(
                product_id=product_id,
                variant_id=variant_id,
                location_id=location_id,
                safety_threshold=threshold,
                current_available=available,
                alert_type=alert_type,
            )
            logger.warning(
                "safety stock alert: %s available=%d threshold=%d (%s)",
                product_id,
                available,
                threshold,
                alert_type,
            )

            # 派发事件：失败会记日志并计入 event_dispatch_failures_total，不中断主流程
            await fire_event(
                event_engine,
                "safety_stock_alert",
                {
                    "product_id": product_id,
                    "variant_id": variant_id,
                    "location_id": location_id,
                    "safety_threshold": threshold,
                    "current_available": available,
                    "alert_type": alert_type,
                },
            )
            return [alert]
        return None

    async def check_all_safety_stock(self) -> list[StockAlert]:
        """检查所有商品的安全库存状态。"""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT pv.product_id, ib.variant_id, ib.location_id,
                       COALESCE(pss.safety_threshold, 10) as threshold,
                       SUM(ib.stock_qty - ib.reserved_qty) as available
                FROM inventory_batch ib
                JOIN product_variant pv ON pv.id = ib.variant_id
                LEFT JOIN product_safety_stock pss
                    ON pss.product_id = pv.product_id::text
                    AND pss.variant_id IS NOT DISTINCT FROM ib.variant_id::text
                    AND pss.location_id = ib.location_id
                WHERE ib.stock_qty > 0
                GROUP BY pv.product_id, ib.variant_id, ib.location_id, pss.safety_threshold
                HAVING SUM(ib.stock_qty - ib.reserved_qty) <= COALESCE(pss.safety_threshold, 10)
                """
            )

        return [
            StockAlert(
                product_id=str(r["product_id"]),
                variant_id=(str(r["variant_id"]) if r["variant_id"] else None),
                location_id=str(r["location_id"]),
                safety_threshold=r["threshold"],
                current_available=r["available"],
                alert_type="critical" if r["available"] <= 0 else "warning",
            )
            for r in rows
        ]

    # ── 库存变动历史 ─────────────────────────────────────────────

    async def get_movement_history(
        self,
        product_id: str,
        location_id: str | None = None,
        variant_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """查询库存变动历史。"""
        conditions = ["product_id = $1"]
        params: list[Any] = [product_id]
        param_idx = 2

        if location_id:
            conditions.append(f"location_id = ${param_idx}")
            params.append(location_id)
            param_idx += 1

        if variant_id is not None:
            conditions.append(
                f"(variant_id = ${param_idx}::text OR "
                f"(variant_id IS NULL AND ${param_idx}::text IS NULL))"
            )
            params.append(variant_id)
            param_idx += 1

        where = " AND ".join(conditions)

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""
                SELECT id, product_id, variant_id, location_id, batch_id,
                       movement_type, quantity, unit_cost,
                       reference_type, reference_id, reason, operator_id, created_at
                FROM stock_movement
                WHERE {where}
                ORDER BY created_at DESC
                LIMIT ${param_idx} OFFSET ${param_idx + 1}
                """,
                *params,
                limit,
                offset,
            )

        return [dict(r) for r in rows]

    # ── 安全库存配置 ─────────────────────────────────────────────

    async def set_safety_threshold(
        self,
        product_id: str,
        location_id: str,
        threshold: int,
        variant_id: str | None = None,
        alert_email: str | None = None,
    ) -> None:
        """设置商品的安全库存阈值。"""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                    INSERT INTO product_safety_stock
                        (product_id, variant_id, location_id, safety_threshold, alert_email)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (product_id, variant_id, location_id)
                DO UPDATE SET safety_threshold = EXCLUDED.safety_threshold,
                              alert_email = EXCLUDED.alert_email,
                              updated_at = NOW()
                """,
                product_id,
                variant_id,
                location_id,
                threshold,
                alert_email,
            )
