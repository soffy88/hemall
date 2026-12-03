"""线下柜台会员结算（2026-12-02）：会员价/购物券/代金券/返券 + 支付方式。

通过秤入账汇总结算（settle_pending_lines）驱动整条柜台建单链：
pending line → counter_ticket → _create_counter_order（会员折扣）→
counter_settlement（应付口径）→ settle_counter_rewards（园主返代金券）。

金额口径（场景 A）：3000 分/斤、成本 2000 分/斤（毛利 33% → v3 ≥25%
档 10%）；1000 克 → 标价 6000；会员价 −120；购物券 −1000（满 29 可用）；
代金券 −500；应付 4380。返券基数 4380 → 10% = 438（园主代金券）。
会员自购不再返购物券（v3 C1），买家仅得首单裂变券 300。
"""

import os
import uuid

import pytest
from fastapi import HTTPException

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    from app.scale_pending import ensure_table
    from app.v2_owner import ensure_v2_owner_schema

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
        await ensure_table(conn)
    await ensure_v2_owner_schema(p)
    yield p
    await p.close()


async def _seed_variant(pool, price=3000, cost=2000):
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku = f"VEG-T{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status, cost_price_cents) "
            "VALUES ($1, $2, $3, 'published', $4)",
            pid,
            "测试土豆",
            f"test-{uuid.uuid4().hex[:12]}",
            cost,
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status, option_values) "
            "VALUES ($1, $2, $3, 'weight', $4, 'active', '{}'::jsonb)",
            vid,
            pid,
            sku,
            price,
        )
    return vid, sku


async def _seed_batch(pool, vid, stock=100):
    lid, bid = uuid.uuid4(), uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO stock_location (id, name, region_code, host_id, address, "
            "lat, lng, status) VALUES ($1, $2, 'cn-east', 'host-t', '测试仓', "
            "31.0, 121.0, 'active')",
            lid,
            f"loc_{uuid.uuid4().hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no, "
            "video_url, cost_price_cents, retail_price_cents, stock_qty, "
            "reserved_qty, inspection_status, status) VALUES ($1, $2, $3, $4, "
            "'https://video.example/b.mp4', 2000, 3000, $5, 0, 'passed', 'active')",
            bid,
            vid,
            lid,
            f"BATCH-{uuid.uuid4().hex[:10]}",
            stock,
        )
    return bid


async def _seed_customer(pool, *, phone, voucher=0, cash=0, invited_by=None):
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents, invited_by) "
            "VALUES ($1, $2, $3, $4, 'active', $5, $6, $7)",
            cid,
            f"t-{uuid.uuid4().hex[:10]}@example.invalid",
            phone,
            "测试会员",
            voucher,
            cash,
            invited_by,
        )
    return cid


async def _seed_owner(pool, customer_id):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO garden_owner (customer_id, status, fee_cents, expires_at) "
            "VALUES ($1, 'active', 0, NOW() + INTERVAL '1 year')",
            customer_id,
        )


async def _ingest(pool, sku, grams, total):
    from app.scale_pending import ingest_pending_line

    return await ingest_pending_line(
        pool,
        {
            "transaction_id": f"182-0-48-{uuid.uuid4().hex[:12]}",
            "sku_code": sku,
            "plu": "2011",
            "weight_grams": grams,
            "scale_total_cents": total,
        },
        "tester",
    )


async def _fetch_one(pool, sql, *args):
    async with pool.acquire() as conn:
        return await conn.fetchrow(sql, *args)


# ── 纯函数：手机号解析的空值口径 ──────────────────────────────────────


async def test_resolve_phone_blank(pool):
    from app.counter_member import resolve_customer_by_phone

    async with pool.acquire() as conn:
        assert await resolve_customer_by_phone(conn, "  ") is None
        assert await resolve_customer_by_phone(conn, "19999999999") is None


# ── 场景 A：会员全链路（会员价 + 购物券 + 代金券 + 园主返券） ──────────


@pytestmark_db
async def test_member_settle_full_chain(pool):
    from app.counter_member import settle_counter_rewards
    from app.scale_pending import settle_pending_lines

    vid, sku = await _seed_variant(pool)
    await _seed_batch(pool, vid)
    owner = await _seed_customer(pool, phone=f"199{uuid.uuid4().int % 10**8:08d}")
    await _seed_owner(pool, owner)
    phone = f"198{uuid.uuid4().int % 10**8:08d}"
    buyer = await _seed_customer(pool, phone=phone, voucher=1000, cash=500, invited_by=owner)
    line = await _ingest(pool, sku, 1000, 6000)

    result = await settle_pending_lines(
        pool,
        [line["id"]],
        4500,  # 现金介于应付与标价之间：按应付校验应通过
        None,
        "tester",
        customer_phone=phone,
    )
    assert result["total_cents"] == 6000
    assert result["discount_cents"] == 1620
    assert result["payable_cents"] == 4380
    assert result["customer_id"] == str(buyer)

    order = await _fetch_one(
        pool,
        "SELECT * FROM customer_order WHERE id = $1",
        uuid.UUID(result["order_id"]),
    )
    assert order["discount_kind"] == "member+voucher"
    assert order["voucher_redeemed_cents"] == 1000
    assert order["cash_voucher_redeemed_cents"] == 500
    assert order["grand_total_cents"] == 4380

    settlement = await _fetch_one(
        pool,
        "SELECT * FROM counter_settlement WHERE ticket_id = $1",
        uuid.UUID(result["ticket_id"]),
    )
    assert settlement["method"] == "cash"
    assert settlement["amount_due_cents"] == 4380
    assert settlement["amount_received_cents"] == 4500
    assert settlement["change_cents"] == 120

    buyer_row = await _fetch_one(pool, 'SELECT * FROM "customer" WHERE id = $1', buyer)
    assert buyer_row["voucher_balance_cents"] == 0
    assert buyer_row["cash_voucher_balance_cents"] == 0

    redemption = await _fetch_one(
        pool,
        "SELECT * FROM voucher_ledger WHERE order_id = $1 AND kind = 'redemption'",
        uuid.UUID(result["order_id"]),
    )
    assert redemption["amount_cents"] == -1000
    assert redemption["status"] == "posted"  # 柜台落单即核销

    rewards = await settle_counter_rewards(pool, result["order_id"])
    assert rewards["settled"] is True
    assert rewards["buyer_amount_cents"] == 0  # v3：会员自购不返购物券
    assert rewards["owner_recorded"] is True

    buyer_after = await _fetch_one(pool, 'SELECT * FROM "customer" WHERE id = $1', buyer)
    # v3：无消费返购物券，仅 300 首单裂变券
    assert buyer_after["voucher_balance_cents"] == 300
    owner_after = await _fetch_one(pool, 'SELECT * FROM "customer" WHERE id = $1', owner)
    assert owner_after["cash_voucher_balance_cents"] == 438


# ── 场景 B：散客微信记账（无折扣，应付 = 标价） ───────────────────────


@pytestmark_db
async def test_walkin_wechat_settle(pool):
    from app.scale_pending import settle_pending_lines

    vid, sku = await _seed_variant(pool)
    await _seed_batch(pool, vid)
    line = await _ingest(pool, sku, 1000, 6000)

    result = await settle_pending_lines(
        pool,
        [line["id"]],
        0,
        None,
        "tester",
        payment_method="wechat",
    )
    assert result["payable_cents"] == 6000
    assert result["discount_cents"] == 0
    settlement = await _fetch_one(
        pool,
        "SELECT * FROM counter_settlement WHERE ticket_id = $1",
        uuid.UUID(result["ticket_id"]),
    )
    assert settlement["method"] == "wechat"
    assert settlement["amount_due_cents"] == 6000
    assert settlement["amount_received_cents"] == 6000
    assert settlement["change_cents"] == 0


# ── 场景 C：小额单购物券不可用（满 29 门槛），只有会员价 ──────────────


@pytestmark_db
async def test_member_small_order_voucher_blocked(pool):
    from app.scale_pending import settle_pending_lines

    vid, sku = await _seed_variant(pool)
    await _seed_batch(pool, vid)
    phone = f"197{uuid.uuid4().int % 10**8:08d}"
    await _seed_customer(pool, phone=phone, voucher=1000)
    line = await _ingest(pool, sku, 400, 2400)

    result = await settle_pending_lines(
        pool,
        [line["id"]],
        2352,
        None,
        "tester",
        customer_phone=phone,
    )
    # 会员价 2400 × 2% = 48；会员价后 2352 < 2900，购物券不可用
    assert result["discount_cents"] == 48
    assert result["payable_cents"] == 2352
    order = await _fetch_one(
        pool,
        "SELECT * FROM customer_order WHERE id = $1",
        uuid.UUID(result["order_id"]),
    )
    assert order["discount_kind"] == "member"
    assert order["voucher_redeemed_cents"] == 0


# ── 场景 D：手机号异常（查无此人 / 与 customer_id 冲突） ──────────────


@pytestmark_db
async def test_member_phone_errors(pool):
    from app.scale_pending import settle_pending_lines

    vid, sku = await _seed_variant(pool)
    await _seed_batch(pool, vid)
    line = await _ingest(pool, sku, 1000, 6000)

    with pytest.raises(HTTPException) as ei:
        await settle_pending_lines(
            pool,
            [line["id"]],
            6000,
            None,
            "tester",
            customer_phone="19900000000",
        )
    assert ei.value.status_code == 422

    phone = f"196{uuid.uuid4().int % 10**8:08d}"
    member = await _seed_customer(pool, phone=phone)
    other = await _seed_customer(pool, phone=f"195{uuid.uuid4().int % 10**8:08d}")
    with pytest.raises(HTTPException) as ei:
        await settle_pending_lines(
            pool,
            [line["id"]],
            6000,
            str(other),
            "tester",
            customer_phone=phone,
        )
    assert ei.value.status_code == 422
    assert str(member) != str(other)


# ── 场景 E：会员现金不足应付 → 整笔回滚，待结算行保持 pending ────────


@pytestmark_db
async def test_member_cash_short_rolls_back(pool):
    from app.scale_pending import settle_pending_lines

    vid, sku = await _seed_variant(pool)
    await _seed_batch(pool, vid)
    phone = f"194{uuid.uuid4().int % 10**8:08d}"
    await _seed_customer(pool, phone=phone, voucher=1000, cash=500)
    line = await _ingest(pool, sku, 1000, 6000)

    with pytest.raises(HTTPException) as ei:
        await settle_pending_lines(
            pool,
            [line["id"]],
            4000,  # 低于应付 4380
            None,
            "tester",
            customer_phone=phone,
        )
    assert ei.value.status_code == 400
    row = await _fetch_one(
        pool, "SELECT * FROM scale_pending_line WHERE id = $1", uuid.UUID(line["id"])
    )
    assert row["status"] == "pending"
