import os

import pytest
from fastapi import HTTPException

from app.scale_pending import compute_amount_cents, price_matches

# ── 纯函数：计价 ──────────────────────────────────────────────────────────────


def test_weight_amount_matches_real_label():
    # 实物标签：土豆 300 分/斤、162 克、总价 0.97 元
    assert compute_amount_cents("weight", 300, weight_grams=162) == 97


def test_weight_amount_rounding():
    assert compute_amount_cents("weight", 600, weight_grams=250) == 300
    assert compute_amount_cents("weight", 100, weight_grams=1) == 0
    assert compute_amount_cents("weight", 100, weight_grams=3) == 1


def test_piece_amount():
    assert compute_amount_cents("piece", 250, quantity=3) == 750


def test_amount_rejects_missing_measure():
    with pytest.raises(ValueError):
        compute_amount_cents("weight", 300)
    with pytest.raises(ValueError):
        compute_amount_cents("weight", 300, weight_grams=0)
    with pytest.raises(ValueError):
        compute_amount_cents("piece", 300)


def test_price_matches_tolerance():
    assert price_matches(97, 97)
    assert price_matches(97, 99)
    assert not price_matches(97, 100)


# ── DB：入账幂等 / 作废 / 结算前置拦截（无 TEST_PG_DSN 时自动跳过） ──────────

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
    yield p
    await p.close()


async def _seed_variant(pool, sku=None, mode="weight", price=300):
    import uuid

    if sku is None:
        sku = f"VEG-T{uuid.uuid4().hex[:10]}"
    pid, vid = uuid.uuid4(), uuid.uuid4()
    slug = f"test-{uuid.uuid4().hex[:12]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) VALUES ($1, $2, $3, 'published')",
            pid,
            "土豆",
            slug,
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status, option_values) "
            "VALUES ($1, $2, $3, $4, $5, 'active', '{}'::jsonb)",
            vid,
            pid,
            sku,
            mode,
            price,
        )
    return vid, sku


@pytestmark_db
async def test_ingest_and_duplicate(pool):
    from app.scale_pending import ingest_pending_line

    _, sku = await _seed_variant(pool)
    data = {
        "transaction_id": "182-0-48-20261201194812",
        "sku_code": sku,
        "plu": "2011",
        "weight_grams": 162,
        "scale_total_cents": 97,
    }
    out = await ingest_pending_line(pool, data, "tester")
    assert out["duplicate"] is False
    assert out["amount_cents"] == 97
    assert out["price_match"] is True
    assert out["status"] == "pending"
    again = await ingest_pending_line(pool, data, "tester")
    assert again["duplicate"] is True
    assert again["id"] == out["id"]


@pytestmark_db
async def test_ingest_unknown_sku_404(pool):
    from app.scale_pending import ingest_pending_line

    with pytest.raises(HTTPException) as ei:
        await ingest_pending_line(
            pool,
            {
                "transaction_id": "t-x",
                "sku_code": "NOPE-001",
                "weight_grams": 100,
                "scale_total_cents": 10,
            },
            "tester",
        )
    assert ei.value.status_code == 404


@pytestmark_db
async def test_ingest_price_mismatch_flagged(pool):
    from app.scale_pending import ingest_pending_line

    _, sku = await _seed_variant(pool)
    out = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-mismatch",
            "sku_code": sku,
            "weight_grams": 162,
            "scale_total_cents": 150,
        },
        "tester",
    )
    assert out["price_match"] is False
    assert out["amount_cents"] == 97  # 以系统价为准


@pytestmark_db
async def test_void_line(pool):
    from app.scale_pending import ingest_pending_line, void_pending_line

    _, sku = await _seed_variant(pool)
    out = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-void",
            "sku_code": sku,
            "weight_grams": 100,
            "scale_total_cents": 60,
        },
        "tester",
    )
    voided = await void_pending_line(pool, out["id"])
    assert voided["status"] == "void"
    with pytest.raises(HTTPException):
        await void_pending_line(pool, out["id"])


@pytestmark_db
async def test_settle_without_batch_409(pool):
    from app.scale_pending import ingest_pending_line, settle_pending_lines

    _, sku = await _seed_variant(pool)
    out = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-settle",
            "sku_code": sku,
            "weight_grams": 162,
            "scale_total_cents": 97,
        },
        "tester",
    )
    with pytest.raises(HTTPException) as ei:
        await settle_pending_lines(pool, [out["id"]], 10000, None, "tester")
    assert ei.value.status_code == 409


@pytestmark_db
async def test_settle_happy_path_two_lines(pool):
    import uuid

    from app.scale_pending import ingest_pending_line, settle_pending_lines

    vid, sku = await _seed_variant(pool)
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
            "'https://video.example/b.mp4', 150, 300, 100, 0, 'passed', 'active')",
            bid,
            vid,
            lid,
            f"BATCH-{uuid.uuid4().hex[:10]}",
        )
    l1 = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-happy-1",
            "sku_code": sku,
            "weight_grams": 162,
            "scale_total_cents": 97,
        },
        "tester",
    )
    l2 = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-happy-2",
            "sku_code": sku,
            "weight_grams": 250,
            "scale_total_cents": 150,
        },
        "tester",
    )
    out = await settle_pending_lines(pool, [l1["id"], l2["id"]], 10000, None, "tester")
    assert out["total_cents"] == 247
    assert out["order_id"]
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT status, order_id FROM scale_pending_line WHERE id = ANY($1::uuid[])",
            [uuid.UUID(l1["id"]), uuid.UUID(l2["id"])],
        )
        assert all(r["status"] == "settled" for r in rows)
        assert all(str(r["order_id"]) == out["order_id"] for r in rows)
        stock = await conn.fetchval("SELECT stock_qty FROM inventory_batch WHERE id = $1", bid)
        assert stock == 98  # 两笔各扣 1 个计价单位（向上取整）


# ── 按件品汇总结算（2026-12-02 新增） ─────────────────────────────────────


async def _seed_batch(pool, vid, stock):
    import uuid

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
            "'https://video.example/b.mp4', 150, 300, $5, 0, 'passed', 'active')",
            bid,
            vid,
            lid,
            f"BATCH-{uuid.uuid4().hex[:10]}",
            stock,
        )
    return bid


@pytestmark_db
async def test_settle_piece_happy_path(pool):
    import uuid

    from app.scale_pending import ingest_pending_line, settle_pending_lines

    vid, sku = await _seed_variant(pool, mode="piece", price=600)
    bid = await _seed_batch(pool, vid, 10)
    line = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-piece-1",
            "sku_code": sku,
            "quantity": 3,
            "scale_total_cents": 1800,
        },
        "tester",
    )
    assert line["amount_cents"] == 1800
    out = await settle_pending_lines(pool, [line["id"]], 10000, None, "tester")
    assert out["total_cents"] == 1800
    assert out["order_id"]
    async with pool.acquire() as conn:
        status = await conn.fetchval(
            "SELECT status FROM scale_pending_line WHERE id = $1", uuid.UUID(line["id"])
        )
        assert status == "settled"
        stock = await conn.fetchval("SELECT stock_qty FROM inventory_batch WHERE id = $1", bid)
        assert stock == 7  # 按数量扣 3 件
        ol = await conn.fetchrow(
            "SELECT quantity, weight_grams FROM order_line_item WHERE order_id = $1",
            uuid.UUID(out["order_id"]),
        )
        assert ol["quantity"] == 3
        assert ol["weight_grams"] is None


@pytestmark_db
async def test_settle_mixed_weight_and_piece(pool):
    import uuid

    from app.scale_pending import ingest_pending_line, settle_pending_lines

    wvid, wsku = await _seed_variant(pool)
    wbid = await _seed_batch(pool, wvid, 100)
    pvid, psku = await _seed_variant(pool, mode="piece", price=600)
    pbid = await _seed_batch(pool, pvid, 10)
    l1 = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-mix-w",
            "sku_code": wsku,
            "weight_grams": 162,
            "scale_total_cents": 97,
        },
        "tester",
    )
    l2 = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-mix-p",
            "sku_code": psku,
            "quantity": 2,
            "scale_total_cents": 1200,
        },
        "tester",
    )
    out = await settle_pending_lines(pool, [l1["id"], l2["id"]], 10000, None, "tester")
    assert out["total_cents"] == 1297
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT status, order_id FROM scale_pending_line WHERE id = ANY($1::uuid[])",
            [uuid.UUID(l1["id"]), uuid.UUID(l2["id"])],
        )
        assert all(r["status"] == "settled" for r in rows)
        assert all(str(r["order_id"]) == out["order_id"] for r in rows)
        wstock = await conn.fetchval("SELECT stock_qty FROM inventory_batch WHERE id = $1", wbid)
        pstock = await conn.fetchval("SELECT stock_qty FROM inventory_batch WHERE id = $1", pbid)
        assert wstock == 99  # 称重扣 1 个计价单位
        assert pstock == 8  # 按件扣 2 件


@pytestmark_db
async def test_settle_piece_insufficient_stock_409(pool):
    import uuid

    from app.scale_pending import ingest_pending_line, settle_pending_lines

    vid, sku = await _seed_variant(pool, mode="piece", price=600)
    await _seed_batch(pool, vid, 3)
    line = await ingest_pending_line(
        pool,
        {
            "transaction_id": "t-piece-short",
            "sku_code": sku,
            "quantity": 5,
            "scale_total_cents": 3000,
        },
        "tester",
    )
    with pytest.raises(HTTPException) as ei:
        await settle_pending_lines(pool, [line["id"]], 10000, None, "tester")
    assert ei.value.status_code == 409
    async with pool.acquire() as conn:
        status = await conn.fetchval(
            "SELECT status FROM scale_pending_line WHERE id = $1", uuid.UUID(line["id"])
        )
        assert status == "pending"
