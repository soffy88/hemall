"""小宋菜园 v2 注册三重礼与裂变券（S7）。

v2 定版（2026-11-30）：注册三重礼 = 购物券（注册自动到账，v3 C5 起 20 元，
v4 起拆为 4 张 5 元券）+
鸡蛋 6 枚/青菜 1 把二选一（注册即可领、一人一次、到店核销）+
抽奖 1 次（P1，本模块不含）。裂变券（M5 转正）：老会员邀请的新客
完成首单后，双方各得 3 元购物券（满 29 可用、随购物券通用规则），
首单退款按比例回收。
"""

from __future__ import annotations

from typing import Any

from app.v2_rewards import _accrue_shopping_voucher

SIGNUP_GIFT_VOUCHER_CENTS = 2000  # 注册礼购物券总额 20 元（v3 C5，2026-12-03 由 5 元提额）
SIGNUP_GIFT_VOUCHER_COUNT = 4  # v4（2026-12-04）：注册礼拆为 4 张发放
SIGNUP_GIFT_VOUCHER_EACH_CENTS = 500  # 每张 5 元（满 29 元可用、7 天有效，随购物券通用规则）
FISSION_GIFT_CENTS = 300  # 裂变券 3 元/人
GIFT_VOUCHER_VALIDITY_DAYS = 7  # 注册礼/裂变购物券有效期 7 天（v2 定版）

V2_GIFT_DDL: tuple[str, ...] = (
    """
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'invite_gift_claim'
                     AND column_name = 'order_id' AND is_nullable = 'NO') THEN
            ALTER TABLE invite_gift_claim ALTER COLUMN order_id DROP NOT NULL;
        END IF;
    END $$
    """,
    """
    CREATE TABLE IF NOT EXISTS fission_gift (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        invitee_id UUID NOT NULL UNIQUE REFERENCES "customer"(id),
        inviter_id UUID NOT NULL REFERENCES "customer"(id),
        order_id UUID NOT NULL,
        amount_cents INTEGER NOT NULL DEFAULT 300,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
)


async def ensure_v2_gift_schema(conn: Any) -> None:
    for stmt in V2_GIFT_DDL:
        await conn.execute(stmt)


async def issue_signup_gift_voucher(conn: Any, customer_id: str) -> bool:
    """注册事务内调用：自动发注册礼购物券（幂等，一人一次）。

    v4（2026-12-04）：20 元拆为 4 张 5 元券逐张入账（独立账本行、
    独立幂等键 :1..:4），每张满 29 元可用、7 天有效（购物券通用
    规则）。任一张为本次新发即返回 True；四张都已存在返回 False。
    """

    issued_any = False
    for idx in range(1, SIGNUP_GIFT_VOUCHER_COUNT + 1):
        issued = await _accrue_shopping_voucher(
            conn,
            customer_id=customer_id,
            order_id=None,
            amount_cents=SIGNUP_GIFT_VOUCHER_EACH_CENTS,
            base_cents=0,
            idempotency_key=f"v2gift:signup:{customer_id}:{idx}",
            validity_days=GIFT_VOUCHER_VALIDITY_DAYS,
            metadata={"source": "signup_gift", "split_index": idx},
        )
        issued_any = issued_any or issued
    return issued_any


async def signup_gift_status(pool: Any, customer_id: str) -> dict[str, Any]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, gift_kind, status, created_at FROM invite_gift_claim "
            "WHERE customer_id = $1",
            customer_id,
        )
        voucher = await conn.fetchval(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM voucher_ledger "
            "WHERE idempotency_key = $1 OR idempotency_key LIKE $2",
            f"v2gift:signup:{customer_id}",
            f"v2gift:signup:{customer_id}:%",
        )
    return {
        "voucher_cents": int(voucher or 0),
        "gift_claim": dict(row) if row else None,
        "gift_eligible": row is None,
    }


async def claim_signup_gift(pool: Any, customer_id: str, gift_kind: str) -> dict[str, Any]:
    """注册礼实物领取（鸡蛋/青菜二选一）：注册即可领，一人一次。

    复用试点 invite_gift_claim 表（customer_id UNIQUE 守卫）；与试点
    邀请礼（首单满额）共用同一张领取表，保证一人总共只能领一次实物礼。
    """

    if gift_kind not in ("egg", "vegetable"):
        raise ValueError("gift_kind must be 'egg' or 'vegetable'")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_v2_gift_schema(conn)
            existing = await conn.fetchval(
                "SELECT id FROM invite_gift_claim WHERE customer_id = $1", customer_id
            )
            if existing is not None:
                raise ValueError("signup gift already claimed")
            row = await conn.fetchrow(
                "INSERT INTO invite_gift_claim (customer_id, order_id, gift_kind, cost_cap_cents) "
                "VALUES ($1, NULL, $2, 800) RETURNING id, status",
                customer_id,
                gift_kind,
            )
    return {"claim_id": str(row["id"]), "status": row["status"], "gift_kind": gift_kind}


async def maybe_issue_fission_gifts(
    conn: Any,
    *,
    buyer_id: str,
    referrer_id: str | None,
    order_id: str,
    base_cents: int,
) -> dict[str, Any]:
    """首单裂变券：买家被邀请且本单为其首个完成单时，双方各发 3 元。

    在 settle_v2_rewards 的事务内调用；fission_gift.invitee_id UNIQUE
    保证一人只触发一次。返回是否发放与金额。
    """

    if not referrer_id or referrer_id == buyer_id:
        return {"issued": False, "reason": "no referrer"}
    await ensure_v2_gift_schema(conn)
    completed_count = await conn.fetchval(
        "SELECT COUNT(*) FROM customer_order WHERE customer_id = $1 AND status = 'completed'",
        buyer_id,
    )
    if int(completed_count or 0) != 1:
        return {"issued": False, "reason": "not first completed order"}
    inserted = await conn.fetchval(
        "INSERT INTO fission_gift (invitee_id, inviter_id, order_id, amount_cents) "
        "VALUES ($1, $2, $3, $4) ON CONFLICT (invitee_id) DO NOTHING RETURNING id",
        buyer_id,
        referrer_id,
        order_id,
        FISSION_GIFT_CENTS,
    )
    if inserted is None:
        return {"issued": False, "reason": "already issued"}
    await _accrue_shopping_voucher(
        conn,
        customer_id=referrer_id,
        order_id=order_id,
        amount_cents=FISSION_GIFT_CENTS,
        base_cents=base_cents,
        idempotency_key=f"v2gift:fission:inviter:{order_id}",
        validity_days=GIFT_VOUCHER_VALIDITY_DAYS,
    )
    await _accrue_shopping_voucher(
        conn,
        customer_id=buyer_id,
        order_id=order_id,
        amount_cents=FISSION_GIFT_CENTS,
        base_cents=base_cents,
        idempotency_key=f"v2gift:fission:invitee:{order_id}",
        validity_days=GIFT_VOUCHER_VALIDITY_DAYS,
    )
    return {"issued": True, "amount_cents": FISSION_GIFT_CENTS}
