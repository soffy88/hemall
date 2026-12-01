"""会员认领秤称重记录（app.scale_claims，2026-12-02 Phase A）。

覆盖：扫签认领（真实标签样本精确匹配）、认领冲突、释放、
最近列表、我的待结算应付试算（与柜台结算同口径、只读不落账）。
"""

import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

pytestmark_db = pytest.mark.skipif(not TEST_PG_DSN, reason="TEST_PG_DSN not set")

REAL_BARCODE = "233001100097001629"  # 土豆 330011 / 97 分 / 162 克（实物样本）


@pytest.fixture()
async def pool():
    import asyncpg

    from app.scale_barcode import ensure_scale_label_map_schema
    from app.scale_pending import ensure_table

    p = await asyncpg.create_pool(dsn=TEST_PG_DSN)
    async with p.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS scale_pending_line")
        await ensure_table(conn)
    await ensure_scale_label_map_schema(p)
    yield p
    await p.close()


def _req(pool):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)))


async def _seed_variant(pool, price=300):
    pid, vid = uuid.uuid4(), uuid.uuid4()
    sku = f"VEG-T{uuid.uuid4().hex[:10]}"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status, cost_price_cents) "
            "VALUES ($1, $2, $3, 'published', 200)",
            pid,
            "土豆",
            f"test-{uuid.uuid4().hex[:12]}",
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
        await conn.execute(
            "INSERT INTO scale_label_item_map (item_code, sku_code) VALUES ('330011', $1) "
            "ON CONFLICT (item_code) DO UPDATE SET sku_code = EXCLUDED.sku_code",
            sku,
        )
    return vid, sku


async def _seed_customer(pool, *, voucher=0, cash=0):
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents) "
            "VALUES ($1, $2, $3, '测试会员', 'active', $4, $5)",
            cid,
            f"t-{uuid.uuid4().hex[:10]}@example.invalid",
            f"199{uuid.uuid4().int % 10**8:08d}",
            voucher,
            cash,
        )
    return cid


async def _ingest(pool, sku, grams=162, total=97):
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


@pytestmark_db
async def test_scan_claim_happy_and_mine(pool):
    from app.scale_claims import ScanClaimRequest, claim_by_scan, my_claims

    _, sku = await _seed_variant(pool)
    line = await _ingest(pool, sku)
    me = await _seed_customer(pool)

    out = await claim_by_scan(
        _req(pool), ScanClaimRequest(barcode=REAL_BARCODE), {"customer_id": str(me)}
    )
    assert out["line"]["id"] == line["id"]
    assert out["line"]["claimed_by"] == str(me)

    mine = await my_claims(_req(pool), {"customer_id": str(me)})
    assert [x["id"] for x in mine["lines"]] == [line["id"]]
    assert mine["quote"]["subtotal_cents"] == 97
    assert mine["quote"]["payable_cents"] == 95  # 会员价 98 折：97 - 2


@pytestmark_db
async def test_scan_no_match_404(pool):
    from app.scale_claims import ScanClaimRequest, claim_by_scan

    _, sku = await _seed_variant(pool)
    await _ingest(pool, sku, grams=200, total=120)  # 与标签重量/金额对不上
    me = await _seed_customer(pool)
    with pytest.raises(HTTPException) as ei:
        await claim_by_scan(
            _req(pool), ScanClaimRequest(barcode=REAL_BARCODE), {"customer_id": str(me)}
        )
    assert ei.value.status_code == 404


@pytestmark_db
async def test_claim_conflict_and_release(pool):
    from app.scale_claims import claim_by_id, recent_unclaimed, release_claim

    _, sku = await _seed_variant(pool)
    line = await _ingest(pool, sku)
    alice = await _seed_customer(pool)
    bob = await _seed_customer(pool)

    recent = await recent_unclaimed(_req(pool), {"customer_id": str(alice)})
    assert [x["id"] for x in recent["lines"]] == [line["id"]]

    out = await claim_by_id(_req(pool), line["id"], {"customer_id": str(alice)})
    assert out["line"]["claimed_by"] == str(alice)

    with pytest.raises(HTTPException) as ei:
        await claim_by_id(_req(pool), line["id"], {"customer_id": str(bob)})
    assert ei.value.status_code == 409

    with pytest.raises(HTTPException) as ei:
        await release_claim(_req(pool), line["id"], {"customer_id": str(bob)})
    assert ei.value.status_code == 409

    released = await release_claim(_req(pool), line["id"], {"customer_id": str(alice)})
    assert released["line"]["claimed_by"] is None
    recent = await recent_unclaimed(_req(pool), {"customer_id": str(bob)})
    assert [x["id"] for x in recent["lines"]] == [line["id"]]


@pytestmark_db
async def test_quote_matches_counter_math_and_is_readonly(pool):
    from app.scale_claims import claim_by_id, my_claims

    vid, sku = await _seed_variant(pool, price=3000)
    line = await _ingest(pool, sku, grams=1000, total=6000)
    me = await _seed_customer(pool, voucher=1000, cash=500)
    await claim_by_id(_req(pool), line["id"], {"customer_id": str(me)})

    mine = await my_claims(_req(pool), {"customer_id": str(me)})
    quote = mine["quote"]
    # 与 PR #42 柜台全链路同数：6000 → 会员价 -120 → 购物券 -1000 → 代金券 -500
    assert quote["subtotal_cents"] == 6000
    assert quote["member_discount_cents"] == 120
    assert quote["voucher_cents"] == 1000
    assert quote["cash_voucher_cents"] == 500
    assert quote["payable_cents"] == 4380
    assert quote["estimate"] is True

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT voucher_balance_cents, cash_voucher_balance_cents "
            'FROM "customer" WHERE id = $1',
            me,
        )
    # 试算只读：余额一分没动
    assert row["voucher_balance_cents"] == 1000
    assert row["cash_voucher_balance_cents"] == 500
    assert vid  # silence linter
