"""小宋菜园规则 v2 奖励地基：毛利率分档 + 代金券独立账本。

规则依据：《小宋菜园规则定版 v4》（2026-12-04 用户拍板修订，
园主返档换表为 5%/10%@10/20；v3 定版：会员停返券、抽奖改周六）。
本模块只含 v2 新增地基，不改 app/cangzhu.py 的仓主试点逻辑；
后续切片（结算接线）在本模块基础上接入 checkout。

口径：
- 园主返券按商品档案毛利率分档：<10% 返 0；10%–不足 20%
  返 5%；≥20% 返 10%（v4 换表，2026-12-04；v3 曾为
  2%/5%/10%@8/15/25）。无进价（cost 为 None）不返。会员本人
  消费不再返购物券（v3 C1）。
- 代金券（cash voucher）是园主推广收益：1 元抵 1 元、无使用门槛、
  每笔发放 12 个月有效。独立账本 cash_voucher_ledger、独立余额列
  customer.cash_voucher_balance_cents，绝不复用购物券的
  voucher_ledger / voucher_balance_cents，也不复用 system_balance。
- 账本 append-only，幂等键唯一，重复记账不重复入账；余额可为负
  （退款冲回超过余额时，与仓主试点口径一致，下期先填负）。
- 到期执行（2026-12-01 补缺）：购物券与代金券均按 FIFO 懒执行
  过期冲销（app/cangzhu.expire_voucher_balance /
  expire_cash_voucher_balance），消费与查余额前先冲销再用。
- 代金券结账抵扣（2026-12-01 补缺，原 S4 预留）：结算顺序最后
  一位，1:1 抵扣、无门槛、上限为抵扣后应付额；下单持有、确认
  核销、取消返还，与购物券同模式（hold/finalize/release）。
"""

from __future__ import annotations

import json as _json
import logging
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.cangzhu import (
    MEMBER_DISCOUNT_RATE,
    _insert_ledger_row,
    expired_unspent_cents,
    reversal_cents,
)

logger = logging.getLogger("hemall.v2_rewards")

# ── 规则常量（v4 定版，2026-12-04；改动须经用户拍板）────────────────
# 园主代金券分档（P3）：会员自购已停返券，本表只用于园主侧。
TIER_RATES: tuple[tuple[Decimal, Decimal], ...] = (
    # (毛利率下限, 返券比例)，自高向低匹配
    (Decimal("0.20"), Decimal("0.10")),
    (Decimal("0.10"), Decimal("0.05")),
)
CASH_VOUCHER_VALIDITY_DAYS = 365  # 代金券每笔发放有效期 12 个月
SHOPPING_VOUCHER_VALIDITY_DAYS = 30  # 购物券有效期 30 天（抽奖奖品券等，v3 G4）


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
ALTER TABLE customer_order ADD COLUMN IF NOT EXISTS cash_voucher_redeemed_cents
    INT NOT NULL DEFAULT 0;
DO $$ BEGIN
    ALTER TABLE cash_voucher_ledger DROP CONSTRAINT IF EXISTS cash_voucher_ledger_kind_check;
    ALTER TABLE cash_voucher_ledger ADD CONSTRAINT cash_voucher_ledger_kind_check
        CHECK (kind IN ('accrual', 'reversal', 'redemption', 'expiry'));
EXCEPTION WHEN others THEN NULL;
END $$;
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
        balance = await get_cash_voucher_balance(conn, customer_id)
        return {"recorded": False, "balance_cents": balance}
    expires_at = datetime.now(UTC) + timedelta(days=CASH_VOUCHER_VALIDITY_DAYS)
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
        balance = await get_cash_voucher_balance(conn, customer_id)
        return {"recorded": False, "balance_cents": balance}
    return await _apply_cash_voucher_delta(
        conn,
        customer_id=customer_id,
        kind="reversal",
        amount_cents=-amount_cents,
        order_id=order_id,
        base_cents=None,
        idempotency_key=idempotency_key,
    )


# ── 代金券到期执行 + 结账抵扣（2026-12-01 补缺）────────────────────


async def expire_cash_voucher_balance(
    conn: Any, customer_id: str, *, now: datetime | None = None
) -> int:
    """代金券到期冲销：FIFO 口径同购物券（见 cangzhu.expired_unspent_cents）。

    须在事务内调用；幂等（重复调用返回 0）。返回本次冲销额（分）。
    """

    now = now or datetime.now(UTC)
    row = await conn.fetchrow(
        'SELECT cash_voucher_balance_cents FROM "customer" WHERE id = $1 FOR UPDATE',
        customer_id,
    )
    if row is None:
        return 0
    rows = await conn.fetch(
        "SELECT kind, status, amount_cents, expires_at, created_at "
        "FROM cash_voucher_ledger WHERE customer_id = $1 AND status IN ('posted', 'held')",
        customer_id,
    )
    grants = [
        (int(r["amount_cents"]), r["expires_at"], r["created_at"])
        for r in rows
        if r["kind"] == "accrual" and r["status"] == "posted"
    ]
    debits = [
        (abs(int(r["amount_cents"])), r["created_at"])
        for r in rows
        if r["kind"] in ("redemption", "reversal", "expiry") and r["status"] in ("posted", "held")
    ]
    expired = expired_unspent_cents(grants, debits, now)
    if expired <= 0:
        return 0
    balance_after = int(row["cash_voucher_balance_cents"] or 0) - expired
    inserted = await _insert_cash_ledger_row(
        conn,
        customer_id=customer_id,
        kind="expiry",
        status="posted",
        amount_cents=-expired,
        order_id=None,
        ref_id=None,
        base_cents=None,
        idempotency_key=f"cashexpiry:{customer_id}:{now.strftime('%Y%m%d%H%M%S')}",
        balance_after_cents=balance_after,
        metadata={"rule": "fifo_expiry_v1"},
    )
    if not inserted:
        return 0
    await conn.execute(
        'UPDATE "customer" SET cash_voucher_balance_cents = $1 WHERE id = $2',
        balance_after,
        customer_id,
    )
    return expired


async def hold_cash_redemption(
    conn: Any, *, customer_id: str, order_id: str, amount_cents: int
) -> None:
    """下单时持有代金券抵扣（与购物券 hold_redemption 同模式）：

    先记账本行（幂等），再扣余额（余额不足则失败）。须在订单创建的
    同一事务内调用，事务回滚时持有同步撤销。
    """

    if amount_cents <= 0:
        return
    await expire_cash_voucher_balance(conn, customer_id)
    inserted = await _insert_cash_ledger_row(
        conn,
        customer_id=customer_id,
        kind="redemption",
        status="held",
        amount_cents=-amount_cents,
        order_id=order_id,
        ref_id=None,
        base_cents=None,
        idempotency_key=f"cashredeem:{order_id}",
        balance_after_cents=0,  # 占位：余额更新后回填
    )
    if not inserted:
        return  # 同一订单重试：已持有，不重复扣
    updated = await conn.fetchval(
        'UPDATE "customer" SET cash_voucher_balance_cents = cash_voucher_balance_cents - $1 '
        "WHERE id = $2 AND cash_voucher_balance_cents >= $1 "
        "RETURNING cash_voucher_balance_cents",
        amount_cents,
        customer_id,
    )
    if updated is None:
        raise ValueError("insufficient cash voucher balance")
    await conn.execute(
        "UPDATE cash_voucher_ledger SET balance_after_cents = $1, updated_at = NOW() "
        "WHERE idempotency_key = $2",
        int(updated),
        f"cashredeem:{order_id}",
    )


async def finalize_cash_redemption(pool: Any, order_id: str) -> bool:
    """订单确认后：持有代金券转为已核销。幂等（只动 held 行）。"""

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE cash_voucher_ledger SET status = 'posted', updated_at = NOW() "
            "WHERE order_id = $1 AND kind = 'redemption' AND status = 'held' "
            "RETURNING id",
            order_id,
        )
        return row is not None


async def release_cash_redemption(pool: Any, order_id: str) -> bool:
    """订单取消：返还持有的代金券。幂等（只动 held 行）。"""

    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT id, customer_id, amount_cents FROM cash_voucher_ledger "
                "WHERE order_id = $1 AND kind = 'redemption' AND status = 'held' "
                "FOR UPDATE",
                order_id,
            )
            if row is None:
                return False
            await conn.execute(
                "UPDATE cash_voucher_ledger SET status = 'released', "
                "updated_at = NOW() WHERE id = $1",
                row["id"],
            )
            await conn.execute(
                'UPDATE "customer" SET cash_voucher_balance_cents = '
                "cash_voucher_balance_cents - $1 WHERE id = $2",
                int(row["amount_cents"]),  # amount 为负，减负即返还
                row["customer_id"],
            )
            return True


# ── v3 结算（订单完成后园主返代金券；会员自购不返券）────────────────
#
# 与 app/cangzhu.py 的试点 settle_accrual 并存：v2 为现行口径，钩子已切换
# 到本节函数；试点函数保留供旧测试与回滚。园主资格门已由 S6 装上：
# 推荐人须为 garden_owner 表中 active 且未到期的园主（is_garden_owner）。


def compute_order_rewards(lines: list[dict[str, Any]], deductions_cents: int) -> dict[str, Any]:
    """逐行计算返券（纯函数）：返回 total/base/per-line 明细。

    lines 每行含：line_total_cents、unit_price_cents、cost_price_cents、
    voucher_excluded，可选 bag_fee_cents（预包装保鲜袋费，已并入
    line_total_cents，返券基数先剔除——袋费不返券）。口径（v3
    G2/P3）：排除品不计；其余行先按会员价
    （1 − MEMBER_DISCOUNT_RATE）折算，再按「券抵扣+运费+已退款」占
    会员价后总额的比例统一扣减基数；逐行按各自毛利档位算返券。
    """

    eligible = [ln for ln in lines if not ln.get("voucher_excluded")]
    member_factor = Decimal("1") - MEMBER_DISCOUNT_RATE
    member_nets = [
        _round_cents(
            Decimal(
                max(
                    0,
                    int(ln["line_total_cents"]) - int(ln.get("bag_fee_cents") or 0),
                )
            )
            * member_factor
        )
        for ln in eligible
    ]
    pool_net = sum(member_nets)
    if pool_net <= 0:
        return {"total_cents": 0, "base_cents": 0, "per_line": []}
    payable = max(0, pool_net - max(0, deductions_cents))
    factor = Decimal(payable) / Decimal(pool_net)
    per_line: list[dict[str, Any]] = []
    total = 0
    base_total = 0
    for ln, member_net in zip(eligible, member_nets, strict=True):
        line_base = _round_cents(Decimal(member_net) * factor)
        reward = line_reward_cents(
            line_base, int(ln["unit_price_cents"]), ln.get("cost_price_cents")
        )
        per_line.append({"line_base_cents": line_base, "reward_cents": reward})
        total += reward
        base_total += line_base
    return {"total_cents": total, "base_cents": base_total, "per_line": per_line}


async def _fetch_reward_lines(conn: Any, order_id: str) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT oli.line_total_cents, oli.unit_price_cents,
               COALESCE(oli.bag_fee_cents, 0) AS bag_fee_cents,
               p.cost_price_cents, COALESCE(p.voucher_excluded, false) AS voucher_excluded
        FROM order_line_item oli
        JOIN product_variant pv ON pv.id = oli.variant_id
        JOIN product p ON p.id = pv.product_id
        WHERE oli.order_id = $1
        """,
        order_id,
    )
    return [dict(r) for r in rows]


async def _order_deductions(conn: Any, order_id: str) -> int:
    order = await conn.fetchrow(
        "SELECT shipping_cents, voucher_redeemed_cents, cash_voucher_redeemed_cents "
        "FROM customer_order WHERE id = $1",
        order_id,
    )
    if order is None:
        raise ValueError(f"order not found: {order_id}")
    refunded = await conn.fetchval(
        "SELECT COALESCE(SUM(actual_refunded_amount), 0) FROM refund_request "
        "WHERE order_id = $1 AND status = 'succeeded'",
        order_id,
    )
    return (
        int(order["voucher_redeemed_cents"] or 0)
        + int(order["cash_voucher_redeemed_cents"] or 0)
        + int(order["shipping_cents"] or 0)
        + int(refunded or 0)
    )


async def _accrue_shopping_voucher(
    conn: Any,
    *,
    customer_id: str,
    order_id: str,
    amount_cents: int,
    base_cents: int,
    idempotency_key: str,
    validity_days: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """购物券入账（注册礼/裂变等发放）：与 settle_accrual 同模式（先加余额、
    插账本，幂等冲突则补偿扣回）。validity_days 给定时写 expires_at
    （奖励 30 天、注册礼/裂变 7 天）；不给则长期有效（历史口径）。"""

    expires_at = datetime.now(UTC) + timedelta(days=validity_days) if validity_days else None
    new_balance = await conn.fetchval(
        'UPDATE "customer" SET voucher_balance_cents = voucher_balance_cents + $1 '
        "WHERE id = $2 RETURNING voucher_balance_cents",
        amount_cents,
        customer_id,
    )
    inserted = await _insert_ledger_row(
        conn,
        customer_id=customer_id,
        kind="accrual",
        status="posted",
        amount_cents=amount_cents,
        order_id=order_id,
        ref_id=None,
        base_cents=base_cents,
        idempotency_key=idempotency_key,
        balance_after_cents=int(new_balance),
        metadata=metadata,
        expires_at=expires_at,
    )
    if not inserted:
        await conn.execute(
            'UPDATE "customer" SET voucher_balance_cents = voucher_balance_cents - $1 '
            "WHERE id = $2",
            amount_cents,
            customer_id,
        )
        return False
    return True


async def settle_v2_rewards(pool: Any, order_id: str) -> dict[str, Any]:
    """订单完成态后按 v3 结算返券（幂等）：

    - 买家本人：不再返购物券（v3 C1，返利集中给园主）；
      buyer_amount_cents 恒为 0（返回结构保持兼容）。
    - 买家的推荐人（active 园主）：逐商品毛利率分档返代金券
      （cash_voucher_ledger，key=v2accrual:owner:{order_id}）。
    无合资格行/金额为 0 时不记账。冻结单跳过（口径同试点）。
    历史订单的购物券冲正不受影响（reverse_v2_for_refund 按账本走）。
    """

    async with pool.acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                "SELECT id, customer_id, voucher_accrual_frozen FROM customer_order "
                "WHERE id = $1 AND status = 'completed'",
                order_id,
            )
            if order is None:
                return {"settled": False, "reason": "order not completed"}
            if order["voucher_accrual_frozen"]:
                return {"settled": False, "reason": "frozen for review"}
            buyer_id = str(order["customer_id"])
            buyer = await conn.fetchrow(
                'SELECT invited_by FROM "customer" WHERE id = $1 AND deleted_at IS NULL',
                buyer_id,
            )
            referrer_id = str(buyer["invited_by"]) if buyer and buyer["invited_by"] else None
            lines = await _fetch_reward_lines(conn, order_id)
            deductions = await _order_deductions(conn, order_id)
            result = compute_order_rewards(lines, deductions)
            amount = int(result["total_cents"])
            base = int(result["base_cents"])
            if amount <= 0:
                return {"settled": False, "reason": "zero reward", "base_cents": base}
            # v3 C1：买家自购不再入账购物券（原 v2accrual:buyer 已停发；
            # 历史已发部分仍可按 reverse_v2_for_refund 冲正）。
            fission_referrer_id = referrer_id
            owner_result: dict[str, Any] | None = None
            # S6 资格门：只有 active 园主的推荐关系才产生代金券。
            if referrer_id and referrer_id != buyer_id:
                from app.v2_owner import is_garden_owner

                if not await is_garden_owner(conn, referrer_id):
                    referrer_id = None
            if referrer_id:
                owner_result = await accrue_cash_voucher(
                    conn,
                    customer_id=referrer_id,
                    order_id=order_id,
                    amount_cents=amount,
                    base_cents=base,
                    idempotency_key=f"v2accrual:owner:{order_id}",
                )
            # S7 裂变券：被邀请新客首单完成，邀请人与新客各得 3 元购物券
            # （与园主资格门无关，任意会员邀请均可触发）。
            from app.v2_gifts import maybe_issue_fission_gifts

            fission = await maybe_issue_fission_gifts(
                conn,
                buyer_id=buyer_id,
                referrer_id=fission_referrer_id,
                order_id=order_id,
                base_cents=base,
            )
            owner_recorded = bool(owner_result and owner_result.get("recorded"))
            return {
                "settled": bool(owner_recorded or (fission and fission.get("issued"))),
                "buyer_amount_cents": 0,
                "base_cents": base,
                "referrer_id": referrer_id,
                "owner_recorded": owner_recorded,
                "fission": fission,
            }


async def _reverse_one_side(
    conn: Any,
    *,
    table: str,
    accrual_key: str,
    reversal_key: str,
    refund_id: str,
    order_id: str,
    refund_cents: int,
    apply_reversal: Any,
) -> int:
    """单侧按比例冲回：查 accrual 行 → 算可冲额 → 调 apply_reversal 落账。"""

    accrual = await conn.fetchrow(
        f"SELECT customer_id, amount_cents, base_cents FROM {table} "
        "WHERE idempotency_key = $1 AND kind = 'accrual' AND status = 'posted'",
        accrual_key,
    )
    if accrual is None:
        return 0
    already = await conn.fetchval(
        f"SELECT COALESCE(SUM(-amount_cents), 0) FROM {table} "
        "WHERE order_id = $1 AND kind = 'reversal' AND status = 'posted' "
        "AND metadata->>'refund_side_key' = $2",
        order_id,
        reversal_key,
    )
    remaining = int(accrual["amount_cents"]) - int(already or 0)
    amount = min(
        reversal_cents(int(accrual["amount_cents"]), refund_cents, int(accrual["base_cents"] or 0)),
        max(0, remaining),
    )
    if amount <= 0:
        return 0
    await apply_reversal(
        conn,
        customer_id=str(accrual["customer_id"]),
        order_id=order_id,
        amount_cents=amount,
        idempotency_key=reversal_key,
    )
    return amount


async def reverse_v2_for_refund(
    pool: Any, *, refund_id: str, order_id: str, refund_cents: int
) -> dict[str, Any]:
    """退款成功后按比例冲回 v2 双份返券（幂等，键含 refund_id 与侧别）。"""

    async with pool.acquire() as conn:
        async with conn.transaction():
            buyer_amount = await _reverse_one_side(
                conn,
                table="voucher_ledger",
                accrual_key=f"v2accrual:buyer:{order_id}",
                reversal_key=f"v2reversal:buyer:{refund_id}",
                refund_id=refund_id,
                order_id=order_id,
                refund_cents=refund_cents,
                apply_reversal=_apply_shopping_reversal,
            )
            owner_amount = await _reverse_one_side(
                conn,
                table="cash_voucher_ledger",
                accrual_key=f"v2accrual:owner:{order_id}",
                reversal_key=f"v2reversal:owner:{refund_id}",
                refund_id=refund_id,
                order_id=order_id,
                refund_cents=refund_cents,
                apply_reversal=_apply_cash_reversal,
            )
            fission_inviter = await _reverse_one_side(
                conn,
                table="voucher_ledger",
                accrual_key=f"v2gift:fission:inviter:{order_id}",
                reversal_key=f"v2reversal:fission-inviter:{refund_id}",
                refund_id=refund_id,
                order_id=order_id,
                refund_cents=refund_cents,
                apply_reversal=_apply_shopping_reversal,
            )
            fission_invitee = await _reverse_one_side(
                conn,
                table="voucher_ledger",
                accrual_key=f"v2gift:fission:invitee:{order_id}",
                reversal_key=f"v2reversal:fission-invitee:{refund_id}",
                refund_id=refund_id,
                order_id=order_id,
                refund_cents=refund_cents,
                apply_reversal=_apply_shopping_reversal,
            )
            return {
                "reversed": bool(
                    buyer_amount or owner_amount or fission_inviter or fission_invitee
                ),
                "buyer_amount_cents": buyer_amount,
                "owner_amount_cents": owner_amount,
                "fission_inviter_cents": fission_inviter,
                "fission_invitee_cents": fission_invitee,
            }


async def _apply_shopping_reversal(
    conn: Any,
    *,
    customer_id: str,
    order_id: str,
    amount_cents: int,
    idempotency_key: str,
) -> None:
    new_balance = await conn.fetchval(
        'UPDATE "customer" SET voucher_balance_cents = voucher_balance_cents - $1 '
        "WHERE id = $2 RETURNING voucher_balance_cents",
        amount_cents,
        customer_id,
    )
    inserted = await _insert_ledger_row(
        conn,
        customer_id=customer_id,
        kind="reversal",
        status="posted",
        amount_cents=-amount_cents,
        order_id=order_id,
        ref_id=None,
        base_cents=None,
        idempotency_key=idempotency_key,
        balance_after_cents=int(new_balance),
        metadata={"refund_side_key": idempotency_key},
    )
    if not inserted:
        await conn.execute(
            'UPDATE "customer" SET voucher_balance_cents = voucher_balance_cents + $1 '
            "WHERE id = $2",
            amount_cents,
            customer_id,
        )


async def _apply_cash_reversal(
    conn: Any,
    *,
    customer_id: str,
    order_id: str,
    amount_cents: int,
    idempotency_key: str,
) -> None:
    await reverse_cash_voucher(
        conn,
        customer_id=customer_id,
        order_id=order_id,
        amount_cents=amount_cents,
        idempotency_key=idempotency_key,
    )
    # reverse_cash_voucher 不写 metadata.refund_side_key，这里补记以便剩余额统计
    await conn.execute(
        "UPDATE cash_voucher_ledger SET metadata = metadata || $1::jsonb "
        "WHERE idempotency_key = $2",
        _json.dumps({"refund_side_key": idempotency_key}),
        idempotency_key,
    )
