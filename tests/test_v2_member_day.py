"""v4 会员日特价购测试（2026-12-04 新增）。

口径：每周六（北京时间）会员购买设有会员日特价的商品按特价计，
特价行不叠 98 折（从合资格池剔除）；非周六、非会员不生效。
纯函数 + compose_discounts 集成（无 DB）+ 设置 API 落库（需 TEST_PG_DSN）。
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.cangzhu import compose_discounts
from app.v2_member_day import (
    BEIJING_TZ,
    ensure_member_day_schema,
    is_member_day,
    line_special_discount_cents,
    member_day_specials,
    set_member_day_price,
)

# 2026-12-05 是周六（开业活动期首日），12-04 周五、12-06 周日
SAT = datetime(2026, 12, 5, 10, 0, tzinfo=BEIJING_TZ)
FRI = datetime(2026, 12, 4, 10, 0, tzinfo=BEIJING_TZ)
SUN = datetime(2026, 12, 6, 10, 0, tzinfo=BEIJING_TZ)


def _line(total=1000, unit=1000, special=None, **flags):
    return {
        "line_total_cents": total,
        "unit_price_cents": unit,
        "member_day_price_cents": special,
        **flags,
    }


def test_is_member_day_weekday():
    assert is_member_day(SAT) is True
    assert is_member_day(FRI) is False
    assert is_member_day(SUN) is False


def test_is_member_day_timezone_conversion():
    # 周五 17:30 UTC = 周六 01:30 北京时间 → 会员日
    assert is_member_day(datetime(2026, 12, 4, 17, 30, tzinfo=UTC)) is True
    # 周六 16:30 UTC = 周日 00:30 北京时间 → 不是会员日
    assert is_member_day(datetime(2026, 12, 5, 16, 30, tzinfo=UTC)) is False
    # naive 按北京时间墙上时间理解
    assert is_member_day(datetime(2026, 12, 5, 10, 0)) is True


def test_line_special_discount_proportional():
    # 按件：标价 10 元、特价 8 元、买 1 件 → 折扣 200
    assert line_special_discount_cents(1000, 1000, 800) == 200
    # 称重：标价 10 元/斤、特价 8 元/斤、行金额 500（半斤）→ 折扣 100
    assert line_special_discount_cents(500, 1000, 800) == 100
    # 未设特价 / 特价不低于标价 / 标价非正 → 0
    assert line_special_discount_cents(1000, 1000, None) == 0
    assert line_special_discount_cents(1000, 1000, 1000) == 0
    assert line_special_discount_cents(1000, 1000, 1200) == 0
    assert line_special_discount_cents(1000, 0, 800) == 0
    assert line_special_discount_cents(0, 1000, 800) == 0


def test_specials_only_on_saturday_for_members():
    lines = [_line(special=800), _line()]
    total, idx = member_day_specials(lines, is_member=True, now=SAT)
    assert total == 200
    assert idx == {0}
    # 非周六不生效
    assert member_day_specials(lines, is_member=True, now=FRI) == (0, set())
    assert member_day_specials(lines, is_member=True, now=SUN) == (0, set())
    # 非会员不生效
    assert member_day_specials(lines, is_member=False, now=SAT) == (0, set())


def test_specials_skip_excluded_and_night_lines():
    lines = [
        _line(special=800, voucher_excluded=True),
        _line(special=800, night_clearance=True),
        _line(special=800),
    ]
    total, idx = member_day_specials(lines, is_member=True, now=SAT)
    assert total == 200
    assert idx == {2}


def test_compose_special_not_stacked_with_member_discount():
    # 特价行（1000）退出合资格池后，合资格池只剩普通行 1000：
    # 会员折扣 = 1000*2% = 20；特价折扣 200 独立叠加，总折扣 220。
    # 若特价行误留在池中，会员折扣会变成 40 —— 断言 20 证明不叠加。
    composed = compose_discounts(1000, 0, is_member=True, special_cents=200)
    assert composed["member_cents"] == 20
    assert composed["special_cents"] == 200
    assert composed["total_cents"] == 220


def test_compose_special_only_order():
    composed = compose_discounts(0, 0, is_member=True, special_cents=200)
    assert composed["kind"] == "member_day"
    assert composed["total_cents"] == 200


def test_compose_special_ignored_for_non_member():
    composed = compose_discounts(1000, 0, is_member=False, special_cents=200)
    assert composed["special_cents"] == 0
    assert composed["total_cents"] == 0


def test_compose_default_has_no_special():
    composed = compose_discounts(1000, 0, is_member=True)
    assert composed["special_cents"] == 0
    assert composed["total_cents"] == 20


# ── DB：特价设置落库（需 TEST_PG_DSN）─────────────────────────────

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def pool():
    from obase.persistence.pool import PgPool

    assert TEST_DSN is not None
    p = await PgPool.create(name="hemall_member_day_test", dsn=TEST_DSN, min_size=1, max_size=5)
    await ensure_member_day_schema(p)
    try:
        yield p
    finally:
        await p.close()


@pytest.fixture
async def variant(pool):
    vid = str(uuid.uuid4())
    pid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) "
            "VALUES ($1, '特价测试品', $2, 'draft')",
            pid,
            f"test-md-{pid[:8]}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, unit_price_cents) "
            "VALUES ($1, $2, $3, 1000)",
            vid,
            pid,
            f"TEST-MD-{vid[:8]}",
        )
    yield vid
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM product_variant WHERE id = $1", vid)
        await conn.execute("DELETE FROM product WHERE id = $1", pid)


@needs_db
async def test_set_and_clear_member_day_price(pool, variant):
    out = await set_member_day_price(pool, variant_id=variant, price_cents=800)
    assert out["unit_price_cents"] == 1000
    assert out["member_day_price_cents"] == 800

    out = await set_member_day_price(pool, variant_id=variant, price_cents=None)
    assert out["member_day_price_cents"] is None


@needs_db
async def test_set_member_day_price_errors(pool, variant):
    with pytest.raises(ValueError, match=">= 0"):
        await set_member_day_price(pool, variant_id=variant, price_cents=-1)
    with pytest.raises(ValueError, match="not found"):
        await set_member_day_price(pool, variant_id=str(uuid.uuid4()), price_cents=100)


def test_member_day_now_is_beijing():
    now = datetime.now(BEIJING_TZ)
    assert now.utcoffset() == timedelta(hours=8)


def test_special_line_excluded_from_voucher_threshold_pool():
    # 特价行 3000（特价 800/标价 1000 → 折扣 600）+ 普通行 1000，券余额 500。
    # 特价行不计满 29 池：合资格池只剩 1000，会员折扣 20，
    # 券门槛按 1000-20=980 < 2900 → 购物券不可用。
    # 若特价行误入池：池=4000、会员折扣 80、券可用 500 —— 断言与之区分。
    lines = [_line(total=3000, special=800), _line(total=1000)]
    special, idx = member_day_specials(lines, is_member=True, now=SAT)
    assert (special, idx) == (600, {0})
    eligible = sum(
        line["line_total_cents"] for i, line in enumerate(lines) if i not in idx
    )
    composed = compose_discounts(eligible, 500, is_member=True, special_cents=special)
    assert composed["member_cents"] == 20
    assert composed["voucher_cents"] == 0
    assert composed["special_cents"] == 600
    assert composed["total_cents"] == 620


# ── DB：占位品端到端（设置 → 四处计价核心 → 清除；需 TEST_PG_DSN）──
# 占位场景：按件品标价 1000（unit_price_cents 为空、批次零售价 1000，
# 与生产 282 个已发布按件变体同形态）特价 800；普通品标价 1000。
# 购物篮：特价品 3 件（3000）+ 普通品 1 件（1000），券余额 500。
# 周六会员：特价折扣 600 + 会员折扣 20（只算普通行）+ 券 0（特价行
# 不计满 29 池）= 620，应付 3380。非周六：会员折扣 80 + 券 500 = 580。


@pytest.fixture
async def placeholder(pool):
    """占位测试品（draft 不可售）+ 普通品 + 会员，测后全清。"""
    keys = ("pid", "vid", "pid2", "vid2", "lid", "bid", "bid2", "cid")
    ids = {k: str(uuid.uuid4()) for k in keys}
    tag = uuid.uuid4().hex[:8]
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) VALUES ($1, $2, $3, 'draft')",
            ids["pid"], f"占位特价测试品{tag}", f"test-md-ph-{tag}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, status) "
            "VALUES ($1, $2, $3, 'piece', 'active')",
            ids["vid"], ids["pid"], f"TEST-MD-PH-{tag}",
        )
        await conn.execute(
            "INSERT INTO product (id, title, slug, status) VALUES ($1, $2, $3, 'draft')",
            ids["pid2"], f"占位普通测试品{tag}", f"test-md-nm-{tag}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, status) VALUES ($1, $2, $3, 'piece', 1000, 'active')",
            ids["vid2"], ids["pid2"], f"TEST-MD-NM-{tag}",
        )
        await conn.execute(
            "INSERT INTO stock_location (id, name, region_code, host_id, address, "
            "lat, lng, status) VALUES ($1, $2, 'cn-east', 'host-t', '测试仓', "
            "31.0, 121.0, 'active')",
            ids["lid"], f"loc_md_{tag}",
        )
        await conn.execute(
            "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no, "
            "video_url, cost_price_cents, retail_price_cents, stock_qty, "
            "reserved_qty, inspection_status, status) VALUES ($1, $2, $3, $4, "
            "'https://video.example/b.mp4', 600, 1000, 10, 0, 'passed', 'active')",
            ids["bid"], ids["vid"], ids["lid"], f"BATCH-MD-{tag}",
        )
        await conn.execute(
            "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no, "
            "video_url, cost_price_cents, retail_price_cents, stock_qty, "
            "reserved_qty, inspection_status, status) VALUES ($1, $2, $3, $4, "
            "'https://video.example/b.mp4', 600, 1000, 10, 0, 'passed', 'active')",
            ids["bid2"], ids["vid2"], ids["lid"], f"BATCH-MD2-{tag}",
        )
        await conn.execute(
            'INSERT INTO "customer" (id, email, status, voucher_balance_cents) '
            "VALUES ($1, $2, 'active', 500)",
            ids["cid"], f"md-{tag}@example.invalid",
        )
    yield ids
    async with pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM inventory_batch WHERE id = ANY($1::uuid[])",
            [ids["bid"], ids["bid2"]],
        )
        await conn.execute("DELETE FROM stock_location WHERE id = $1", ids["lid"])
        await conn.execute(
            "DELETE FROM product_variant WHERE id = ANY($1::uuid[])",
            [ids["vid"], ids["vid2"]],
        )
        await conn.execute(
            "DELETE FROM product WHERE id = ANY($1::uuid[])", [ids["pid"], ids["pid2"]]
        )
        await conn.execute('DELETE FROM "customer" WHERE id = $1', ids["cid"])


def _force_member_day(monkeypatch, active: bool) -> None:
    monkeypatch.setattr(
        "app.v2_member_day.is_member_day", lambda now=None: active
    )


@needs_db
async def test_placeholder_set_list_search_validate_clear(pool, placeholder):
    from app.v2_member_day import list_member_day_prices, search_member_day_variants

    vid = placeholder["vid"]
    # 特价不低于有效标价（批次零售价 1000）→ 拒绝，避免静默不生效
    with pytest.raises(ValueError, match="below unit price"):
        await set_member_day_price(pool, variant_id=vid, price_cents=1000)
    out = await set_member_day_price(pool, variant_id=vid, price_cents=800)
    assert out["unit_price_cents"] is None  # 按件品 unit 为空
    assert out["effective_unit_price_cents"] == 1000  # 回退批次零售价
    assert out["member_day_price_cents"] == 800

    listed = [i for i in await list_member_day_prices(pool) if i["variant_id"] == vid]
    assert len(listed) == 1 and listed[0]["member_day_price_cents"] == 800
    found = await search_member_day_variants(pool, "占位特价测试品")
    assert any(i["variant_id"] == vid for i in found)

    out = await set_member_day_price(pool, variant_id=vid, price_cents=None)
    assert out["member_day_price_cents"] is None
    listed = [i for i in await list_member_day_prices(pool) if i["variant_id"] == vid]
    assert listed == []


@needs_db
async def test_placeholder_cart_preview_and_claim_quote(pool, placeholder, monkeypatch):
    from app.scale_claims import compute_claim_quote
    from app.storefront import _cart_discount_preview

    await set_member_day_price(pool, variant_id=placeholder["vid"], price_cents=800)
    try:
        cart = {
            "customer_id": placeholder["cid"],
            "line_items": [
                {"variant_id": placeholder["vid"], "line_total_cents": 3000},
                {"variant_id": placeholder["vid2"], "line_total_cents": 1000},
            ],
            "subtotal_cents": 4000,
            "grand_total_cents": 4000,
            "discount_cents": 0,
            "tax_cents": 0,
            "shipping_cents": 0,
        }
        entries = [
            {"variant_id": placeholder["vid"], "amount_cents": 3000},
            {"variant_id": placeholder["vid2"], "amount_cents": 1000},
        ]

        # 周六会员：特价 600 + 会员 20 + 券 0 = 620
        _force_member_day(monkeypatch, True)
        preview = await _cart_discount_preview(pool, dict(cart))
        assert preview["member_day_discount_cents"] == 600
        assert preview["member_discount_cents"] == 20
        assert preview["preview_voucher_cents"] == 0
        assert preview["preview_discount_cents"] == 620
        assert preview["preview_grand_total_cents"] == 3380
        async with pool.acquire() as conn:
            quote = await compute_claim_quote(conn, placeholder["cid"], entries)
        assert quote["member_day_cents"] == 600
        assert quote["member_discount_cents"] == 20
        assert quote["voucher_cents"] == 0
        assert quote["payable_cents"] == 3380

        # 非周六：特价不生效，会员 80 + 券 500 = 580
        _force_member_day(monkeypatch, False)
        preview = await _cart_discount_preview(pool, dict(cart))
        assert preview["member_day_discount_cents"] == 0
        assert preview["preview_discount_cents"] == 580
        async with pool.acquire() as conn:
            quote = await compute_claim_quote(conn, placeholder["cid"], entries)
        assert quote["member_day_cents"] == 0
        assert quote["payable_cents"] == 3420

        # 非会员（购物车无顾客）：无任何预览折扣
        _force_member_day(monkeypatch, True)
        guest = await _cart_discount_preview(pool, {**cart, "customer_id": None})
        assert guest["member_day_discount_cents"] == 0
        assert guest["preview_discount_cents"] == 0

        # 购物车已有折扣（applied）：不崩、特价不重复计
        applied = await _cart_discount_preview(pool, {**cart, "discount_cents": 100})
        assert applied["preview_discount_kind"] == "applied"
        assert applied["member_day_discount_cents"] == 0
    finally:
        await set_member_day_price(pool, variant_id=placeholder["vid"], price_cents=None)


@needs_db
async def test_placeholder_counter_discounts(pool, placeholder):
    """柜台结算核心（apply_counter_member_discounts）：特价独立叠加、
    特价行已由调用方剔除出合资格池（eligible=1000）。"""
    from app.counter_member import apply_counter_member_discounts

    async with pool.acquire() as conn:
        result = await apply_counter_member_discounts(
            conn,
            customer_id=placeholder["cid"],
            order_id=str(uuid.uuid4()),
            subtotal_cents=4000,
            eligible_cents=1000,
            special_cents=600,
        )
    assert result["special_cents"] == 600
    assert result["member_cents"] == 20
    assert result["voucher_cents"] == 0
    assert result["discount_cents"] == 620
    assert result["grand_total_cents"] == 3380


async def _seed_placeholder_cart(pool, placeholder, *, customer_id):
    cart_id = str(uuid.uuid4())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO cart (id, customer_id, currency, subtotal_cents, "
            "grand_total_cents) VALUES ($1, $2, 'CNY', 4000, 4000)",
            cart_id, customer_id,
        )
        for batch_id, variant_id, qty in (
            (placeholder["bid"], placeholder["vid"], 3),
            (placeholder["bid2"], placeholder["vid2"], 1),
        ):
            await conn.execute(
                "INSERT INTO cart_line_item (id, cart_id, batch_id, variant_id, "
                "quantity, unit_price_cents, line_total_cents) "
                "VALUES ($1, $2, $3, $4, $5, 1000, $6)",
                str(uuid.uuid4()), cart_id, batch_id, variant_id, qty, qty * 1000,
            )
    return cart_id


async def _cleanup_order(pool, order_id, cart_id=None):
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM order_line_item WHERE order_id = $1", order_id)
        await conn.execute(
            "DELETE FROM inventory_reservation WHERE order_id = $1", str(order_id)
        )
        await conn.execute(
            "DELETE FROM stock_movement WHERE reference_type = 'order' "
            "AND reference_id = $1",
            str(order_id),
        )
        await conn.execute('DELETE FROM "customer_order" WHERE id = $1', order_id)
        if cart_id:
            await conn.execute("DELETE FROM cart_line_item WHERE cart_id = $1", cart_id)
            await conn.execute("DELETE FROM cart WHERE id = $1", cart_id)


@needs_db
async def test_placeholder_online_checkout_full_chain(pool, placeholder, monkeypatch):
    """线上 checkout 全链（_create_order_from_cart）：周六会员特价生效、
    非周六不生效、散客不生效。"""
    from app.storefront import _create_order_from_cart

    await set_member_day_price(pool, variant_id=placeholder["vid"], price_cents=800)
    cases = [
        # (是否周六, 顾客, 期望折扣, 期望应付, 期望券核销)
        (True, placeholder["cid"], 620, 3380, 0),
        (False, placeholder["cid"], 580, 3420, 500),
        (True, None, 0, 4000, 0),
    ]
    try:
        for saturday, customer_id, discount, grand, voucher in cases:
            # 每轮重置券余额（上一轮可能已核销持有）
            async with pool.acquire() as conn:
                await conn.execute(
                    'UPDATE "customer" SET voucher_balance_cents = 500 WHERE id = $1',
                    placeholder["cid"],
                )
                await conn.execute(
                    "DELETE FROM voucher_ledger WHERE customer_id = $1",
                    placeholder["cid"],
                )
            _force_member_day(monkeypatch, saturday)
            cart_id = await _seed_placeholder_cart(
                pool, placeholder, customer_id=customer_id
            )
            result = await _create_order_from_cart(
                pool, cart_id=cart_id, customer_id=customer_id
            )
            async with pool.acquire() as conn:
                order = await conn.fetchrow(
                    'SELECT discount_cents, grand_total_cents, voucher_redeemed_cents '
                    'FROM "customer_order" WHERE id = $1',
                    result["order_id"],
                )
            assert int(order["discount_cents"]) == discount, (saturday, customer_id)
            assert int(order["grand_total_cents"]) == grand
            assert int(order["voucher_redeemed_cents"] or 0) == voucher
            await _cleanup_order(pool, result["order_id"], cart_id)
    finally:
        await set_member_day_price(pool, variant_id=placeholder["vid"], price_cents=None)


@needs_db
async def test_placeholder_counter_settle_full_chain(pool, placeholder, monkeypatch):
    """柜台结算全链（待结算池 settle_pending_lines → _create_counter_order）：
    称重占位品 3000/斤、特价 2400/斤、1kg 行金额 6000。
    周六会员：特价折扣 1200、合资格池为 0（券不可用），应付 4800；
    散客周六：无折扣，应付 6000。"""
    from app.scale_pending import ensure_table, ingest_pending_line, settle_pending_lines

    tag = uuid.uuid4().hex[:8]
    pid, vid, lid, bid = (str(uuid.uuid4()) for _ in range(4))
    sku = f"TEST-MD-W-{tag}"
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            "INSERT INTO product (id, title, slug, status, cost_price_cents) "
            "VALUES ($1, $2, $3, 'draft', 2000)",
            pid, f"占位称重特价品{tag}", f"test-md-w-{tag}",
        )
        await conn.execute(
            "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode, "
            "unit_price_cents, price_basis_grams, status) "
            "VALUES ($1, $2, $3, 'weight', 3000, 500, 'active')",
            vid, pid, sku,
        )
        await conn.execute(
            "INSERT INTO stock_location (id, name, region_code, host_id, address, "
            "lat, lng, status) VALUES ($1, $2, 'cn-east', 'host-t', '测试仓', "
            "31.0, 121.0, 'active')",
            lid, f"loc_mdw_{tag}",
        )
        await conn.execute(
            "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no, "
            "video_url, cost_price_cents, retail_price_cents, stock_qty, "
            "reserved_qty, inspection_status, status) VALUES ($1, $2, $3, $4, "
            "'https://video.example/b.mp4', 2000, 3000, 100000, 0, 'passed', 'active')",
            bid, vid, lid, f"BATCH-MDW-{tag}",
        )
    await set_member_day_price(pool, variant_id=vid, price_cents=2400)
    order_ids, ticket_ids, line_ids = [], [], []
    try:
        _force_member_day(monkeypatch, True)
        for customer_id, discount, payable in (
            (placeholder["cid"], 1200, 4800),
            (None, 0, 6000),
        ):
            line = await ingest_pending_line(
                pool,
                {
                    "transaction_id": f"182-0-48-{uuid.uuid4().hex[:12]}",
                    "sku_code": sku,
                    "plu": "2011",
                    "weight_grams": 1000,
                    "scale_total_cents": 6000,
                },
                "tester",
            )
            line_ids.append(line["id"])
            result = await settle_pending_lines(
                pool, [line["id"]], payable, customer_id, "tester"
            )
            order_ids.append(result["order_id"])
            ticket_ids.append(result["ticket_id"])
            assert result["total_cents"] == 6000
            assert result["discount_cents"] == discount
            assert result["payable_cents"] == payable
    finally:
        await set_member_day_price(pool, variant_id=vid, price_cents=None)
        async with pool.acquire() as conn:
            for ticket_id in ticket_ids:
                await conn.execute(
                    "DELETE FROM counter_settlement WHERE ticket_id = $1", ticket_id
                )
            for order_id in order_ids:
                await conn.execute(
                    "DELETE FROM order_line_item WHERE order_id = $1", order_id
                )
                await conn.execute(
                    'DELETE FROM "customer_order" WHERE id = $1', order_id
                )
            for ticket_id in ticket_ids:
                await conn.execute(
                    "DELETE FROM counter_ticket WHERE id = $1", ticket_id
                )
            for line_id in line_ids:
                await conn.execute(
                    "DELETE FROM scale_pending_line WHERE id = $1", line_id
                )
            await conn.execute("DELETE FROM hardware_event WHERE batch_id = $1", bid)
            await conn.execute("DELETE FROM stock_movement WHERE batch_id = $1", bid)
            await conn.execute(
                "DELETE FROM inventory_reservation WHERE batch_id = $1", bid
            )
            await conn.execute("DELETE FROM inventory_batch WHERE id = $1", bid)
            await conn.execute("DELETE FROM stock_location WHERE id = $1", lid)
            await conn.execute("DELETE FROM product_variant WHERE id = $1", vid)
            await conn.execute("DELETE FROM product WHERE id = $1", pid)
