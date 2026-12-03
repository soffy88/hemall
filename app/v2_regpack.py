"""小宋菜园 v3 可选注册礼包（C6，2026-12-03）：200 元一份，每人限购 1 份。

内容：价值 200 元大米一包（到店领取，本模块记待领取状态）+ 200 元
购物券（满 29 可用、30 天有效，复用购物券余额/账本）。售卖走柜台
记账式：员工端接口收款登记（cash/wechat/alipay，系统不核验到账，
与线下会员结算同口径），售出即发券 + 生成大米待领取记录。
"""

from __future__ import annotations

from typing import Any

from app.v2_rewards import _accrue_shopping_voucher

REGPACK_PRICE_CENTS = 20000  # 礼包售价 200 元
REGPACK_VOUCHER_CENTS = 20000  # 礼包购物券 200 元
REGPACK_VOUCHER_VALIDITY_DAYS = 30  # 礼包购物券有效期 30 天（v3 G4）
PAYMENT_METHODS = ("cash", "wechat", "alipay")

V2_REG_PACK_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS registration_pack (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        customer_id UUID NOT NULL UNIQUE REFERENCES "customer"(id),
        price_cents INTEGER NOT NULL DEFAULT 20000,
        payment_method TEXT NOT NULL DEFAULT '',
        rice_status TEXT NOT NULL DEFAULT 'pending',
        claimed_at TIMESTAMPTZ,
        operator TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
)


async def ensure_v2_regpack_schema(pool: Any) -> None:
    async with pool.acquire() as conn:
        for stmt in V2_REG_PACK_DDL:
            await conn.execute(stmt)


async def _ensure_on_conn(conn: Any) -> None:
    for stmt in V2_REG_PACK_DDL:
        await conn.execute(stmt)


def _pack_out(row: Any) -> dict[str, Any]:
    return {
        "purchased": True,
        "pack_id": str(row["id"]),
        "customer_id": str(row["customer_id"]),
        "price_cents": int(row["price_cents"]),
        "payment_method": row["payment_method"],
        "rice_status": row["rice_status"],
        "claimed_at": row["claimed_at"].isoformat() if row["claimed_at"] else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def sell_regpack(
    pool: Any,
    *,
    customer_id: str,
    payment_method: str,
    operator: str = "",
) -> dict[str, Any]:
    """柜台售卖一份注册礼包：记账收款 → 发 200 元购物券 → 大米待领取。

    每人限购 1 份：registration_pack.customer_id UNIQUE 守卫，已购再买
    抛 ValueError（路由层转 409）。发券幂等键 regpack:<customer_id>，
    与购买记录同一事务，要么全成要么全回滚。
    """

    if payment_method not in PAYMENT_METHODS:
        raise ValueError(f"invalid payment_method: {payment_method}")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _ensure_on_conn(conn)
            row = await conn.fetchrow(
                "INSERT INTO registration_pack (customer_id, price_cents, "
                "payment_method, operator) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (customer_id) DO NOTHING "
                "RETURNING id, customer_id, price_cents, payment_method, "
                "rice_status, claimed_at, created_at",
                customer_id,
                REGPACK_PRICE_CENTS,
                payment_method,
                operator,
            )
            if row is None:
                raise ValueError("registration pack already purchased")
            accrued = await _accrue_shopping_voucher(
                conn,
                customer_id=customer_id,
                order_id=None,
                amount_cents=REGPACK_VOUCHER_CENTS,
                base_cents=REGPACK_PRICE_CENTS,
                idempotency_key=f"regpack:{customer_id}",
                validity_days=REGPACK_VOUCHER_VALIDITY_DAYS,
                metadata={"source": "registration_pack"},
            )
            if not accrued:
                raise RuntimeError("regpack voucher accrual conflict")
            out = _pack_out(row)
            out["voucher_cents"] = REGPACK_VOUCHER_CENTS
            return out


async def claim_regpack_rice(
    pool: Any, *, customer_id: str, operator: str = ""
) -> dict[str, Any]:
    """大米领取核销：pending → claimed 并记时间；未购/已领抛 ValueError。"""

    async with pool.acquire() as conn:
        async with conn.transaction():
            await _ensure_on_conn(conn)
            row = await conn.fetchrow(
                "UPDATE registration_pack SET rice_status = 'claimed', "
                "claimed_at = NOW(), operator = $2, updated_at = NOW() "
                "WHERE customer_id = $1 AND rice_status = 'pending' "
                "RETURNING id, customer_id, price_cents, payment_method, "
                "rice_status, claimed_at, created_at",
                customer_id,
                operator,
            )
            if row is None:
                existing = await conn.fetchval(
                    "SELECT rice_status FROM registration_pack WHERE customer_id = $1",
                    customer_id,
                )
                if existing is None:
                    raise ValueError("registration pack not purchased")
                raise ValueError("rice already claimed")
            return _pack_out(row)


async def regpack_status(pool: Any, customer_id: str) -> dict[str, Any]:
    """顾客/员工共用查询：是否已购、大米领取状态。"""

    async with pool.acquire() as conn:
        await _ensure_on_conn(conn)
        row = await conn.fetchrow(
            "SELECT id, customer_id, price_cents, payment_method, rice_status, "
            "claimed_at, created_at FROM registration_pack WHERE customer_id = $1",
            customer_id,
        )
    if row is None:
        return {"purchased": False, "customer_id": customer_id, "rice_status": None}
    return _pack_out(row)
