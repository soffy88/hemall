"""v2 券到期执行 + 代金券抵扣 DB 集成测试（需 TEST_PG_DSN）。

覆盖 2026-12-01 补缺：购物券/代金券 FIFO 到期冲销（懒执行、幂等）、
发放写 expires_at（奖励 30 天 / 礼券 7 天）、代金券持有-核销-返还。
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.cangzhu import (
    _insert_ledger_row,
    ensure_cangzhu_schema,
    expire_voucher_balance,
    get_voucher_balance,
)
from app.v2_gifts import issue_signup_gift_voucher
from app.v2_rewards import (
    _accrue_shopping_voucher,
    accrue_cash_voucher,
    ensure_v2_schema,
    expire_cash_voucher_balance,
    finalize_cash_redemption,
    get_cash_voucher_balance,
    hold_cash_redemption,
    release_cash_redemption,
)

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def pool():
    from obase.persistence.pool import PgPool

    assert TEST_DSN is not None
    p = await PgPool.create(name="hemall_v2_expiry_test", dsn=TEST_DSN, min_size=1, max_size=5)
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
            f"exp-{cid[:8]}@test.dev",
        )
    yield cid
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM voucher_ledger WHERE customer_id = $1", cid)
        await conn.execute("DELETE FROM cash_voucher_ledger WHERE customer_id = $1", cid)
        await conn.execute('DELETE FROM "customer" WHERE id = $1', cid)


@needs_db
async def test_shopping_grant_writes_expiry(pool, customer):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _accrue_shopping_voucher(
                conn,
                customer_id=customer,
                order_id=str(uuid.uuid4()),
                amount_cents=1000,
                base_cents=5000,
                idempotency_key=f"test:accrual:{customer}",
                validity_days=30,
            )
            row = await conn.fetchrow(
                "SELECT expires_at FROM voucher_ledger WHERE customer_id = $1",
                customer,
            )
    delta = row["expires_at"] - datetime.now(UTC)
    assert timedelta(days=29) < delta < timedelta(days=31)


@needs_db
async def test_signup_gift_expires_in_7_days(pool, customer):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await issue_signup_gift_voucher(conn, customer)
            row = await conn.fetchrow(
                "SELECT expires_at FROM voucher_ledger WHERE customer_id = $1",
                customer,
            )
    delta = row["expires_at"] - datetime.now(UTC)
    assert timedelta(days=6) < delta < timedelta(days=8)


@needs_db
async def test_shopping_expiry_sweep_idempotent(pool, customer):
    past = datetime.now(UTC) - timedelta(days=1)
    grant_time = datetime.now(UTC) - timedelta(days=40)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                'UPDATE "customer" SET voucher_balance_cents = 800 WHERE id = $1',
                customer,
            )
            await _insert_ledger_row(
                conn,
                customer_id=customer,
                kind="accrual",
                status="posted",
                amount_cents=500,
                order_id=None,
                ref_id=None,
                base_cents=None,
                idempotency_key=f"test:old:{customer}",
                balance_after_cents=500,
                expires_at=past,
            )
            # 手工对齐 created_at 到 40 天前，保证 FIFO 时间口径真实
            await conn.execute(
                "UPDATE voucher_ledger SET created_at = $1 WHERE customer_id = $2",
                grant_time,
                customer,
            )
            await _insert_ledger_row(
                conn,
                customer_id=customer,
                kind="accrual",
                status="posted",
                amount_cents=300,
                order_id=None,
                ref_id=None,
                base_cents=None,
                idempotency_key=f"test:legacy:{customer}",
                balance_after_cents=800,
            )
            expired = await expire_voucher_balance(conn, customer)
            assert expired == 500  # 只有带到期日的 500 过期，无到期日的 300 不动
            assert await get_voucher_balance(conn, customer) == 300
            # 幂等：再跑一次为 0
            assert await expire_voucher_balance(conn, customer) == 0
            kinds = await conn.fetch(
                "SELECT kind, amount_cents FROM voucher_ledger "
                "WHERE customer_id = $1 AND kind = 'expiry'",
                customer,
            )
            assert len(kinds) == 1 and kinds[0]["amount_cents"] == -500


@needs_db
async def test_cash_expiry_sweep(pool, customer):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await accrue_cash_voucher(
                conn,
                customer_id=customer,
                order_id=None,
                amount_cents=1000,
                base_cents=None,
                idempotency_key=f"test:cash:{customer}",
            )
            # 把发放改为一年前发放、昨天到期
            await conn.execute(
                "UPDATE cash_voucher_ledger SET created_at = NOW() - INTERVAL '366 days',"
                " expires_at = NOW() - INTERVAL '1 day' WHERE customer_id = $1",
                customer,
            )
            expired = await expire_cash_voucher_balance(conn, customer)
            assert expired == 1000
            assert await get_cash_voucher_balance(conn, customer) == 0
            assert await expire_cash_voucher_balance(conn, customer) == 0


@needs_db
async def test_cash_redemption_hold_finalize_release(pool, customer):
    order_a = str(uuid.uuid4())
    order_b = str(uuid.uuid4())
    async with pool.acquire() as conn:
        async with conn.transaction():
            await accrue_cash_voucher(
                conn,
                customer_id=customer,
                order_id=None,
                amount_cents=1000,
                base_cents=None,
                idempotency_key=f"test:cash2:{customer}",
            )
            await hold_cash_redemption(
                conn, customer_id=customer, order_id=order_a, amount_cents=400
            )
            assert await get_cash_voucher_balance(conn, customer) == 600
    assert await finalize_cash_redemption(pool, order_a)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await hold_cash_redemption(
                conn, customer_id=customer, order_id=order_b, amount_cents=250
            )
            assert await get_cash_voucher_balance(conn, customer) == 350
    assert await release_cash_redemption(pool, order_b)
    async with pool.acquire() as conn:
        assert await get_cash_voucher_balance(conn, customer) == 600
    # 重复 finalize/release 幂等
    assert not await finalize_cash_redemption(pool, order_a)
    assert not await release_cash_redemption(pool, order_b)


@needs_db
async def test_cash_hold_insufficient_balance_raises(pool, customer):
    async with pool.acquire() as conn:
        async with conn.transaction():
            await accrue_cash_voucher(
                conn,
                customer_id=customer,
                order_id=None,
                amount_cents=100,
                base_cents=None,
                idempotency_key=f"test:cash3:{customer}",
            )
            with pytest.raises(ValueError):
                await hold_cash_redemption(
                    conn,
                    customer_id=customer,
                    order_id=str(uuid.uuid4()),
                    amount_cents=200,
                )
