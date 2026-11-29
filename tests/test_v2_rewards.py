"""v2 奖励地基单元测试：毛利率分档纯函数 + DDL 断言（无 DB）。"""

from decimal import Decimal

from app.v2_rewards import (
    V2_DDL,
    line_reward_cents,
    margin_rate,
    tier_rate,
)


def _margin(price: int, cost: int) -> Decimal:
    m = margin_rate(price, cost)
    assert m is not None
    return m


def test_margin_rate_basic():
    assert _margin(1000, 900) == Decimal("0.1")
    assert margin_rate(1000, None) is None
    assert margin_rate(0, 100) is None
    assert margin_rate(-5, 100) is None


def test_tier_boundaries():
    # 毛利率 <5% → 0
    assert tier_rate(Decimal("0.0499")) == Decimal("0")
    assert tier_rate(_margin(10000, 9501)) == Decimal("0")  # 4.99%
    # 5% 整 → 1%
    assert tier_rate(Decimal("0.05")) == Decimal("0.01")
    assert tier_rate(_margin(10000, 9500)) == Decimal("0.01")
    # 9.99% → 1%
    assert tier_rate(_margin(10000, 9001)) == Decimal("0.01")
    # 10% 整 → 3%
    assert tier_rate(Decimal("0.10")) == Decimal("0.03")
    assert tier_rate(_margin(10000, 9000)) == Decimal("0.03")
    # 14.99% → 3%
    assert tier_rate(_margin(10000, 8501)) == Decimal("0.03")
    # 15% 整 → 8%
    assert tier_rate(Decimal("0.15")) == Decimal("0.08")
    assert tier_rate(_margin(10000, 8500)) == Decimal("0.08")
    # 无毛利数据 → 0
    assert tier_rate(None) == Decimal("0")


def test_line_reward_rounding():
    # 净额 100.00 元，毛利 15% → 8% → 800 分
    assert line_reward_cents(10000, 1000, 850) == 800
    # 净额 33.33 元，毛利 10% → 3% → 99.99 → 100 分（四舍五入）
    assert line_reward_cents(3333, 1000, 900) == 100
    # 净额 10.50 元，毛利 5% → 1% → 10.5 → 11 分（HALF_UP）
    assert line_reward_cents(1050, 1000, 950) == 11
    # 无进价 → 0；净额非正 → 0；低毛利 → 0
    assert line_reward_cents(10000, 1000, None) == 0
    assert line_reward_cents(0, 1000, 500) == 0
    assert line_reward_cents(10000, 1000, 990) == 0


def test_ddl_contents():
    assert "cost_price_cents" in V2_DDL
    assert "cash_voucher_balance_cents" in V2_DDL
    assert "cash_voucher_ledger" in V2_DDL
    assert "expires_at" in V2_DDL
    assert "voucher_ledger" not in V2_DDL.replace("cash_voucher_ledger", "")
