"""注册抽奖（app.v2_lottery，R8 预热定版）— DB 集成测试。

覆盖：注册机会惰性补发幂等、状态口径（五档奖池/概率和 10000bp）、
券奖抽奖入账（余额+账本+30 天过期）、机会耗尽拒绝、活动未开放拒绝、
实物奖库存扣减与待领取、实物售罄自动降档五等券并记录替代来源、
默认概率分布冒烟。另含一条 HTTP 端到端（注册→状态→抽奖→再抽被拒）。

需真实 Postgres（TEST_PG_DSN），否则跳过。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

pytestmark = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    from app.v2_lottery import ensure_lottery_schema

    p = await asyncpg.create_pool(dsn=TEST_DSN)
    async with p.acquire() as conn:
        await conn.execute(
            "DROP TABLE IF EXISTS lottery_draw, lottery_chance, lottery_prize, lottery_config"
        )
        await ensure_lottery_schema(conn)
        # 测试内把活动窗口打开（种子默认 12-05~12-14，运行日不定）
        await conn.execute(
            "UPDATE lottery_config SET starts_at = now() - interval '1 day', "
            "ends_at = now() + interval '1 day' WHERE id = 1"
        )
    yield p
    await p.close()


async def _seed_customer(pool) -> str:
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents) "
            "VALUES ($1, $2, $3, '抽奖测试会员', 'active', 0, 0)",
            cid,
            f"lot-{uuid.uuid4().hex[:10]}@example.invalid",
            f"199{uuid.uuid4().int % 10**8:08d}",
        )
    return str(cid)


async def _set_bp(pool, bp_by_tier: dict[int, int]) -> None:
    async with pool.acquire() as conn:
        for tier in range(1, 6):
            await conn.execute(
                "UPDATE lottery_prize SET probability_bp = $2 WHERE tier = $1",
                tier,
                bp_by_tier.get(tier, 0),
            )


async def _voucher_balance(pool, customer_id: str) -> int:
    async with pool.acquire() as conn:
        return int(
            await conn.fetchval(
                'SELECT voucher_balance_cents FROM "customer" WHERE id = $1',
                uuid.UUID(customer_id),
            )
            or 0
        )


async def test_status_seeds_prizes_and_signup_chance(pool):
    from app.v2_lottery import get_lottery_status

    cid = await _seed_customer(pool)
    status = await get_lottery_status(pool, cid)
    assert status["campaign"]["open_now"] is True
    assert status["chances_left"] == 1
    assert [p["tier"] for p in status["prizes"]] == [1, 2, 3, 4, 5]
    assert sum(p["probability_bp"] for p in status["prizes"]) == 10000
    # 惰性补发幂等：再查仍是 1 次
    status2 = await get_lottery_status(pool, cid)
    assert status2["chances_left"] == 1
    assert status2["draws"] == []


async def test_draw_voucher_prize_credits_balance_with_30d_expiry(pool):
    from app.v2_lottery import LotteryError, get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    await _set_bp(pool, {5: 10000})
    await get_lottery_status(pool, cid)  # 触发机会补发
    draw = await perform_draw(pool, cid)
    assert draw["prize_tier"] == 5
    assert draw["prize_kind"] == "shopping_voucher"
    assert draw["redemption_status"] == "not_applicable"
    assert await _voucher_balance(pool, cid) == 500

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT amount_cents, expires_at FROM voucher_ledger WHERE idempotency_key = $1",
            f"lottery:draw:{draw['id']}",
        )
    assert row is not None and row["amount_cents"] == 500
    delta = row["expires_at"] - datetime.now(UTC)
    assert timedelta(days=29) < delta < timedelta(days=31)

    # 机会已耗尽
    with pytest.raises(LotteryError) as exc:
        await perform_draw(pool, cid)
    assert exc.value.code == "no_chance"


async def test_draw_rejected_outside_window(pool):
    from app.v2_lottery import LotteryError, get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    await get_lottery_status(pool, cid)
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE lottery_config SET ends_at = now() - interval '1 hour' WHERE id = 1"
        )
    with pytest.raises(LotteryError) as exc:
        await perform_draw(pool, cid)
    assert exc.value.code == "lottery_not_open"


async def test_physical_draw_decrements_stock_and_pending(pool):
    from app.v2_lottery import get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    await _set_bp(pool, {2: 10000})
    async with pool.acquire() as conn:
        await conn.execute("UPDATE lottery_prize SET stock_remaining = 2 WHERE tier = 2")
    await get_lottery_status(pool, cid)
    draw = await perform_draw(pool, cid)
    assert draw["prize_tier"] == 2
    assert draw["redemption_status"] == "pending"
    assert draw["substituted_from_prize_id"] is None
    assert await _voucher_balance(pool, cid) == 0
    async with pool.acquire() as conn:
        stock = await conn.fetchval("SELECT stock_remaining FROM lottery_prize WHERE tier = 2")
    assert stock == 1


async def test_soldout_physical_substitutes_to_fallback_voucher(pool):
    from app.v2_lottery import get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    await _set_bp(pool, {2: 10000})
    async with pool.acquire() as conn:
        await conn.execute("UPDATE lottery_prize SET stock_remaining = 0 WHERE tier = 2")
        eggs_id = await conn.fetchval("SELECT id FROM lottery_prize WHERE tier = 2")
    await get_lottery_status(pool, cid)
    draw = await perform_draw(pool, cid)
    assert draw["prize_tier"] == 5
    assert draw["prize_kind"] == "shopping_voucher"
    assert str(draw["substituted_from_prize_id"]) == str(eggs_id)
    assert await _voucher_balance(pool, cid) == 500


async def test_default_distribution_smoke(pool):
    from app.v2_lottery import perform_draw

    cid = await _seed_customer(pool)
    async with pool.acquire() as conn:
        for _ in range(200):
            await conn.execute(
                "INSERT INTO lottery_chance (customer_id, source) VALUES ($1, 'admin')",
                uuid.UUID(cid),
            )
    tiers = [(await perform_draw(pool, cid))["prize_tier"] for _ in range(200)]
    counts = {t: tiers.count(t) for t in range(1, 6)}
    assert all(c >= 1 for c in counts.values()), counts
    assert counts[5] > counts[1], counts


# ── HTTP 端到端 ───────────────────────────────────────────────────────────


def _run(coro):
    return asyncio.run(coro)


def _current_consent_version() -> str:
    from app.compliance import load_manifest
    from app.config import Settings

    return load_manifest(Settings())["consent_version"]


CONSENT = {
    "privacy_consent": True,
    "terms_consent": True,
    "consent_version": _current_consent_version(),
}


@pytest.fixture
def db_client(monkeypatch):
    monkeypatch.setenv("HEMALL_PG_DSN", TEST_DSN)
    monkeypatch.setenv(
        "HEMALL_REDIS_URL",
        os.environ.get("HEMALL_REDIS_URL", "redis://127.0.0.1:56379/0"),
    )
    from app.deps import get_settings

    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()
    with TestClient(app) as c:
        if c.get("/health/ready").json()["checks"]["database"]["status"] != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")
        yield c
    get_settings.cache_clear()


def test_http_register_status_draw_flow(db_client):
    email = f"lot-http-{uuid.uuid4().hex[:10]}@example.com"
    r = db_client.post(
        "/auth/customer/register",
        json={
            "email": email,
            "password": "LotteryTest123",
            "name": "抽奖HTTP",
            **CONSENT,
        },
    )
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    r = db_client.get("/store/lottery/status", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["chances_left"] == 1
    assert len(body["prizes"]) == 5

    # 开窗（种子窗口 12-05~12-14，运行日不定）
    async def _open_window():
        import asyncpg

        conn = await asyncpg.connect(TEST_DSN)
        try:
            await conn.execute(
                "UPDATE lottery_config SET starts_at = now() - interval '1 day', "
                "ends_at = now() + interval '1 day' WHERE id = 1"
            )
        finally:
            await conn.close()

    _run(_open_window())

    r = db_client.post("/store/lottery/draw", headers=headers)
    assert r.status_code == 200, r.text
    draw = r.json()["draw"]
    assert draw["prize_tier"] in (1, 2, 3, 4, 5)

    r = db_client.post("/store/lottery/draw", headers=headers)
    assert r.status_code == 400, r.text

    r = db_client.get("/store/lottery/status", headers=headers)
    assert r.json()["chances_left"] == 0
    assert len(r.json()["draws"]) == 1
