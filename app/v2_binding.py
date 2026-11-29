"""小宋菜园 v2 绑定通道（S5）：手机号预登记匹配 + 收银端绑定。

v2 定版（2026-11-30，xiaosong-rules-final-v2.md G1）三条绑定通道：
推荐码自助（仓主试点已有，app/cangzhu.py）、门店收银绑定、手机号
预登记匹配。绑定一律不可更改（bind_referral 的 WHERE 守卫保证），
本模块只补后两条通道与审计，不改既有绑定语义。
"""

from __future__ import annotations

import re
from typing import Any

from app.cangzhu import bind_referral, resolve_referrer_id

V2_BINDING_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS referral_phone_preregister (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        phone TEXT NOT NULL,
        referrer_id UUID NOT NULL REFERENCES "customer"(id),
        created_by TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        claimed_customer_id UUID REFERENCES "customer"(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        claimed_at TIMESTAMPTZ
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_preregister_pending_phone
        ON referral_phone_preregister (phone) WHERE status = 'pending'
    """,
    """
    CREATE TABLE IF NOT EXISTS referral_bind_audit (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        customer_id UUID NOT NULL REFERENCES "customer"(id),
        referrer_id UUID NOT NULL REFERENCES "customer"(id),
        channel TEXT NOT NULL,
        operator TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
)

_PHONE_RE = re.compile(r"^1\d{10}$")


def normalize_phone(raw: str | None) -> str | None:
    """归一化大陆手机号：去空格/横线/+86 前缀；不合法返回 None。"""

    if not raw:
        return None
    digits = re.sub(r"[\s\-]", "", str(raw))
    if digits.startswith("+86"):
        digits = digits[3:]
    elif digits.startswith("86") and len(digits) == 13:
        digits = digits[2:]
    return digits if _PHONE_RE.match(digits) else None


async def ensure_v2_binding_schema(pool: Any) -> None:
    async with pool.acquire() as conn:
        for stmt in V2_BINDING_DDL:
            await conn.execute(stmt)


async def preregister_phone(
    conn: Any, *, phone: str, referrer_id: str, created_by: str = ""
) -> str:
    """预登记：某手机号将来注册时自动绑定到 referrer_id。

    同一手机号已有 pending 预登记时抛 ValueError（先作废再重登）。
    返回预登记行 id。
    """

    normalized = normalize_phone(phone)
    if normalized is None:
        raise ValueError(f"invalid phone: {phone}")
    row = await conn.fetchrow(
        "INSERT INTO referral_phone_preregister (phone, referrer_id, created_by) "
        "VALUES ($1, $2, $3) RETURNING id",
        normalized,
        referrer_id,
        created_by,
    )
    return str(row["id"])


async def match_preregistered_referrer(
    conn: Any, *, customer_id: str, phone: str | None
) -> str | None:
    """注册时调用：手机号命中 pending 预登记则绑定并标记 claimed。

    已绑定（invited_by 非空）或无命中时返回 None，不抛错——注册主流程
    不因匹配失败而失败。调用方须在注册事务内调用。
    """

    normalized = normalize_phone(phone)
    if normalized is None:
        return None
    # 预登记表未建（店员端点从未调用过 ensure）时直接跳过，绝不拖垮注册。
    if await conn.fetchval("SELECT to_regclass('referral_phone_preregister')") is None:
        return None
    pre = await conn.fetchrow(
        "SELECT id, referrer_id FROM referral_phone_preregister "
        "WHERE phone = $1 AND status = 'pending' ORDER BY created_at LIMIT 1",
        normalized,
    )
    if pre is None:
        return None
    referrer_id = str(pre["referrer_id"])
    if referrer_id == customer_id:
        return None
    try:
        await bind_referral(conn, customer_id=customer_id, referrer_id=referrer_id)
    except ValueError:
        return None  # 已绑定等情形：保持原绑定，预登记留待人工处理
    await conn.execute(
        "UPDATE referral_phone_preregister SET status = 'claimed', "
        "claimed_customer_id = $1, claimed_at = NOW() WHERE id = $2",
        customer_id,
        pre["id"],
    )
    await conn.execute(
        "INSERT INTO referral_bind_audit (customer_id, referrer_id, channel, operator) "
        "VALUES ($1, $2, 'phone_preregister', 'system')",
        customer_id,
        referrer_id,
    )
    return referrer_id


async def staff_bind_referral(
    pool: Any, *, customer_phone: str, referral_code: str, operator: str
) -> dict[str, Any]:
    """收银端绑定：按顾客手机号 + 推荐人推荐码绑定，写审计。

    顾客不存在/推荐码无效/已绑定时抛 ValueError（消息可直接给店员看）。
    """

    normalized = normalize_phone(customer_phone)
    if normalized is None:
        raise ValueError(f"invalid phone: {customer_phone}")
    async with pool.acquire() as conn:
        async with conn.transaction():
            customer = await conn.fetchrow(
                'SELECT id, invited_by FROM "customer" WHERE phone = $1 '
                "AND deleted_at IS NULL AND status = 'active'",
                normalized,
            )
            if customer is None:
                raise ValueError(f"customer not found for phone: {normalized}")
            if customer["invited_by"] is not None:
                raise ValueError("referral already bound and cannot be changed")
            referrer_id = await resolve_referrer_id(conn, referral_code)
            customer_id = str(customer["id"])
            await bind_referral(conn, customer_id=customer_id, referrer_id=referrer_id)
            await conn.execute(
                "INSERT INTO referral_bind_audit (customer_id, referrer_id, channel, operator) "
                "VALUES ($1, $2, 'counter', $3)",
                customer_id,
                referrer_id,
                operator,
            )
            return {"customer_id": customer_id, "referrer_id": referrer_id}
