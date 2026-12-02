"""秤旁扫码入账（POST /admin/scale/pending-lines/by-barcode 的核心）。

桥以 evdev 直读 USB 扫码器，扫包装品条码 → ingest_scan_line 按条码
查 product_variant.barcode → 按件 ×1 入待结算池。DB 测试无
TEST_PG_DSN 时自动跳过（与 test_scale_pending 同口径）。
"""

import os
import uuid

import pytest
from fastapi import HTTPException

from app.scale_pending import ingest_scan_line

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    from app.scale_claims import ensure_claims_schema
    from app.scale_pending import ensure_table

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
        await ensure_table(conn)
        await ensure_claims_schema(conn)
    yield p
    await p.close()


async def _seed_variant(pool, barcode, mode="piece", price=250):
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku = f"PKG-T{uuid.uuid4().hex[:10]}"
    slug = f"test-{uuid.uuid4().hex[:12]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) VALUES ($1, $2, $3, 'published')",
            pid,
            "包装品",
            slug,
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status, option_values, barcode) "
            "VALUES ($1, $2, $3, $4, $5, 'active', '{}'::jsonb, $6)",
            vid,
            pid,
            sku,
            mode,
            price,
            barcode,
        )
    return sku


@pytestmark_db
async def test_scan_piece_creates_pending_line(pool):
    barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    sku = await _seed_variant(pool, barcode, price=250)
    out = await ingest_scan_line(pool, barcode, "scan-t1", "bridge@test")
    assert out["duplicate"] is False
    assert out["sku_code"] == sku
    assert out["quantity"] == 1
    assert out["amount_cents"] == 250
    assert out["price_match"] is True
    assert out["barcode"] == barcode
    assert out["status"] == "pending"


@pytestmark_db
async def test_scan_duplicate_transaction_is_idempotent(pool):
    barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    await _seed_variant(pool, barcode)
    first = await ingest_scan_line(pool, barcode, "scan-dup", "bridge@test")
    second = await ingest_scan_line(pool, barcode, "scan-dup", "bridge@test")
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["id"] == first["id"]
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM scale_pending_line")
    assert n == 1


@pytestmark_db
async def test_scan_two_transactions_count_twice(pool):
    barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    await _seed_variant(pool, barcode, price=100)
    await ingest_scan_line(pool, barcode, "scan-a", "bridge@test")
    await ingest_scan_line(pool, barcode, "scan-b", "bridge@test")
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM scale_pending_line")
        total = await conn.fetchval("SELECT sum(amount_cents) FROM scale_pending_line")
    assert n == 2
    assert total == 200


@pytestmark_db
async def test_scan_unknown_barcode_404(pool):
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, "6900000000000", "scan-x", "bridge@test")
    assert ei.value.status_code == 404


@pytestmark_db
async def test_scan_weight_variant_rejected(pool):
    barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    await _seed_variant(pool, barcode, mode="weight", price=300)
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, barcode, "scan-w", "bridge@test")
    assert ei.value.status_code == 422


@pytestmark_db
async def test_scan_unpriced_variant_rejected(pool):
    barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    await _seed_variant(pool, barcode, price=0)
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, barcode, "scan-p", "bridge@test")
    assert ei.value.status_code == 422


@pytestmark_db
async def test_scan_empty_barcode_rejected(pool):
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, "  ", "scan-e", "bridge@test")
    assert ei.value.status_code == 422
