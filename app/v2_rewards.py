"""小宋菜园规则 v2 奖励地基：毛利率分档 + 代金券独立账本。

规则依据：《小宋菜园规则定版 v2》（2026-11-30 用户拍板，以 v2 为准）。
本模块只含 v2 新增地基，不改 app/cangzhu.py 的仓主试点逻辑；
后续切片（结算接线）在本模块基础上接入 checkout。

口径：
- 返券按商品档案毛利率分档：<5% 返 0；5%–不足 10% 返 1%；
  10%–不足 15% 返 3%；≥15% 返 8%。无进价（cost 为 None）不返。
- 代金券（cash voucher）是园主推广收益：1 元抵 1 元、无使用门槛、
  每笔发放 12 个月有效。独立账本 cash_voucher_ledger、独立余额列
  customer.cash_voucher_balance_cents，绝不复用购物券的
  voucher_ledger / voucher_balance_cents，也不复用 system_balance。
- 账本 append-only，幂等键唯一，重复记账不重复入账；余额可为负
  （退款冲回超过余额时，与仓主试点口径一致，下期先填负）。
"""

from __future__ import annotations

import json as _json
import logging
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

logger = logging.getLogger("hemall.v2_rewards")

# ── 规则常量（v2 定版；改动须经用户拍板）────────────────────────────
TIER_RATES: tuple[tuple[Decimal, Decimal], ...] = (
    # (毛利率下限, 返券比例)，自高向低匹配
    (Decimal("0.15"), Decimal("0.08")),
    (Decimal("0.10"), Decimal("0.03")),
    (Decimal("0.05"), Decimal("0.01")),
)
CASH_VOUCHER_VALIDITY_DAYS = 365  # 代金券每笔发放有效期 12 个月


# ── 纯计算（无 DB，可单元测试）─────────────────────────────────────


def _round_cents(amount: Decimal) -> int:
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def margin_rate(price_cents: int, cost_cents: int | None) -> Decimal | None:
    """档案毛利率 =（标价 − 进价）÷ 标价；无进价或标价非正返回 None。"""

    if cost_cents is None or price_cents <= 0:
        return None
    return (Decimal(price_cents) - Decimal(cost_cents)) / Decimal(price_cents)


def tier_rate(margin: Decimal | None) -> Decimal:
    """毛利率 → 返券档位比例。None（无毛利数据）返 0。"""

    if margin is None:
        return Decimal("0")
    for floor, rate in TIER_RATES:
        if margin >= floor:
            return rate
    return Decimal("0")


def line_reward_cents(line_net_cents: int, price_cents: int, cost_cents: int | None) -> int:
    """单个商品行的返券额（分）：行实付净额 × 该商品毛利档位比例。"""

    if line_net_cents <= 0:
        return 0
    rate = tier_rate(margin_rate(price_cents, cost_cents))
    if rate == 0:
        return 0
    return _round_cents(Decimal(line_net_cents) * rate)


# ── DDL ─────────────────────────────────────────────────────────────

V2_DDL = """
ALTER TABLE product ADD COLUMN IF NOT EXISTS cost_price_cents INT
    CHECK (cost_price_cents IS NULL OR cost_price_cents >= 0);
ALTER TABLE "customer" ADD COLUMN IF NOT EXISTS cash_voucher_balance_cents
    INT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS cash_voucher_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('accrual', 'reversal', 'redemption')),
    status TEXT NOT NULL CHECK (status IN ('held', 'posted', 'released', 'frozen', 'void')),
    order_id UUID,
    ref_id TEXT,
    amount_cents INT NOT NULL CHECK (amount_cents <> 0),
    base_cents INT,
    balance_after_cents INT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_cash_voucher_ledger_customer
    ON cash_voucher_ledger(customer_id, created_at);
CREATE INDEX IF NOT EXISTS idx_cash_voucher_ledger_order
    ON cash_voucher_ledger(order_id, kind);
"""


async def ensure_v2_schema(pool: Any) -> None:
    """幂等创建 v2 地基所需表、列、索引。"""

    async with pool.acquire() as conn:
        await conn.execute(V2_DDL)


# ── 代金券账本 ──────────────────────────────────────────────────────


async def get_cash_voucher_balance(conn: Any, customer_id: str) -> int:
    row = await conn.fetchrow(
        'SELECT cash_voucher_balance_cents FROM "customer" WHERE id = $1', customer_id
    )
    if row is None:
        raise ValueError(f"customer not found: {customer_id}")
    return int(row["cash_voucher_balance_cents"] or 0)


async def _insert_cash_ledger_row(
    conn: Any,
    *,
    customer_id: str,
    kind: str,
    status: str,
    amount_cents: int,
    order_id: str | None,
    ref_id: str | None,
    base_cents: int | None,
    idempotency_key: str,
    balance_after_cents: int,
    expires_at: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """插入代金券账本行；幂等键冲突时返回 False（已记过，不重复记）。"""

    row = await conn.fetchrow(
        """
        INSERT INTO cash_voucher_ledger
            (customer_id, kind, status, order_id, ref_id, amount_cents,
             base_cents, balance_after_cents, idempotency_key, expires_at, metadata)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb)
        ON CONFLICT (idempotency_key) DO NOTHING
        RETURNING id
        """,
        customer_id,
        kind,
        status,
        order_id,
        ref_id,
        amount_cents,
        base_cents,
        balance_after_cents,
        idempotency_key,
        expires_at,
        _json.dumps(metadata or {}, ensure_ascii=False),
    )
    return row is not None


async def _apply_cash_voucher_delta(
    conn: Any,
    *,
    customer_id: str,
    kind: str,
    amount_cents: int,
    order_id: str | None,
    base_cents: int | None,
    idempotency_key: str,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    """记账并同事务维护余额缓存。调用方须在事务内调用（顾客行锁在此获取）。"""

    row = await conn.fetchrow(
        'SELECT cash_voucher_balance_cents FROM "customer" WHERE id = $1 FOR UPDATE',
        customer_id,
    )
    if row is None:
        raise ValueError(f"customer not found: {customer_id}")
    balance = int(row["cash_voucher_balance_cents"] or 0)
    new_balance = balance + amount_cents
    inserted = await _insert_cash_ledger_row(
        conn,
        customer_id=customer_id,
        kind=kind,
        status="posted",
        amount_cents=amount_cents,
        order_id=order_id,
        ref_id=None,
        base_cents=base_cents,
        idempotency_key=idempotency_key,
        balance_after_cents=new_balance,
        expires_at=expires_at,
    )
    if not inserted:
        return {"recorded": False, "balance_cents": balance}
    await conn.execute(
        'UPDATE "customer" SET cash_voucher_balance_cents = $1 WHERE id = $2',
        new_balance,
        customer_id,
    )
    return {"recorded": True, "balance_cents": new_balance}


async def accrue_cash_voucher(
    conn: Any,
    *,
    customer_id: str,
    order_id: str | None,
    amount_cents: int,
    base_cents: int | None,
    idempotency_key: str,
) -> dict[str, Any]:
    """代金券入账（园主推广收益）：status=posted，有效期 12 个月。"""

    if amount_cents <= 0:
        return {"recorded": False, "balance_cents": await get_cash_voucher_balance(conn, customer_id)}
    expires_at = datetime.now(timezone.utc) + timedelta(days=CASH_VOUCHER_VALIDITY_DAYS)
    return await _apply_cash_voucher_delta(
        conn,
        customer_id=customer_id,
        kind="accrual",
        amount_cents=amount_cents,
        order_id=order_id,
        base_cents=base_cents,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )


async def reverse_cash_voucher(
    conn: Any,
    *,
    customer_id: str,
    order_id: str | None,
    amount_cents: int,
    idempotency_key: str,
) -> dict[str, Any]:
    """代金券冲回（退款）：amount_cents 传正数，内部按负向记账；余额可为负。"""

    if amount_cents <= 0:
        return {"recorded": False, "balance_cents": await get_cash_voucher_balance(conn, customer_id)}
    return await _apply_cash_voucher_delta(
        conn,
        customer_id=customer_id,
        kind="reversal",
        amount_cents=-amount_cents,
        order_id=order_id,
        base_cents=None,
        idempotency_key=idempotency_key,
    )
