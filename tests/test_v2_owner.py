"""v2 园主年费 DB 集成测试（需 TEST_PG_DSN）。

v3 C7（2026-12-03）：首批仅前 5 名免年费，第 6 名起 599 元/年
（59900 分）；v4（2026-12-04）：首批名额 20 → 10 名，满额后候补。
冷静期退费按实缴：fee=0 退 0、fee=599
退 59900。
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from app.v2_owner import (
    OWNER_FEE_CENTS,
    activate_owner,
    cancel_within_cooling_off,
    ensure_v2_owner_schema,
)

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def pool():
    from obase.persistence.pool import PgPool

    assert TEST_DSN is not None
    p = await PgPool.create(name="hemall_v2_owner_test", dsn=TEST_DSN, min_size=1, max_size=10)
    await ensure_v2_owner_schema(p)
    async with p.acquire() as conn:
        await conn.execute("DELETE FROM garden_owner")
    try:
        yield p
    finally:
        async with p.acquire() as conn:
            await conn.execute("DELETE FROM garden_owner")
        await p.close()


async def _customer(pool) -> str:
    cid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, status, created_at, updated_at)'
            " VALUES ($1, $2, 'active', NOW(), NOW())",
            cid,
            f"owner-{cid[:8]}@test.dev",
        )
    return cid


async def _fee_of(pool, customer_id: str) -> int:
    async with pool.acquire() as conn:
        return int(
            await conn.fetchval(
                "SELECT fee_cents FROM garden_owner WHERE customer_id = $1", customer_id
            )
        )


@needs_db
async def test_first_five_free_then_599(pool):
    ids = [await _customer(pool) for _ in range(7)]
    fees = []
    for cid in ids:
        out = await activate_owner(pool, customer_id=cid)
        assert out["status"] == "active"
        fees.append(await _fee_of(pool, cid))
    assert fees == [0, 0, 0, 0, 0, OWNER_FEE_CENTS, OWNER_FEE_CENTS]
    assert OWNER_FEE_CENTS == 59900


@needs_db
async def test_concurrent_activation_free_slots_exactly_five(pool):
    ids = [await _customer(pool) for _ in range(8)]
    results = await asyncio.gather(
        *(activate_owner(pool, customer_id=cid) for cid in ids)
    )
    assert all(r["status"] == "active" for r in results)
    fees = [await _fee_of(pool, cid) for cid in ids]
    assert fees.count(0) == 5
    assert fees.count(OWNER_FEE_CENTS) == 3


@needs_db
async def test_waitlist_after_cap(pool):
    # v4：首批 cap = 10，第 10 名 active、第 11 名起候补
    from app.v2_owner import OWNER_FIRST_BATCH_CAP

    assert OWNER_FIRST_BATCH_CAP == 10
    ids = [await _customer(pool) for _ in range(11)]
    results = [await activate_owner(pool, customer_id=cid) for cid in ids]
    assert all(r["status"] == "active" for r in results[:10])
    assert results[10]["status"] == "waitlisted"
    assert await _fee_of(pool, ids[-1]) == 0


@needs_db
async def test_cooling_off_refund_by_amount_paid(pool):
    free_ids = [await _customer(pool) for _ in range(5)]
    for cid in free_ids:
        await activate_owner(pool, customer_id=cid)
    paid_id = await _customer(pool)
    await activate_owner(pool, customer_id=paid_id)

    out_paid = await cancel_within_cooling_off(pool, customer_id=paid_id)
    assert out_paid["status"] == "refunded"
    assert out_paid["refund_cents"] == OWNER_FEE_CENTS

    out_free = await cancel_within_cooling_off(pool, customer_id=free_ids[0])
    assert out_free["status"] == "refunded"
    assert out_free["refund_cents"] == 0
