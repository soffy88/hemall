"""app.counter_member — 线下柜台会员结算（2026-12-02 新增）。

把 v2 定版的会员结算顺序接进柜台建单链（app.storefront._create_counter_order
及其三个调用方：柜台单据结算 / POS 结算 / 秤入账汇总结算）：

    标价 → 会员价 98 折 → 购物券（满 29，cangzhu.compose_discounts）→
    代金券 1:1（无门槛，上限为抵扣后应付）→ 应付

与线上建单链（app.storefront 购物车结算）同一套函数与同一本账：
- 合资格池口径与线上一致：product.voucher_excluded 或 night_clearance 的
  商品行不计入；柜台不另算夜市折扣（night_cents=0），夜市行在柜台按原价。
- 券的持有（hold）在建单事务内完成；柜台订单落单即 completed，
  故持有在同一事务内直接转已核销（posted），与线上 finalize_redemption /
  finalize_cash_redemption 的翻转语义一致（只动 held 行，幂等）。
- 返券不在本模块：订单提交后由调用方以 settle_v2_rewards(pool, order_id)
  结算（幂等，失败只记日志，不回滚已完成的收银）。

散客（单据无顾客）不经过本模块，柜台行为与此前一致。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def resolve_customer_by_phone(conn: Any, phone: str) -> Any | None:
    """按手机号查会员（商城账号即会员身份，v2 定版）。

    只认未删除的账号；同号多账号时取最早注册的（主身份口径）。
    """
    normalized = (phone or "").strip()
    if not normalized:
        return None
    return await conn.fetchrow(
        'SELECT id, name, phone, status FROM "customer" '
        "WHERE phone = $1 AND deleted_at IS NULL "
        "ORDER BY created_at ASC LIMIT 1",
        normalized,
    )


async def apply_counter_member_discounts(
    conn: Any,
    *,
    customer_id: str,
    order_id: str,
    subtotal_cents: int,
    eligible_cents: int,
    special_cents: int = 0,
) -> dict[str, int | str]:
    """在建单事务内算会员折扣并持有/核销券，返回订单折扣字段。

    eligible_cents：合资格行合计（已剔除 voucher_excluded/night_clearance
    行与会员日特价行）。special_cents：会员日特价折扣额（v4，特价行不叠
    98 折、由调用方算好传入），计入 discount_cents 总额。
    返回 dict：discount_kind / member_cents / voucher_cents / cash_cents /
    special_cents / discount_cents（总折扣）/ grand_total_cents（应付）。
    """
    from app.cangzhu import (
        compose_discounts,
        expire_voucher_balance,
        get_voucher_balance,
        hold_redemption,
    )
    from app.v2_rewards import (
        expire_cash_voucher_balance,
        get_cash_voucher_balance,
        hold_cash_redemption,
    )

    await expire_voucher_balance(conn, customer_id)
    await expire_cash_voucher_balance(conn, customer_id)
    balance = await get_voucher_balance(conn, customer_id)
    composed = compose_discounts(
        int(eligible_cents),
        int(balance),
        is_member=True,
        night_cents=0,
        special_cents=int(special_cents),
    )
    discount_kind = str(composed["kind"])
    member_cents = int(composed["member_cents"])
    voucher_cents = int(composed["voucher_cents"])
    special_out = int(composed["special_cents"])
    discount_cents = int(composed["total_cents"])
    if voucher_cents > 0:
        await hold_redemption(
            conn,
            customer_id=customer_id,
            order_id=order_id,
            amount_cents=voucher_cents,
        )
    # 结算顺序最后一位：代金券 1:1 抵扣（无门槛，上限为抵扣后应付额）。
    cash_cents = 0
    cash_balance = await get_cash_voucher_balance(conn, customer_id)
    if cash_balance > 0:
        payable_after = max(0, int(subtotal_cents) - discount_cents)
        cash_cents = min(int(cash_balance), payable_after)
        if cash_cents > 0:
            await hold_cash_redemption(
                conn,
                customer_id=customer_id,
                order_id=order_id,
                amount_cents=cash_cents,
            )
            discount_cents += cash_cents
    # 柜台订单落单即完成：持有在同一事务内直接转已核销（语义同
    # finalize_redemption / finalize_cash_redemption，只动 held 行）。
    if voucher_cents > 0:
        await conn.execute(
            "UPDATE voucher_ledger SET status = 'posted', updated_at = NOW() "
            "WHERE order_id = $1 AND kind = 'redemption' AND status = 'held'",
            order_id,
        )
    if cash_cents > 0:
        await conn.execute(
            "UPDATE cash_voucher_ledger SET status = 'posted', updated_at = NOW() "
            "WHERE order_id = $1 AND kind = 'redemption' AND status = 'held'",
            order_id,
        )
    return {
        "discount_kind": discount_kind,
        "member_cents": member_cents,
        "voucher_cents": voucher_cents,
        "special_cents": special_out,
        "cash_cents": cash_cents,
        "discount_cents": discount_cents,
        "grand_total_cents": max(0, int(subtotal_cents) - discount_cents),
    }


async def settle_counter_rewards(pool: Any, order_id: str) -> dict[str, Any]:
    """柜台订单提交后结算 v2 返券（幂等）。失败只记日志并返回结果，绝不
    让已完成的收银因返券失败而报错（与线上完成态后结算的口径一致）。"""
    from app.v2_rewards import settle_v2_rewards

    try:
        return await settle_v2_rewards(pool, order_id)
    except Exception as exc:  # noqa: BLE001 - 返券是附属账，失败可事后补结
        logger.warning("counter rewards settle failed for order %s: %s", order_id, exc)
        return {"settled": False, "reason": f"error: {exc}"}
