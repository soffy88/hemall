"""v2 注册礼购物券 DB 集成测试（需 TEST_PG_DSN）。

v3 C5（2026-12-03）：注册三重礼购物券由 5 元提额为 20 元（2000 分），
满 29 门槛与 7 天有效期不变；发放幂等（一人一次）。
v4（2026-12-04）：20 元拆为 4 张 5 元券逐张发放（独立账本行与幂等键）。
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.cangzhu import ensure_cangzhu_schema
from app.v2_gifts import (
    SIGNUP_GIFT_VOUCHER_CENTS,
    SIGNUP_GIFT_VOUCHER_COUNT,
    SIGNUP_GIFT_VOUCHER_EACH_CENTS,
    issue_signup_gift_voucher,
    signup_gift_status,
)
from app.v2_rewards import ensure_v2_schema

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def pool():
    from obase.persistence.pool import PgPool

    assert TEST_DSN is not None
    p = await PgPool.create(name="hemall_v2_gifts_test", dsn=TEST_DSN, min_size=1, max_size=5)
    await ensure_cangzhu_schema(p)
    await ensure_v2_schema(p)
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
            f"gift-{cid[:8]}@test.dev",
        )
    yield cid
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM voucher_ledger WHERE customer_id = $1", cid)
        await conn.execute('DELETE FROM "customer" WHERE id = $1', cid)


@needs_db
async def test_signup_gift_split_into_four_500_vouchers(pool, customer):
    # v4：总额仍 2000 分，拆 4 张 × 500 分；每张独立账本行/幂等键/7 天有效
    assert SIGNUP_GIFT_VOUCHER_CENTS == 2000
    assert SIGNUP_GIFT_VOUCHER_COUNT == 4
    assert SIGNUP_GIFT_VOUCHER_EACH_CENTS == 500
    async with pool.acquire() as conn:
        async with conn.transaction():
            issued = await issue_signup_gift_voucher(conn, customer)
            rows = await conn.fetch(
                "SELECT amount_cents, expires_at, idempotency_key FROM voucher_ledger "
                "WHERE customer_id = $1 ORDER BY idempotency_key",
                customer,
            )
            balance = await conn.fetchval(
                'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', customer
            )
    assert issued is True
    assert len(rows) == 4
    assert [int(r["amount_cents"]) for r in rows] == [500, 500, 500, 500]
    assert [r["idempotency_key"] for r in rows] == [
        f"v2gift:signup:{customer}:{i}" for i in (1, 2, 3, 4)
    ]
    assert int(balance) == 2000
    for r in rows:
        delta = r["expires_at"] - datetime.now(UTC)
        assert timedelta(days=6) < delta < timedelta(days=8)
    # 状态查询汇总四张券面额
    status = await signup_gift_status(pool, customer)
    assert status["voucher_cents"] == 2000


@needs_db
async def test_signup_gift_idempotent(pool, customer):
    async with pool.acquire() as conn:
        async with conn.transaction():
            first = await issue_signup_gift_voucher(conn, customer)
        async with conn.transaction():
            second = await issue_signup_gift_voucher(conn, customer)
        balance = await conn.fetchval(
            'SELECT voucher_balance_cents FROM "customer" WHERE id = $1', customer
        )
    assert first is True
    assert second is False
    assert int(balance) == 2000
    async with pool.acquire() as conn:
        row_count = await conn.fetchval(
            "SELECT COUNT(*) FROM voucher_ledger WHERE customer_id = $1", customer
        )
    assert int(row_count) == 4  # 重复发放不新增账本行
