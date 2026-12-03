"""小宋菜园 v4 会员日特价购（2026-12-04 用户拍板新增，会员日福利之一）。

口径：
- 每周六（会员日，北京时间）当天，会员购买设有「会员日特价」
  （product_variant.member_day_price_cents）的商品时，该行按特价计价；
  特价行不再叠加会员价 98 折（特价品本就在 98 折除外清单内），也
  不计入购物券满 29 的合资格池（与夜市行同口径处理）。
- 非会员、非周六：特价不生效，按标价（及原有会员规则）走。
- 特价按行折扣额实现：行折扣 = 行金额 − 行金额 × 特价 ÷ 标价
  （按比例折算，称重行与按件行同口径），汇总后经
  cangzhu.compose_discounts 的 special_cents 通道叠加到订单折扣。
- 特价以商品变体（variant）为粒度设置，与 unit_price_cents 同口径
  （称重品为分/斤、按件品为分/件）；NULL 表示未设特价。
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.cangzhu import NIGHT_MARKET_TZ

BEIJING_TZ = NIGHT_MARKET_TZ  # 北京时间（UTC+8 固定偏移，与夜市口径一致）
MEMBER_DAY_WEEKDAY = 5  # 周六（Monday=0）

MEMBER_DAY_DDL: tuple[str, ...] = (
    "ALTER TABLE product_variant ADD COLUMN IF NOT EXISTS "
    "member_day_price_cents INT "
    "CHECK (member_day_price_cents IS NULL OR member_day_price_cents >= 0)",
)


async def ensure_member_day_schema(pool: Any) -> None:
    async with pool.acquire() as conn:
        for stmt in MEMBER_DAY_DDL:
            await conn.execute(stmt)


async def _ensure_on_conn(conn: Any) -> None:
    for stmt in MEMBER_DAY_DDL:
        await conn.execute(stmt)


# ── 纯计算（无 DB，可单元测试）─────────────────────────────────────


def _round_cents(amount: Decimal) -> int:
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def member_day_now() -> datetime:
    """当前北京时间。"""

    return datetime.now(BEIJING_TZ)


def is_member_day(now: datetime | None = None) -> bool:
    """是否为会员日（周六，北京时间）。

    now 为 None 取当前北京时间；naive 时间按北京时间墙上时间理解
    （与 cangzhu.night_discount_rate 同口径）；aware 时间先换算到
    北京时间再判定星期。
    """

    current = now if now is not None else member_day_now()
    local = current if current.tzinfo is None else current.astimezone(BEIJING_TZ)
    return local.weekday() == MEMBER_DAY_WEEKDAY


def line_special_discount_cents(
    line_total_cents: int,
    unit_price_cents: int,
    member_day_price_cents: int | None,
) -> int:
    """单行会员日特价折扣额（分）。

    特价未设、特价不低于标价、标价/行金额非正时均为 0。按比例折算：
    特价行金额 = 行金额 × 特价 ÷ 标价（四舍五入），折扣 = 行金额 − 特价行金额。
    """

    if member_day_price_cents is None:
        return 0
    if unit_price_cents <= 0 or line_total_cents <= 0:
        return 0
    if member_day_price_cents >= unit_price_cents:
        return 0
    special_total = _round_cents(
        Decimal(line_total_cents)
        * Decimal(member_day_price_cents)
        / Decimal(unit_price_cents)
    )
    return max(0, line_total_cents - special_total)


def member_day_specials(
    lines: list[dict[str, Any]],
    *,
    is_member: bool,
    now: datetime | None = None,
) -> tuple[int, set[int]]:
    """一批行 → (特价折扣合计分, 特价行下标集合)。

    lines 每行须含：line_total_cents、unit_price_cents、
    member_day_price_cents（可为 None），以及可选的 voucher_excluded /
    night_clearance（除外品与夜市行永不走特价）。非会员或非会员日
    返回 (0, 空集)。调用方须把特价行从 98 折合资格池中剔除（不叠加）。
    """

    if not is_member or not is_member_day(now):
        return 0, set()
    total = 0
    indexes: set[int] = set()
    for idx, line in enumerate(lines):
        if line.get("voucher_excluded") or line.get("night_clearance"):
            continue
        discount = line_special_discount_cents(
            int(line.get("line_total_cents") or 0),
            int(line.get("unit_price_cents") or 0),
            line.get("member_day_price_cents"),
        )
        if discount > 0:
            total += discount
            indexes.add(idx)
    return total, indexes


# ── 后台设置 ────────────────────────────────────────────────────────


async def set_member_day_price(
    pool: Any, *, variant_id: str, price_cents: int | None
) -> dict[str, Any]:
    """设置/清除某变体的会员日特价（price_cents=None 为清除）。

    变体不存在抛 ValueError；特价为负抛 ValueError。返回变体现状。
    """

    if price_cents is not None and price_cents < 0:
        raise ValueError("member_day price_cents must be >= 0 or null")
    async with pool.acquire() as conn:
        await _ensure_on_conn(conn)
        row = await conn.fetchrow(
            "UPDATE product_variant SET member_day_price_cents = $1 "
            "WHERE id = $2 "
            "RETURNING id, unit_price_cents, member_day_price_cents",
            price_cents,
            variant_id,
        )
    if row is None:
        raise ValueError(f"variant not found: {variant_id}")
    return {
        "variant_id": str(row["id"]),
        "unit_price_cents": int(row["unit_price_cents"]),
        "member_day_price_cents": (
            int(row["member_day_price_cents"])
            if row["member_day_price_cents"] is not None
            else None
        ),
    }
