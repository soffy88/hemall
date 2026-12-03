"""v4 会员日特价购测试（2026-12-04 新增）。

口径：每周六（北京时间）会员购买设有会员日特价的商品按特价计，
特价行不叠 98 折（从合资格池剔除）；非周六、非会员不生效。
纯函数 + compose_discounts 集成（无 DB）+ 设置 API 落库（需 TEST_PG_DSN）。
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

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
    assert is_member_day(datetime(2026, 12, 4, 17, 30, tzinfo=timezone.utc)) is True
    # 周六 16:30 UTC = 周日 00:30 北京时间 → 不是会员日
    assert is_member_day(datetime(2026, 12, 5, 16, 30, tzinfo=timezone.utc)) is False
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
