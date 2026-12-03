"""v3 可选注册礼包 DB 集成测试（需 TEST_PG_DSN）。

C6（2026-12-03）：200 元一份、每人限购 1 份；柜台记账售卖成功后发
200 元购物券（30 天有效、幂等键 regpack:<customer_id>、metadata 标
来源）+ 生成实物待领取记录；领取核销 pending → claimed。
v4（2026-12-04）：实物由「大米一包」改为鲜米 50 斤 + 花生油 5 升
双项（rice_status / oil_status 独立状态、分别核销）。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.cangzhu import ensure_cangzhu_schema
from app.v2_regpack import (
    claim_regpack_oil,
    claim_regpack_rice,
    ensure_v2_regpack_schema,
    regpack_status,
    sell_regpack,
)
from app.v2_rewards import ensure_v2_schema

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def pool():
    from obase.persistence.pool import PgPool

    assert TEST_DSN is not None
    p = await PgPool.create(name="hemall_v2_regpack_test", dsn=TEST_DSN, min_size=1, max_size=5)
    await ensure_cangzhu_schema(p)
    await ensure_v2_schema(p)
    await ensure_v2_regpack_schema(p)
    try:
        yield p
    finally:
        await p.close()


@pytest.fixture
async def customer(pool):
    cid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, status, created_at, updated_at)'
            " VALUES ($1, $2, 'active', NOW(), NOW())",
            cid,
            f"pack-{cid[:8]}@test.dev",
        )
    yield cid
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM registration_pack WHERE customer_id = $1", cid)
        await conn.execute("DELETE FROM voucher_ledger WHERE customer_id = $1", cid)
        await conn.execute('DELETE FROM "customer" WHERE id = $1', cid)


@needs_db
async def test_sell_issues_voucher_and_rice_pending(pool, customer):
    out = await sell_regpack(pool, customer_id=customer, payment_method="wechat")
    assert out["purchased"] is True
    assert out["price_cents"] == 20000
    assert out["payment_method"] == "wechat"
    assert out["rice_status"] == "pending"
    assert out["oil_status"] == "pending"
    assert out["voucher_cents"] == 20000

    async with pool.acquire() as conn:
        balance = await conn.fetchval(
            'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', customer
        )
        row = await conn.fetchrow(
            "SELECT amount_cents, expires_at, metadata FROM voucher_ledger "
            "WHERE idempotency_key = $1",
            f"regpack:{customer}",
        )
    assert int(balance) == 20000
    assert int(row["amount_cents"]) == 20000
    meta = row["metadata"]
    if isinstance(meta, str):
        meta = json.loads(meta)
    assert meta.get("source") == "registration_pack"
    delta = row["expires_at"] - datetime.now(UTC)
    assert timedelta(days=29) < delta < timedelta(days=31)

    status = await regpack_status(pool, customer)
    assert status["purchased"] is True
    assert status["rice_status"] == "pending"
    assert status["oil_status"] == "pending"


@needs_db
async def test_sell_twice_rejected_and_no_double_voucher(pool, customer):
    await sell_regpack(pool, customer_id=customer, payment_method="cash")
    with pytest.raises(ValueError, match="already purchased"):
        await sell_regpack(pool, customer_id=customer, payment_method="cash")
    async with pool.acquire() as conn:
        balance = await conn.fetchval(
            'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', customer
        )
    assert int(balance) == 20000


@needs_db
async def test_sell_invalid_payment_method(pool, customer):
    with pytest.raises(ValueError, match="invalid payment_method"):
        await sell_regpack(pool, customer_id=customer, payment_method="bitcoin")
    status = await regpack_status(pool, customer)
    assert status["purchased"] is False


@needs_db
async def test_claim_rice_flow(pool, customer):
    status = await regpack_status(pool, customer)
    assert status["purchased"] is False

    with pytest.raises(ValueError, match="not purchased"):
        await claim_regpack_rice(pool, customer_id=customer)

    await sell_regpack(pool, customer_id=customer, payment_method="alipay")
    out = await claim_regpack_rice(pool, customer_id=customer)
    assert out["rice_status"] == "claimed"
    assert out["claimed_at"] is not None

    with pytest.raises(ValueError, match="already claimed"):
        await claim_regpack_rice(pool, customer_id=customer)


@needs_db
async def test_claim_oil_independent_from_rice(pool, customer):
    # v4：花生油与鲜米独立核销——领油不影响鲜米状态，反之亦然
    with pytest.raises(ValueError, match="not purchased"):
        await claim_regpack_oil(pool, customer_id=customer)

    await sell_regpack(pool, customer_id=customer, payment_method="wechat")
    out = await claim_regpack_oil(pool, customer_id=customer)
    assert out["oil_status"] == "claimed"
    assert out["oil_claimed_at"] is not None
    assert out["rice_status"] == "pending"

    with pytest.raises(ValueError, match="already claimed"):
        await claim_regpack_oil(pool, customer_id=customer)

    out = await claim_regpack_rice(pool, customer_id=customer)
    assert out["rice_status"] == "claimed"
    assert out["oil_status"] == "claimed"

    status = await regpack_status(pool, customer)
    assert status["rice_status"] == "claimed"
    assert status["oil_status"] == "claimed"
