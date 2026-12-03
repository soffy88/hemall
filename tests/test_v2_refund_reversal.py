"""v3 回归：历史订单（v2 时期）的购物券/代金券退款冲正仍可用。

v3 起 settle_v2_rewards 不再新发买家购物券，但 reverse_v2_for_refund
按账本金额冲正，与发放逻辑解耦。本文件直接构造 v2 时期的 accrual
账本行，验证全额退款时两侧均按比例冲回、且重复冲正幂等。
需真实 Postgres（TEST_PG_DSN），否则跳过。
"""

from __future__ import annotations

import os
import uuid

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

pytestmark = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    from app.v2_rewards import ensure_v2_schema

    p = await asyncpg.create_pool(dsn=TEST_DSN)
    await ensure_v2_schema(p)
    yield p
    await p.close()


async def _seed_customer(pool, *, voucher=0, cash=0) -> uuid.UUID:
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents) "
            "VALUES ($1, $2, $3, '冲正测试会员', 'active', $4, $5)",
            cid,
            f"rev-{uuid.uuid4().hex[:10]}@example.invalid",
            f"199{uuid.uuid4().int % 10**8:08d}",
            voucher,
            cash,
        )
    return cid


async def test_historical_buyer_shopping_accrual_still_reversible(pool):
    from app.v2_rewards import reverse_v2_for_refund

    order_id = uuid.uuid4()
    refund_id = uuid.uuid4()
    buyer = await _seed_customer(pool, voucher=500)
    owner = await _seed_customer(pool, cash=438)
    async with pool.acquire() as conn:
        # v2 时期买家购物券 accrual：500 分，基数 5000
        await conn.execute(
            "INSERT INTO voucher_ledger (customer_id, kind, status, order_id, "
            "amount_cents, base_cents, balance_after_cents, idempotency_key) "
            "VALUES ($1, 'accrual', 'posted', $2, 500, 5000, 500, $3)",
            buyer,
            order_id,
            f"v2accrual:buyer:{order_id}",
        )
        # 园主代金券 accrual：438 分，基数 4380
        await conn.execute(
            "INSERT INTO cash_voucher_ledger (customer_id, kind, status, order_id, "
            "amount_cents, base_cents, balance_after_cents, idempotency_key) "
            "VALUES ($1, 'accrual', 'posted', $2, 438, 4380, 438, $3)",
            owner,
            order_id,
            f"v2accrual:owner:{order_id}",
        )

    result = await reverse_v2_for_refund(
        pool, refund_id=str(refund_id), order_id=str(order_id), refund_cents=5000
    )
    assert result["reversed"] is True
    assert result["buyer_amount_cents"] == 500
    assert result["owner_amount_cents"] == 438

    async with pool.acquire() as conn:
        buyer_balance = await conn.fetchval(
            'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', buyer
        )
        owner_balance = await conn.fetchval(
            'SELECT cash_voucher_balance_cents FROM "customer" WHERE id = $1', owner
        )
    assert buyer_balance == 0
    assert owner_balance == 0

    # 同一 refund 重复冲正：幂等，不再扣
    again = await reverse_v2_for_refund(
        pool, refund_id=str(refund_id), order_id=str(order_id), refund_cents=5000
    )
    assert again["buyer_amount_cents"] == 0
    assert again["owner_amount_cents"] == 0
    async with pool.acquire() as conn:
        buyer_balance = await conn.fetchval(
            'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', buyer
        )
    assert buyer_balance == 0
