"""v2 奖励地基单元测试：毛利率分档纯函数 + DDL 断言（无 DB）。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.cangzhu import expired_unspent_cents
from app.v2_binding import normalize_phone
from app.v2_owner import cooling_off_refundable
from app.v2_rewards import (
    V2_DDL,
    compute_order_rewards,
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
    # 2026-12-01 补缺：代金券抵扣落单列 + expiry 账本 kind
    assert "cash_voucher_redeemed_cents" in V2_DDL
    assert "'expiry'" in V2_DDL


# ── 到期 FIFO 纯函数 ────────────────────────────────────────────────

_T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def test_expiry_full_amount_unused():
    grants = [(500, _T0 + timedelta(days=7), _T0)]
    assert expired_unspent_cents(grants, [], _T0 + timedelta(days=8)) == 500
    assert expired_unspent_cents(grants, [], _T0 + timedelta(days=6)) == 0


def test_expiry_partial_spend():
    grants = [(500, _T0 + timedelta(days=7), _T0)]
    debits = [(200, _T0 + timedelta(days=2))]
    assert expired_unspent_cents(grants, debits, _T0 + timedelta(days=8)) == 300


def test_expiry_fifo_consumes_earliest_expiry_first():
    grants = [
        (500, _T0 + timedelta(days=7), _T0),  # 礼券先到期
        (1000, _T0 + timedelta(days=31), _T0 + timedelta(days=1)),  # 奖励券
    ]
    debits = [(600, _T0 + timedelta(days=2))]  # 先抵礼券 500 + 奖励 100
    # 礼券已用完 → 第 8 天无过期；奖励剩 900 → 第 32 天过期 900
    assert expired_unspent_cents(grants, debits, _T0 + timedelta(days=8)) == 0
    assert expired_unspent_cents(grants, debits, _T0 + timedelta(days=32)) == 900


def test_expiry_legacy_grant_without_expiry_never_expires():
    grants = [(700, None, _T0)]
    assert expired_unspent_cents(grants, [], _T0 + timedelta(days=365)) == 0


def test_expiry_debit_before_grant_cannot_consume_it():
    grants = [(500, _T0 + timedelta(days=12), _T0 + timedelta(days=5))]
    debits = [(500, _T0 + timedelta(days=1))]  # 发放前发生的扣减
    assert expired_unspent_cents(grants, debits, _T0 + timedelta(days=13)) == 500


def test_expiry_prior_expiry_row_prevents_double_count():
    grants = [(500, _T0 + timedelta(days=7), _T0)]
    debits = [(500, _T0 + timedelta(days=8))]  # 已记的到期冲销
    assert expired_unspent_cents(grants, debits, _T0 + timedelta(days=9)) == 0


def test_compute_order_rewards_tiers_and_exclusion():
    lines = [
        # 高毛利品：标价 10 元/件，2 件 20 元，进价 8 元（毛利 20% → 8%）
        {
            "line_total_cents": 2000,
            "unit_price_cents": 1000,
            "cost_price_cents": 800,
            "voucher_excluded": False,
        },
        # 低毛利品：标价 10 元，进价 9.6 元（毛利 4% → 0）
        {
            "line_total_cents": 1000,
            "unit_price_cents": 1000,
            "cost_price_cents": 960,
            "voucher_excluded": False,
        },
        # 排除品：不计
        {
            "line_total_cents": 5000,
            "unit_price_cents": 5000,
            "cost_price_cents": 1000,
            "voucher_excluded": True,
        },
    ]
    r = compute_order_rewards(lines, deductions_cents=0)
    # 会员价后：2000*0.98=1960 → 8% = 156.8 → 157；1000*0.98=980 → 0
    assert r["base_cents"] == 1960 + 980
    assert r["total_cents"] == 157


def test_compute_order_rewards_voucher_deduction_shrinks_base():
    lines = [
        {
            "line_total_cents": 10000,
            "unit_price_cents": 10000,
            "cost_price_cents": 8500,
            "voucher_excluded": False,
        },
    ]
    # 会员价后 9800；券抵扣 4900 → 基数 4900；毛利 15% → 8% → 392
    r = compute_order_rewards(lines, deductions_cents=4900)
    assert r["base_cents"] == 4900
    assert r["total_cents"] == 392


def test_compute_order_rewards_no_cost_no_reward():
    lines = [
        {
            "line_total_cents": 10000,
            "unit_price_cents": 10000,
            "cost_price_cents": None,
            "voucher_excluded": False,
        },
    ]
    r = compute_order_rewards(lines, deductions_cents=0)
    assert r["total_cents"] == 0
    assert r["base_cents"] == 9800


def test_normalize_phone():
    assert normalize_phone("13800138000") == "13800138000"
    assert normalize_phone("+86 138-0013-8000") == "13800138000"
    assert normalize_phone("8613800138000") == "13800138000"
    assert normalize_phone("12345") is None
    assert normalize_phone("") is None
    assert normalize_phone(None) is None
    assert normalize_phone("23800138000") is None


def test_cooling_off_refundable():
    paid = datetime(2026, 12, 1, tzinfo=UTC)
    assert cooling_off_refundable(paid, False, now=paid + timedelta(days=6))
    assert cooling_off_refundable(paid, False, now=paid + timedelta(days=7))
    assert not cooling_off_refundable(paid, False, now=paid + timedelta(days=7, seconds=1))
    assert not cooling_off_refundable(paid, True, now=paid + timedelta(days=1))
    assert not cooling_off_refundable(None, False, now=paid)
