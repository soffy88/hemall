"""预包装标记 + 预包装模式 + 扫称重标签勾中（DB 测试，无 DSN 跳过）。"""

import os
import uuid

import pytest
from fastapi import HTTPException

from app.scale_barcode import gs1_check_digit
from app.scale_pending import (
    get_prepack_mode,
    ingest_pending_line,
    ingest_scan_line,
    set_line_prepackaged,
    set_prepack_mode,
)

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")
pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture()
async def pool():
    import asyncpg

    from app.scale_pending import ensure_table

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
        await conn.execute("DROP TABLE IF EXISTS scale_prepack_mode")
        await conn.execute("DROP TABLE IF EXISTS scale_label_item_map")
        await ensure_table(conn)
    yield p
    await p.close()


async def _seed_weight(pool, price=350):
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku = f"VEG-T{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) VALUES ($1,$2,$3,'published')",
            pid, "西红柿", f"test-{uuid.uuid4().hex[:12]}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode,"
            " unit_price_cents, status, option_values)"
            " VALUES ($1,$2,$3,'weight',$4,'active','{}'::jsonb)",
            vid, pid, sku, price,
        )
    return sku


def _label_code(item_code, total_cents, weight_g):
    body = f"2{item_code}{total_cents:05d}{weight_g:05d}"
    return body + str(gs1_check_digit(body))


async def _ingest(pool, sku, tx, weight=600, total=420):
    return await ingest_pending_line(
        pool,
        {"transaction_id": tx, "sku_code": sku, "plu": "2005",
         "scale_total_cents": total, "weight_grams": weight},
        "test@x",
    )


@pytestmark_db
async def test_mode_on_marks_new_weight_lines(pool):
    sku = await _seed_weight(pool)
    normal = await _ingest(pool, sku, "pp-1")
    assert normal["is_prepackaged"] is False
    await set_prepack_mode(pool, True, "test@x")
    assert (await get_prepack_mode(pool))["enabled"] is True
    packed = await _ingest(pool, sku, "pp-2")
    assert packed["is_prepackaged"] is True
    await set_prepack_mode(pool, False, "test@x")
    after = await _ingest(pool, sku, "pp-3")
    assert after["is_prepackaged"] is False


@pytestmark_db
async def test_mark_and_unmark_line(pool):
    sku = await _seed_weight(pool)
    line = await _ingest(pool, sku, "pp-mark")
    marked = await set_line_prepackaged(pool, line["id"], True)
    assert marked["is_prepackaged"] is True
    unmarked = await set_line_prepackaged(pool, line["id"], False)
    assert unmarked["is_prepackaged"] is False


@pytestmark_db
async def test_scan_label_matches_prepackaged_line(pool):
    from app.scale_barcode import ensure_scale_label_map_schema

    sku = await _seed_weight(pool)
    await ensure_scale_label_map_schema(pool)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO scale_label_item_map (item_code, sku_code) VALUES ('330099',$1)",
            sku,
        )
    await set_prepack_mode(pool, True, "test@x")
    packed = await _ingest(pool, sku, "pp-scan")  # 600g, 420分
    code = _label_code("330099", 420, 600)
    out = await ingest_scan_line(pool, code, "scan-label-1", "pos@test")
    assert out["scan_action"] == "matched"
    assert out["id"] == packed["id"]
    assert out["is_prepackaged"] is True
    async with pool.acquire() as conn:
        n = await conn.fetchval("SELECT count(*) FROM scale_pending_line")
    assert n == 1  # 扫签不新建行


@pytestmark_db
async def test_scan_label_no_match_creates_normal_line(pool):
    from app.scale_barcode import ensure_scale_label_map_schema

    sku = await _seed_weight(pool)
    await ensure_scale_label_map_schema(pool)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO scale_label_item_map (item_code, sku_code) VALUES ('330098',$1)",
            sku,
        )
    await set_prepack_mode(pool, True, "test@x")  # 模式开着补建行也不进预包装区
    code = _label_code("330098", 420, 600)
    out = await ingest_scan_line(pool, code, "scan-label-2", "pos@test")
    assert out["scan_action"] == "created"
    assert out["is_prepackaged"] is False
    assert out["weight_grams"] == 600
    assert out["amount_cents"] == 420


@pytestmark_db
async def test_scan_label_unmapped_404(pool):
    code = _label_code("339999", 100, 200)
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, code, "scan-label-3", "pos@test")
    assert ei.value.status_code == 404
