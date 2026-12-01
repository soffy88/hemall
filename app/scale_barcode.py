"""托利多自助秤称重标签条码解析（店内码，Code128）。

格式（秤 ItemDB Barcode 定义 `2AAAAAABBBBBQQQQQC`，共 18 位数字）：
    2 | 商品号(6) | 总价分(5) | 重量克(5) | 校验位(1, GS1 变体)

2026-12-01 实物标签验证：土豆 330011 / 0.97 元 / 162 g
    -> 233001100097001629（校验位 9 验算通过）。

收银扫签时以条码里的重量为准，按 HEMALL 系统现价（分/斤）重算总价，
与标签总价交叉核对（容差来自秤端以元/kg 计价的舍入）。
"""

from __future__ import annotations

LABEL_BARCODE_LENGTH = 18
LABEL_BARCODE_PREFIX = "2"
PRICE_TOLERANCE_CENTS = 2


class LabelBarcodeError(ValueError):
    """条码不合法（长度/字符/前缀/校验位）。"""


def gs1_check_digit(first17: str) -> int:
    """GS1 校验位：对前 17 位自右起权重 3,1 交替（最右位权重 3）。"""
    total = 0
    for i, ch in enumerate(reversed(first17)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - total % 10) % 10


def parse_label_barcode(code: str) -> dict:
    """解析 18 位店内码，返回 {item_code, total_cents, weight_g}。"""
    code = (code or "").strip()
    if len(code) != LABEL_BARCODE_LENGTH or not code.isdigit():
        raise LabelBarcodeError(f"长度或字符不合法: {code!r}")
    if not code.startswith(LABEL_BARCODE_PREFIX):
        raise LabelBarcodeError(f"非店内称重码（应以 2 开头）: {code!r}")
    if gs1_check_digit(code[:17]) != int(code[17]):
        raise LabelBarcodeError(f"校验位不符: {code!r}")
    return {
        "item_code": code[1:7],
        "total_cents": int(code[7:12]),
        "weight_g": int(code[12:17]),
    }


def recompute_total_cents(weight_g: int, unit_price_cents_per_jin: int) -> int:
    """按系统现价（分/斤，500g）重算总价（分），四舍五入。"""
    return (weight_g * unit_price_cents_per_jin + 250) // 500


def price_matches(label_total_cents: int, recomputed_cents: int) -> bool:
    return abs(label_total_cents - recomputed_cents) <= PRICE_TOLERANCE_CENTS


async def ensure_scale_label_map_schema(pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scale_label_item_map (
                item_code TEXT PRIMARY KEY,
                sku_code TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )


async def resolve_label(pool, code: str) -> dict:
    """解析条码并解析到 HEMALL 变体，附系统价重算与核对结果。

    条码本身不合法抛 LabelBarcodeError；商品号未登记返回
    {parsed: ..., variant: None}，由调用方决定报错口径。
    """
    parsed = parse_label_barcode(code)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT v.id AS variant_id, v.sku_code, p.title AS name,
                   v.pricing_mode, v.unit_price_cents,
                   v.status AS variant_status, p.status AS product_status
            FROM scale_label_item_map m
            JOIN product_variant v
              ON v.sku_code = m.sku_code AND v.deleted_at IS NULL
            JOIN product p
              ON p.id = v.product_id AND p.deleted_at IS NULL
            WHERE m.item_code = $1
            """,
            parsed["item_code"],
        )
    if row is None:
        return {"parsed": parsed, "variant": None}
    variant = dict(row)
    variant["variant_id"] = str(variant["variant_id"])
    recomputed = None
    matched = None
    if variant.get("pricing_mode") == "weight" and variant.get("unit_price_cents"):
        recomputed = recompute_total_cents(parsed["weight_g"], variant["unit_price_cents"])
        matched = price_matches(parsed["total_cents"], recomputed)
    return {
        "parsed": parsed,
        "variant": variant,
        "recomputed_total_cents": recomputed,
        "price_match": matched,
    }
