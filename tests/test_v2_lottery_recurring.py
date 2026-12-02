"""抽奖常态化（app.v2_lottery）：每月最后一天为抽奖日。

覆盖：开放日判定（月末/周六会员日不开/普通日）、常态化未到起始日
不开、抽奖日惰性发放 lotteryday 机会（幂等、可跨月累积）、周六
会员日不发机会且抽奖被拒、月末可抽。活动期窗口在本文件内设为
已结束，单独验证常态化路径。需真实 Postgres（TEST_PG_DSN），否则跳过。
"""

from __future__ import annotations

import os
import uuid
from datetime import date

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

pytestmark = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")

SAT = date(2026, 12, 19)  # 周六会员日（不开放抽奖）
MON = date(2026, 12, 15)  # 周一（活动期次日，普通日）
MONTH_END = date(2026, 12, 31)  # 周四，月末抽奖日
MONTH_END2 = date(2027, 1, 31)  # 周日，月末抽奖日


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
        # 活动期窗口已结束 + 常态化开启（起始 12-15）
        await conn.execute(
            "UPDATE lottery_config SET starts_at = '2026-12-05T00:00:00+08:00', "
            "ends_at = '2026-12-14T23:59:59+08:00', recurring_enabled = TRUE, "
            "recurring_from = '2026-12-15' WHERE id = 1"
        )
    yield p
    await p.close()


async def _seed_customer(pool) -> str:
    cid = uuid.uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, name, status, '
            "voucher_balance_cents, cash_voucher_balance_cents) "
            "VALUES ($1, $2, $3, '常态化测试会员', 'active', 0, 0)",
            cid,
            f"lotr-{uuid.uuid4().hex[:10]}@example.invalid",
            f"199{uuid.uuid4().int % 10**8:08d}",
        )
    return str(cid)


def test_open_day_logic():
    from app.v2_lottery import _is_open_day

    assert _is_open_day(MONTH_END) is True
    assert _is_open_day(MONTH_END2) is True  # 周日但月末
    assert _is_open_day(date(2027, 2, 28)) is True  # 非闰年月末
    assert _is_open_day(SAT) is False  # 周六会员日不抽奖
    assert _is_open_day(date(2026, 12, 12)) is False  # 开业日周六也不抽
    assert _is_open_day(MON) is False
    assert _is_open_day(date(2027, 3, 1)) is False


async def test_lotteryday_chance_idempotent_and_accumulates(pool):
    from app.v2_lottery import get_lottery_status

    cid = await _seed_customer(pool)
    status = await get_lottery_status(pool, cid, today=MONTH_END)
    assert status["campaign"]["open_now"] is True
    assert status["campaign"]["recurring_open_today"] is True
    assert status["chances_left"] == 2  # 注册礼 1 + 抽奖日 1
    # 同日再查不重复发
    status = await get_lottery_status(pool, cid, today=MONTH_END)
    assert status["chances_left"] == 2
    # 下个月末再 +1（可攒）
    status = await get_lottery_status(pool, cid, today=MONTH_END2)
    assert status["chances_left"] == 3


async def test_saturday_member_day_no_chance_and_draw_rejected(pool):
    from app.v2_lottery import LotteryError, get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    status = await get_lottery_status(pool, cid, today=SAT)
    assert status["campaign"]["open_now"] is False
    assert status["campaign"]["recurring_open_today"] is False
    assert status["chances_left"] == 1  # 只有注册礼
    with pytest.raises(LotteryError) as exc:
        await perform_draw(pool, cid, today=SAT)
    assert exc.value.code == "lottery_not_open"


async def test_normal_day_no_chance_and_draw_rejected(pool):
    from app.v2_lottery import LotteryError, get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    status = await get_lottery_status(pool, cid, today=MON)
    assert status["campaign"]["open_now"] is False
    assert status["chances_left"] == 1  # 只有注册礼
    with pytest.raises(LotteryError) as exc:
        await perform_draw(pool, cid, today=MON)
    assert exc.value.code == "lottery_not_open"


async def test_draw_on_month_end_works(pool):
    from app.v2_lottery import get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE lottery_prize SET probability_bp = 0 WHERE tier <> 5")
        await conn.execute("UPDATE lottery_prize SET probability_bp = 10000 WHERE tier = 5")
    status = await get_lottery_status(pool, cid, today=MONTH_END)
    assert status["campaign"]["recurring_open_today"] is True
    assert status["chances_left"] == 2
    draw = await perform_draw(pool, cid, today=MONTH_END)
    assert draw["prize_tier"] == 5
    status = await get_lottery_status(pool, cid, today=MONTH_END)
    assert status["chances_left"] == 1


async def test_recurring_not_started_yet(pool):
    from app.v2_lottery import LotteryError, get_lottery_status, perform_draw

    cid = await _seed_customer(pool)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE lottery_config SET recurring_from = '2027-01-01' WHERE id = 1")
    status = await get_lottery_status(pool, cid, today=MONTH_END)
    assert status["campaign"]["open_now"] is False
    assert status["campaign"]["recurring_open_today"] is False
    assert status["chances_left"] == 1
    with pytest.raises(LotteryError) as exc:
        await perform_draw(pool, cid, today=MONTH_END)
    assert exc.value.code == "lottery_not_open"
