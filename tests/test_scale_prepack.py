"""预包装标记 + 预包装模式 + 扫称重标签勾中 + 每包 0.10 元保鲜袋费
（DB 测试，无 DSN 跳过）。袋费并入行金额不单列：预包装行 +10 分、
普通行不加、手动标/移回幂等补加扣回、扫签不重复加、98 折与返券
基数剔除袋费。
"""

import os
import uuid

import pytest
from fastapi import HTTPException

from app.scale_barcode import gs1_check_digit
from app.scale_pending import (
    PREPACK_BAG_FEE_CENTS,
    get_prepack_mode,
    ingest_pending_line,
    ingest_scan_line,
    list_pending_lines,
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
        # 模式开关是全局单行状态：复位，避免污染同库其它结算测试
        await conn.execute("UPDATE scale_prepack_mode SET enabled = FALSE WHERE id = 1")
    yield p
    async with p.acquire() as conn:
        await conn.execute("UPDATE scale_prepack_mode SET enabled = FALSE WHERE id = 1")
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
    normal = await _ingest(pool, sku, "pp-1")  # 600g × 350 分/斤 = 420
    assert normal["is_prepackaged"] is False
    assert normal["amount_cents"] == 420
    assert normal["bag_fee_cents"] == 0
    await set_prepack_mode(pool, True, "test@x")
    assert (await get_prepack_mode(pool))["enabled"] is True
    packed = await _ingest(pool, sku, "pp-2")
    assert packed["is_prepackaged"] is True
    assert packed["amount_cents"] == 420 + PREPACK_BAG_FEE_CENTS
    assert packed["bag_fee_cents"] == PREPACK_BAG_FEE_CENTS
    assert packed["price_match"] is True  # 秤面总价不含袋费，不误报
    dup = await _ingest(pool, sku, "pp-2")  # 同交易重复转发不重复加袋费
    assert dup["duplicate"] is True
    assert dup["amount_cents"] == 420 + PREPACK_BAG_FEE_CENTS
    await set_prepack_mode(pool, False, "test@x")
    after = await _ingest(pool, sku, "pp-3")
    assert after["is_prepackaged"] is False
    assert after["amount_cents"] == 420
    assert after["bag_fee_cents"] == 0


@pytestmark_db
async def test_mark_and_unmark_line(pool):
    sku = await _seed_weight(pool)
    line = await _ingest(pool, sku, "pp-mark")  # 普通行 420，无袋费
    marked = await set_line_prepackaged(pool, line["id"], True)
    assert marked["is_prepackaged"] is True
    assert marked["amount_cents"] == 420 + PREPACK_BAG_FEE_CENTS  # 补加
    assert marked["bag_fee_cents"] == PREPACK_BAG_FEE_CENTS
    again = await set_line_prepackaged(pool, line["id"], True)
    assert again["amount_cents"] == 420 + PREPACK_BAG_FEE_CENTS  # 不重复加
    unmarked = await set_line_prepackaged(pool, line["id"], False)
    assert unmarked["is_prepackaged"] is False
    assert unmarked["amount_cents"] == 420  # 移回扣回
    assert unmarked["bag_fee_cents"] == 0
    twice = await set_line_prepackaged(pool, line["id"], False)
    assert twice["amount_cents"] == 420  # 不重复扣
    remark = await set_line_prepackaged(pool, line["id"], True)
    assert remark["amount_cents"] == 420 + PREPACK_BAG_FEE_CENTS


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
    packed = await _ingest(pool, sku, "pp-scan")  # 600g 商品 420 + 袋费 10
    assert packed["amount_cents"] == 430
    code = _label_code("330099", 420, 600)  # 标签总价不含袋费
    out = await ingest_scan_line(pool, code, "scan-label-1", "pos@test")
    assert out["scan_action"] == "matched"
    assert out["id"] == packed["id"]
    assert out["is_prepackaged"] is True
    assert out["amount_cents"] == 430  # 扫签勾中不重复加袋费
    out2 = await ingest_scan_line(pool, code, "scan-label-1b", "pos@test")
    assert out2["scan_action"] == "matched"
    assert out2["amount_cents"] == 430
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
    assert out["bag_fee_cents"] == 0


@pytestmark_db
async def test_scan_label_unmapped_404(pool):
    code = _label_code("339999", 100, 200)
    with pytest.raises(HTTPException) as ei:
        await ingest_scan_line(pool, code, "scan-label-3", "pos@test")
    assert ei.value.status_code == 404


@pytestmark_db
async def test_legacy_prepack_line_backfilled_once(pool):
    """袋费上线前已在池的预包装行：ensure 时补加一次，不重复。"""
    sku = await _seed_weight(pool)
    await set_prepack_mode(pool, True, "test@x")
    packed = await _ingest(pool, sku, "pp-legacy")
    async with pool.acquire() as conn:  # 模拟上线前旧行：预包装但无袋费
        await conn.execute(
            "UPDATE scale_pending_line SET amount_cents = 420, bag_fee_cents = 0 "
            "WHERE id = $1",
            uuid.UUID(packed["id"]),
        )
    lines = await list_pending_lines(pool, "pending", 10)
    row = [x for x in lines if x["id"] == packed["id"]][0]
    assert row["amount_cents"] == 430
    assert row["bag_fee_cents"] == PREPACK_BAG_FEE_CENTS
    lines = await list_pending_lines(pool, "pending", 10)
    row = [x for x in lines if x["id"] == packed["id"]][0]
    assert row["amount_cents"] == 430  # 第二次 ensure 不重复补


async def _seed_batch_for_sku(pool, sku, stock=100):
    lid, bid = uuid.uuid4(), uuid.uuid4()
    async with pool.acquire() as conn:
        vid = await conn.fetchval(
            "SELECT id FROM product_variant WHERE sku_code = $1", sku
        )
        await conn.execute(
            "INSERT INTO stock_location (id, name, region_code, host_id, address,"
            " lat, lng, status) VALUES ($1,$2,'cn-east','host-t','测试仓',"
            " 31.0, 121.0, 'active')",
            lid, f"loc_{uuid.uuid4().hex[:8]}",
        )
        await conn.execute(
            "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no,"
            " video_url, cost_price_cents, retail_price_cents, stock_qty,"
            " reserved_qty, inspection_status, status) VALUES ($1,$2,$3,$4,"
            " 'https://video.example/b.mp4', 200, 350, $5, 0, 'passed', 'active')",
            bid, vid, lid, f"BATCH-{uuid.uuid4().hex[:10]}", stock,
        )
    return bid


@pytestmark_db
async def test_settle_prepack_member_discount_excludes_bag_fee(pool):
    """结算：应付含袋费，98 折只按商品金额；订单行金额含袋费
    （小票/日结同口径），bag_fee_cents 单独落账供返券剔除。"""
    from app.scale_pending import settle_pending_lines

    sku = await _seed_weight(pool)  # 350 分/斤
    await _seed_batch_for_sku(pool, sku)
    phone = f"138{uuid.uuid4().int % 100000000:08d}"
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status,'
            " voucher_balance_cents, cash_voucher_balance_cents)"
            " VALUES ($1,$2,$3,'测试会员','active',0,0)",
            uuid.uuid4(), f"t-{uuid.uuid4().hex[:10]}@example.invalid", phone,
        )
    await set_prepack_mode(pool, True, "test@x")
    packed = await _ingest(pool, sku, "pp-settle")  # 商品 420 + 袋费 10 = 430
    out = await settle_pending_lines(
        pool, [packed["id"]], 10000, None, "tester", customer_phone=phone
    )
    assert out["total_cents"] == 430
    # 98 折按 420 算 = 8 分（若含袋费按 430 算为 9 分）；应付 430-8
    assert out["discount_cents"] == 8
    assert out["payable_cents"] == 422
    async with pool.acquire() as conn:
        order = await conn.fetchrow(
            "SELECT subtotal_cents, discount_cents, grand_total_cents"
            " FROM customer_order WHERE id = $1",
            uuid.UUID(out["order_id"]),
        )
        ol = await conn.fetchrow(
            "SELECT line_total_cents, bag_fee_cents FROM order_line_item"
            " WHERE order_id = $1",
            uuid.UUID(out["order_id"]),
        )
    assert order["subtotal_cents"] == 430
    assert order["grand_total_cents"] == 422
    assert ol["line_total_cents"] == 430  # 小票行金额含袋费、不单列
    assert ol["bag_fee_cents"] == PREPACK_BAG_FEE_CENTS


def test_rewards_base_excludes_bag_fee():
    """返券基数剔除袋费：含袋费行与同商品金额普通行返券一致。"""
    from app.v2_rewards import compute_order_rewards

    base_line = {
        "line_total_cents": 6000,
        "unit_price_cents": 3000,
        "cost_price_cents": 2000,
        "voucher_excluded": False,
    }
    plain = compute_order_rewards([dict(base_line)], 0)
    packed = compute_order_rewards(
        [dict(base_line, line_total_cents=6010, bag_fee_cents=10)], 0
    )
    assert packed["base_cents"] == plain["base_cents"] == 5880
    assert packed["total_cents"] == plain["total_cents"] > 0
