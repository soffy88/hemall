"""扫码购（app.scale_claims Phase A2，2026-12-02）。

覆盖：商品条码扫码入车（新增/累加）、未登记条码 404、坏标签 422、
称重+扫码混合购物车试算、改数量/删除、店员条码绑定与冲突。
"""

import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")

EAN = "6901234567890"


@pytest.fixture()
async def pool():
    import asyncpg

    from app.scale_claims import ensure_claims_schema
    from app.scale_pending import ensure_table

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
        await conn.execute("DROP TABLE IF EXISTS self_scan_cart_item")
        await ensure_table(conn)
        await ensure_claims_schema(conn)
    yield p
    await p.close()


def _req(pool):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)))


async def _seed_piece(pool, price=1500, barcode="random"):
    if barcode == "random":
        barcode = f"690{uuid.uuid4().int % 10**10:010d}"
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku = f"DAI-T{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status, cost_price_cents) "
            "VALUES ($1, '豆奶', $2, 'published', 1000)",
            pid,
            f"test-{uuid.uuid4().hex[:12]}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status, option_values, barcode) "
            "VALUES ($1, $2, $3, 'piece', $4, 'active', '{}'::jsonb, $5)",
            vid,
            pid,
            sku,
            price,
            barcode,
        )
    return vid, sku, barcode


async def _seed_customer(pool, *, voucher=0, cash=0):
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents) "
            "VALUES ($1, $2, $3, '扫码购会员', 'active', $4, $5)",
            cid,
            f"t-{uuid.uuid4().hex[:10]}@example.invalid",
            f"199{uuid.uuid4().int % 10**8:08d}",
            voucher,
            cash,
        )
    return cid


@pytestmark_db
async def test_retail_scan_adds_and_increments(pool):
    from app.scale_claims import ScanClaimRequest, my_cart, scan_and_add

    _, _, ean = await _seed_piece(pool)
    me = await _seed_customer(pool)
    principal = {"customer_id": str(me)}

    out = await scan_and_add(_req(pool), ScanClaimRequest(barcode=ean), principal)
    assert out["kind"] == "piece"
    assert out["item"]["quantity"] == 1
    assert out["item"]["amount_cents"] == 1500

    out = await scan_and_add(_req(pool), ScanClaimRequest(barcode=ean), principal)
    assert out["item"]["quantity"] == 2
    assert out["item"]["amount_cents"] == 3000

    cart = await my_cart(_req(pool), principal)
    assert cart["weigh_lines"] == []
    assert len(cart["piece_items"]) == 1
    assert cart["quote"]["subtotal_cents"] == 3000
    # 3000 过满 29 门槛但无券：会员价 -60
    assert cart["quote"]["member_discount_cents"] == 60
    assert cart["quote"]["payable_cents"] == 2940


@pytestmark_db
async def test_unknown_barcode_404_and_bad_label_422(pool):
    from app.scale_claims import ScanClaimRequest, scan_and_add

    me = await _seed_customer(pool)
    principal = {"customer_id": str(me)}
    with pytest.raises(HTTPException) as ei:
        await scan_and_add(_req(pool), ScanClaimRequest(barcode="6909999999999"), principal)
    assert ei.value.status_code == 404
    with pytest.raises(HTTPException) as ei:
        await scan_and_add(
            _req(pool), ScanClaimRequest(barcode="233001100097001620"), principal
        )
    assert ei.value.status_code == 422


@pytestmark_db
async def test_cart_quantity_and_remove(pool):
    from app.scale_claims import (
        CartQuantityRequest,
        ScanClaimRequest,
        my_cart,
        remove_cart_item,
        scan_and_add,
        set_cart_item_quantity,
    )

    _, _, ean = await _seed_piece(pool)
    me = await _seed_customer(pool)
    other = await _seed_customer(pool)
    principal = {"customer_id": str(me)}
    out = await scan_and_add(_req(pool), ScanClaimRequest(barcode=ean), principal)
    item_id = out["item"]["id"]

    await set_cart_item_quantity(
        _req(pool), item_id, CartQuantityRequest(quantity=3), principal
    )
    cart = await my_cart(_req(pool), principal)
    assert cart["piece_items"][0]["quantity"] == 3

    # 别人改不动我的车
    with pytest.raises(HTTPException) as ei:
        await set_cart_item_quantity(
            _req(pool), item_id, CartQuantityRequest(quantity=1), {"customer_id": str(other)}
        )
    assert ei.value.status_code == 404

    await remove_cart_item(_req(pool), item_id, principal)
    cart = await my_cart(_req(pool), principal)
    assert cart["piece_items"] == []


@pytestmark_db
async def test_mixed_cart_quote(pool):
    from app.scale_claims import ScanClaimRequest, claim_by_id, my_cart, scan_and_add
    from app.scale_pending import ingest_pending_line

    # 称重：土豆 3000 分/斤 × 1000 克 = 6000
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku_w = f"VEG-T{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status, cost_price_cents) "
            "VALUES ($1, '土豆', $2, 'published', 2000)",
            pid,
            f"test-{uuid.uuid4().hex[:12]}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status, option_values) "
            "VALUES ($1, $2, $3, 'weight', 3000, 'active', '{}'::jsonb)",
            vid,
            pid,
            sku_w,
        )
    line = await ingest_pending_line(
        pool,
        {
            "transaction_id": f"182-0-48-{uuid.uuid4().hex[:12]}",
            "sku_code": sku_w,
            "plu": "2011",
            "weight_grams": 1000,
            "scale_total_cents": 6000,
        },
        "tester",
    )
    _, _, ean = await _seed_piece(pool, price=1500)
    me = await _seed_customer(pool, voucher=1000, cash=500)
    principal = {"customer_id": str(me)}
    await claim_by_id(_req(pool), line["id"], principal)
    await scan_and_add(_req(pool), ScanClaimRequest(barcode=ean), principal)

    cart = await my_cart(_req(pool), principal)
    assert len(cart["weigh_lines"]) == 1
    assert len(cart["piece_items"]) == 1
    q = cart["quote"]
    # 合计 7500；会员价 -150；购物券 -1000；代金券 -500
    assert q["subtotal_cents"] == 7500
    assert q["member_discount_cents"] == 150
    assert q["voucher_cents"] == 1000
    assert q["cash_voucher_cents"] == 500
    assert q["payable_cents"] == 5850


@pytestmark_db
async def test_bind_barcode_and_conflict(pool):
    from app.scale_claims import BindBarcodeRequest, bind_barcode

    ean2 = "6901234567891"
    _, sku, _ = await _seed_piece(pool, barcode=None)
    staff = {"customer_id": str(uuid.uuid4()), "roles": ["staff"]}
    out = await bind_barcode(
        _req(pool), BindBarcodeRequest(sku_code=sku, barcode=ean2), staff
    )
    assert out == {"sku_code": sku, "barcode": ean2}

    _, sku2, _ = await _seed_piece(pool, barcode=None)
    with pytest.raises(HTTPException) as ei:
        await bind_barcode(
            _req(pool), BindBarcodeRequest(sku_code=sku2, barcode=ean2), staff
        )
    assert ei.value.status_code == 409
