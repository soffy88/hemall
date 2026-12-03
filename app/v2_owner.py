"""小宋菜园 v2 园主管理（S6）：年费开通、名额、冷静期、冻结、资格门。

v2 定版（2026-11-30，xiaosong-rules-final-v2.md P1–P6）：
首批限额、7 天冷静期、刷单取消资格、只做一级推荐。
2026-11-30 用户追加定版：首批园主免年费（原 599 元/年改为
第二批起适用）。2026-12-03 v3 C7 再改定：首批仅前 5 名免年费
（FIRST_BATCH_FREE_SLOTS），第 6 名起即收 599 元/年。
2026-12-04 v4 改定：首批名额 20 → 10 名（前 5 名免年费不变）。园主资格是
推荐人获得代金券的唯一门（settle_v2_rewards 调用 is_garden_owner 把关）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

OWNER_FEE_CENTS = 59900  # 599 元/年（第二批起）
FIRST_BATCH_FREE_SLOTS = 5  # 首批前 5 名免年费（v3 C7，2026-12-03 改定）
OWNER_ACTIVATE_LOCK_KEY = 727001  # 开通序号判定串行化 advisory lock
OWNER_FIRST_BATCH_CAP = 10  # 首批名额（v4，2026-12-04 由 20 改定）
COOLING_OFF_DAYS = 7

V2_OWNER_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS garden_owner (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        customer_id UUID NOT NULL UNIQUE REFERENCES "customer"(id),
        status TEXT NOT NULL DEFAULT 'active',
        fee_cents INTEGER NOT NULL DEFAULT 59900,
        paid_at TIMESTAMPTZ,
        expires_at TIMESTAMPTZ,
        operator TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
)


async def ensure_v2_owner_schema(pool: Any) -> None:
    async with pool.acquire() as conn:
        for stmt in V2_OWNER_DDL:
            await conn.execute(stmt)


def cooling_off_refundable(
    paid_at: datetime | None, has_accrued: bool, *, now: datetime | None = None
) -> bool:
    """冷静期可退：缴费 7 天内且从未产生过代金券返券（纯函数）。"""

    if paid_at is None or has_accrued:
        return False
    current = now or datetime.now(UTC)
    return current <= paid_at + timedelta(days=COOLING_OFF_DAYS)


async def is_garden_owner(conn: Any, customer_id: str) -> bool:
    """资格门：garden_owner 表存在且该客户为 active 且未到期。"""

    if await conn.fetchval("SELECT to_regclass('garden_owner')") is None:
        return False
    row = await conn.fetchrow(
        "SELECT status, expires_at FROM garden_owner WHERE customer_id = $1",
        customer_id,
    )
    if row is None or row["status"] != "active":
        return False
    expires = row["expires_at"]
    if expires is not None and expires < datetime.now(UTC):
        return False
    return True


async def activate_owner(
    pool: Any, *, customer_id: str, operator: str = "", now: datetime | None = None
) -> dict[str, Any]:
    """开通园主：名额内 → active（有效期 1 年）；满员 → waitlisted 候补。

    年费（v3 C7）：按开通时 active 序号，第 1-5 名 fee=0，第 6 名起
    fee=599 元；候补未缴费 fee=0。已是 active/waitlisted 的重复开通
    直接返回现状（幂等）。
    """

    current = now or datetime.now(UTC)
    async with pool.acquire() as conn:
        async with conn.transaction():
            # 名额/免费序号按 active 计数判定：行级锁锁不住「尚不存在的
            # 新园主行」，并发开通会数到同一计数、双双落入免费名额，
            # 故先取事务级 advisory lock 把开通判定串行化。
            await conn.execute(
                "SELECT pg_advisory_xact_lock($1)", OWNER_ACTIVATE_LOCK_KEY
            )
            existing = await conn.fetchrow(
                "SELECT status FROM garden_owner WHERE customer_id = $1 FOR UPDATE",
                customer_id,
            )
            if existing and existing["status"] in ("active", "waitlisted"):
                return {"customer_id": customer_id, "status": existing["status"]}
            active_count = await conn.fetchval(
                "SELECT COUNT(*) FROM garden_owner WHERE status = 'active'"
            )
            if int(active_count or 0) >= OWNER_FIRST_BATCH_CAP:
                status = "waitlisted"
                paid_at = None
                expires_at = None
                fee_cents = 0  # 候补未缴费
            else:
                status = "active"
                paid_at = current
                expires_at = current + timedelta(days=365)
                fee_cents = (
                    0
                    if int(active_count or 0) < FIRST_BATCH_FREE_SLOTS
                    else OWNER_FEE_CENTS
                )
            await conn.execute(
                "INSERT INTO garden_owner (customer_id, status, fee_cents, paid_at, "
                "expires_at, operator) VALUES ($1, $2, $3, $4, $5, $6) "
                "ON CONFLICT (customer_id) DO UPDATE SET status = EXCLUDED.status, "
                "paid_at = EXCLUDED.paid_at, expires_at = EXCLUDED.expires_at, "
                "operator = EXCLUDED.operator, updated_at = NOW()",
                customer_id,
                status,
                fee_cents,
                paid_at,
                expires_at,
                operator,
            )
            return {"customer_id": customer_id, "status": status}


async def set_owner_status(
    pool: Any, *, customer_id: str, status: str, operator: str = "", note: str = ""
) -> dict[str, Any]:
    """冻结（frozen，刷单）/解冻（active）/取消（cancelled，不退费）。"""

    if status not in ("frozen", "active", "cancelled"):
        raise ValueError(f"invalid owner status: {status}")
    async with pool.acquire() as conn:
        updated = await conn.fetchval(
            "UPDATE garden_owner SET status = $1, operator = $2, note = $3, "
            "updated_at = NOW() WHERE customer_id = $4 RETURNING id",
            status,
            operator,
            note,
            customer_id,
        )
        if updated is None:
            raise ValueError(f"garden owner not found: {customer_id}")
        return {"customer_id": customer_id, "status": status}


async def cancel_within_cooling_off(
    pool: Any, *, customer_id: str, operator: str = "", now: datetime | None = None
) -> dict[str, Any]:
    """冷静期退费：校验 7 天内且无代金券入账记录，通过则置 refunded。

    只做资格判定与状态落账；实际退款由财务按此记录线下/原路执行。
    """

    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT status, paid_at, fee_cents FROM garden_owner "
                "WHERE customer_id = $1 FOR UPDATE",
                customer_id,
            )
            if row is None:
                raise ValueError(f"garden owner not found: {customer_id}")
            if row["status"] != "active":
                raise ValueError(f"owner not active: {row['status']}")
            has_accrued = False
            if await conn.fetchval("SELECT to_regclass('cash_voucher_ledger')") is not None:
                has_accrued = bool(
                    await conn.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM cash_voucher_ledger "
                        "WHERE customer_id = $1 AND kind = 'accrual' AND status = 'posted')",
                        customer_id,
                    )
                )
            if not cooling_off_refundable(row["paid_at"], has_accrued, now=now):
                raise ValueError("cooling-off refund not applicable")
            await conn.execute(
                "UPDATE garden_owner SET status = 'refunded', operator = $1, "
                "updated_at = NOW() WHERE customer_id = $2",
                operator,
                customer_id,
            )
            return {
                "customer_id": customer_id,
                "status": "refunded",
                "refund_cents": int(row["fee_cents"] or 0),
            }


async def owner_summary(conn: Any, customer_id: str) -> dict[str, Any]:
    """园主页数据：身份状态、推荐人数、代金券余额与累计。"""

    summary: dict[str, Any] = {"is_owner": await is_garden_owner(conn, customer_id)}
    row = await conn.fetchrow(
        "SELECT status, paid_at, expires_at FROM garden_owner WHERE customer_id = $1",
        customer_id,
    )
    summary["owner_status"] = row["status"] if row else None
    summary["referred_count"] = int(
        await conn.fetchval(
            'SELECT COUNT(*) FROM "customer" WHERE invited_by = $1 AND deleted_at IS NULL',
            customer_id,
        )
        or 0
    )
    has_col = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'customer' AND column_name = 'cash_voucher_balance_cents')"
    )
    if has_col:
        cust = await conn.fetchrow(
            'SELECT cash_voucher_balance_cents FROM "customer" WHERE id = $1', customer_id
        )
        summary["cash_voucher_balance_cents"] = (
            int(cust["cash_voucher_balance_cents"] or 0) if cust else 0
        )
    else:
        summary["cash_voucher_balance_cents"] = 0
    if await conn.fetchval("SELECT to_regclass('cash_voucher_ledger')") is not None:
        summary["cash_voucher_total_accrued_cents"] = int(
            await conn.fetchval(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM cash_voucher_ledger "
                "WHERE customer_id = $1 AND kind = 'accrual' AND status = 'posted'",
                customer_id,
            )
            or 0
        )
    else:
        summary["cash_voucher_total_accrued_cents"] = 0
    return summary
