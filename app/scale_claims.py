"""app.scale_claims — 会员认领秤称重记录（自助结算 Phase A，2026-12-02）。

背景：托利多自助秤称重打签后，交易经桥自动入账为匿名的
scale_pending_line（见 app.scale_pending）。顾客无法在秤上登录，
故用「认领」把记录归到会员账户，为后续小程序自助结算/微信支付做准备：

- 扫签认领（主路径）：顾客扫标签条码（或输入条码号），后端用
  app.scale_barcode 解析出商品号/重量/总价，在未认领的待结算记录中
  精确匹配（同变体 + 同重量 + 秤总价容差内 + 12 小时内），原子认领。
- 列表认领（兜底）：标签破损时，从最近 2 小时的未认领记录里按
  商品/重量/金额/时间挑自己的一笔认领（单店场景，记录只展示必要字段）。
- 我的待结算：已认领记录 + 应付试算（quote）。试算与柜台结算同一套
  纯函数口径（app.cangzhu.compose_discounts + 代金券封顶），但不持有、
  不落账，仅供展示；正式结算时以 app.counter_member 的事务内计算为准。

认领是咨询性的：不改变记录的 pending 状态，柜台仍可结算已认领记录
（顾客改走柜台时无需先释放）；自助结账会话（Phase B）再做锁定。

Phase A2（扫码购，2026-12-02）：同一个扫码入口再支持包装商品条码——
顾客扫商品自身条码（EAN 等）→ 按 product_variant.barcode 查商品 →
加入自助购物车（self_scan_cart_item，可改数量/删除）；扫到的是称重
标签则走认领。购物车 = 已认领称重行 + 扫码件，两部分合并试算。
商品条码由店员到货时绑定（POST /admin/scale/bind-barcode）。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .deps import get_current_customer, require_staff_role

logger = logging.getLogger("hemall.scale_claims")

router = APIRouter(prefix="/store/scale-claims", tags=["scale-claims"])

_CLAIM_SCHEMA = """
ALTER TABLE scale_pending_line ADD COLUMN IF NOT EXISTS claimed_by UUID;
ALTER TABLE scale_pending_line ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_scale_pending_claimed
    ON scale_pending_line (claimed_by, status);
ALTER TABLE product_variant ADD COLUMN IF NOT EXISTS barcode TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_variant_barcode
    ON product_variant (barcode) WHERE barcode IS NOT NULL;
CREATE TABLE IF NOT EXISTS self_scan_cart_item (
    id UUID PRIMARY KEY,
    customer_id UUID NOT NULL,
    variant_id UUID NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (customer_id, variant_id)
);
CREATE INDEX IF NOT EXISTS idx_self_scan_cart_customer
    ON self_scan_cart_item (customer_id, created_at);
"""

SCAN_WINDOW_HOURS = 12
RECENT_WINDOW_HOURS = 2
RECENT_LIMIT = 30


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        from .db_recovery import kick_pool_recovery

        kick_pool_recovery(request.app)
        raise HTTPException(503, "database not ready")
    return pool


async def ensure_claims_schema(conn: Any) -> None:
    for stmt in _CLAIM_SCHEMA.split(";"):
        if stmt.strip():
            await conn.execute(stmt)


def _line_out(row: Any) -> dict:
    out = dict(row)
    for key in ("id", "variant_id", "claimed_by"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    for key in ("created_at", "claimed_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    out.pop("order_id", None)
    out.pop("ticket_id", None)
    out.pop("settled_at", None)
    out.pop("created_by", None)
    return out


async def _claim_row(conn: Any, line_id: Any, customer_id: str) -> Any | None:
    """原子认领：仅当记录仍 pending 且未被认领时成功。"""
    return await conn.fetchrow(
        "UPDATE scale_pending_line SET claimed_by = $2, claimed_at = now() "
        "WHERE id = $1 AND status = 'pending' AND claimed_by IS NULL "
        "RETURNING *",
        line_id,
        uuid.UUID(customer_id),
    )


async def compute_claim_quote(conn: Any, customer_id: str, lines: list[Any]) -> dict:
    """应付试算（只读，不持有不落账）：与柜台结算同口径。

    lines 为带 variant_id/amount_cents 的行（称重认领行与扫码件通用）。
    合资格池 = 非 voucher_excluded 且非 night_clearance 的行（同线上）；
    会员价 → 购物券（满 29 门槛在 compose_discounts 内）→ 代金券封顶。
    会员日特价（v4）：周六特价行单独算折扣并退出合资格池（不叠 98 折）。
    余额为当前账面值（未做到期冲销），正式结算时复核，故标记 estimate。
    """
    from .cangzhu import compose_discounts, get_voucher_balance
    from .v2_rewards import get_cash_voucher_balance

    entries = [(r["variant_id"], int(r["amount_cents"])) for r in lines]
    subtotal = sum(amount for _, amount in entries)
    variant_ids = list({vid for vid, _ in entries})
    flags: dict[str, Any] = {}
    if variant_ids:
        from .v2_member_day import EFFECTIVE_UNIT_PRICE_SQL

        flags = {
            str(r["id"]): r
            for r in await conn.fetch(
                "SELECT pv.id, COALESCE(p.voucher_excluded, false) AS voucher_excluded, "
                "COALESCE(p.night_clearance, false) AS night_clearance, "
                f"{EFFECTIVE_UNIT_PRICE_SQL} AS unit_price_cents, "
                "pv.member_day_price_cents "
                "FROM product_variant pv JOIN product p ON p.id = pv.product_id "
                "WHERE pv.id = ANY($1)",
                variant_ids,
            )
        }

    def _excluded(variant_id: Any) -> bool:
        f = flags.get(str(variant_id))
        return bool(f and (f["voucher_excluded"] or f["night_clearance"]))

    from .v2_member_day import member_day_specials

    _md_lines = []
    for vid, amount in entries:
        f = flags.get(str(vid))
        _md_lines.append(
            {
                "line_total_cents": amount,
                "unit_price_cents": int(f["unit_price_cents"] or 0) if f else 0,
                "member_day_price_cents": f["member_day_price_cents"] if f else None,
                "voucher_excluded": bool(f and f["voucher_excluded"]),
                "night_clearance": bool(f and f["night_clearance"]),
            }
        )
    _special_cents, _special_idx = member_day_specials(_md_lines, is_member=True)
    eligible = sum(
        amount
        for i, (vid, amount) in enumerate(entries)
        if not _excluded(vid) and i not in _special_idx
    )
    voucher_balance = await get_voucher_balance(conn, customer_id)
    composed = compose_discounts(
        eligible, voucher_balance, is_member=True, night_cents=0, special_cents=_special_cents
    )
    discount = int(composed["total_cents"])
    cash_balance = await get_cash_voucher_balance(conn, customer_id)
    cash = min(int(cash_balance), max(0, subtotal - discount)) if cash_balance > 0 else 0
    return {
        "subtotal_cents": subtotal,
        "member_discount_cents": int(composed["member_cents"]),
        "member_day_cents": int(composed["special_cents"]),
        "voucher_cents": int(composed["voucher_cents"]),
        "cash_voucher_cents": cash,
        "discount_cents": discount + cash,
        "payable_cents": max(0, subtotal - discount - cash),
        "estimate": True,
    }


class ScanClaimRequest(BaseModel):
    barcode: str


@router.post("/scan")
async def scan_and_add(
    request: Request,
    data: ScanClaimRequest,
    principal: dict = Depends(get_current_customer),
):
    """统一扫码入口：称重标签 → 认领；商品条码 → 加入自助购物车。

    标签识别：18 位数字且以 2 开头（标签格式 2AAAAAABBBBBQQQQQC）。
    其余按商品条码查 product_variant.barcode。
    """
    from .scale_barcode import LabelBarcodeError, parse_label_barcode, resolve_label

    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    code = data.barcode.strip()
    if len(code) == 18 and code.isdigit() and code.startswith("2"):
        try:
            parsed = parse_label_barcode(code)
        except LabelBarcodeError as exc:
            raise HTTPException(422, f"标签条码不合法: {exc}") from exc
        resolved = await resolve_label(pool, code)
        if resolved["variant"] is None:
            raise HTTPException(404, "标签商品号未登记")
        variant_id = resolved["variant"]["variant_id"]
        async with pool.acquire() as conn:
            await ensure_claims_schema(conn)
            candidate = await conn.fetchrow(
                "SELECT id FROM scale_pending_line "
                "WHERE status = 'pending' AND claimed_by IS NULL "
                "AND variant_id = $1 AND weight_grams = $2 "
                "AND ABS(scale_total_cents - $3) <= 2 "
                "AND created_at > now() - make_interval(hours => $4) "
                "ORDER BY created_at ASC LIMIT 1",
                uuid.UUID(variant_id),
                int(parsed["weight_g"]),
                int(parsed["total_cents"]),
                SCAN_WINDOW_HOURS,
            )
            if candidate is None:
                raise HTTPException(
                    404, "未找到对应的待结算称重记录（可能已认领/已结算，或标签与记录对不上）"
                )
            row = await _claim_row(conn, candidate["id"], customer_id)
            if row is None:
                raise HTTPException(409, "这笔记录刚被认领或已结算")
        return {"kind": "weigh", "line": _line_out(row), "parsed": parsed}

    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        variant = await conn.fetchrow(
            "SELECT pv.id, pv.sku_code, pv.unit_price_cents, p.title AS name "
            "FROM product_variant pv JOIN product p ON p.id = pv.product_id "
            "WHERE pv.barcode = $1 AND pv.deleted_at IS NULL AND pv.status = 'active' "
            "AND p.deleted_at IS NULL AND p.status = 'published'",
            code,
        )
        if variant is None:
            raise HTTPException(404, "商品条码未登记（新到货商品请先由店员绑定条码，或到柜台结算）")
        if not variant["unit_price_cents"]:
            raise HTTPException(422, "该商品尚未定价")
        item = await conn.fetchrow(
            "INSERT INTO self_scan_cart_item (id, customer_id, variant_id, quantity) "
            "VALUES ($1, $2, $3, 1) "
            "ON CONFLICT (customer_id, variant_id) DO UPDATE "
            "SET quantity = self_scan_cart_item.quantity + 1, updated_at = now() "
            "RETURNING id, variant_id, quantity",
            uuid.uuid4(),
            uuid.UUID(customer_id),
            variant["id"],
        )
    return {
        "kind": "piece",
        "item": {
            "id": str(item["id"]),
            "variant_id": str(item["variant_id"]),
            "sku_code": variant["sku_code"],
            "name": variant["name"],
            "unit_price_cents": variant["unit_price_cents"],
            "quantity": item["quantity"],
            "amount_cents": variant["unit_price_cents"] * item["quantity"],
        },
    }


@router.get("/recent")
async def recent_unclaimed(
    request: Request,
    principal: dict = Depends(get_current_customer),
):
    """最近未认领的称重记录（兜底认领列表，只含识别所需的字段）。"""
    pool = _pool(request)
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        rows = await conn.fetch(
            "SELECT id, name, sku_code, pricing_mode, weight_grams, quantity, "
            "amount_cents, created_at FROM scale_pending_line "
            "WHERE status = 'pending' AND claimed_by IS NULL "
            "AND created_at > now() - make_interval(hours => $1) "
            "ORDER BY created_at DESC LIMIT $2",
            RECENT_WINDOW_HOURS,
            RECENT_LIMIT,
        )
    return {"lines": [_line_out(r) for r in rows]}


@router.post("/{line_id}/claim")
async def claim_by_id(
    request: Request,
    line_id: str,
    principal: dict = Depends(get_current_customer),
):
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    try:
        line_uuid = uuid.UUID(line_id)
    except ValueError:
        raise HTTPException(404, "line not found") from None
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        row = await _claim_row(conn, line_uuid, customer_id)
    if row is None:
        raise HTTPException(409, "记录不存在、已被认领或已结算")
    return {"line": _line_out(row)}


@router.get("/mine")
async def my_claims(
    request: Request,
    principal: dict = Depends(get_current_customer),
):
    """我认领的待结算记录 + 应付试算。"""
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        rows = await conn.fetch(
            "SELECT * FROM scale_pending_line "
            "WHERE status = 'pending' AND claimed_by = $1 "
            "ORDER BY created_at ASC",
            uuid.UUID(customer_id),
        )
        quote = await compute_claim_quote(conn, customer_id, list(rows))
    return {"lines": [_line_out(r) for r in rows], "quote": quote}


@router.post("/{line_id}/release")
async def release_claim(
    request: Request,
    line_id: str,
    principal: dict = Depends(get_current_customer),
):
    """释放认领（认错了/改走柜台）。仅能释放自己认领的待结算记录。"""
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    try:
        line_uuid = uuid.UUID(line_id)
    except ValueError:
        raise HTTPException(404, "line not found") from None
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        row = await conn.fetchrow(
            "UPDATE scale_pending_line SET claimed_by = NULL, claimed_at = NULL "
            "WHERE id = $1 AND claimed_by = $2 AND status = 'pending' RETURNING *",
            line_uuid,
            uuid.UUID(customer_id),
        )
    if row is None:
        raise HTTPException(409, "记录不存在、不是你认领的或已结算")
    return {"line": _line_out(row)}


# ──────────────────────────────────────────────────────────────────────────────
# 自助购物车（扫码件）与合并试算
# ──────────────────────────────────────────────────────────────────────────────


async def _cart_piece_rows(conn: Any, customer_id: str) -> list[dict]:
    rows = await conn.fetch(
        "SELECT ci.id, ci.variant_id, ci.quantity, pv.sku_code, "
        "pv.unit_price_cents, p.title AS name "
        "FROM self_scan_cart_item ci "
        "JOIN product_variant pv ON pv.id = ci.variant_id AND pv.deleted_at IS NULL "
        "JOIN product p ON p.id = pv.product_id AND p.deleted_at IS NULL "
        "WHERE ci.customer_id = $1 ORDER BY ci.created_at ASC",
        uuid.UUID(customer_id),
    )
    out = []
    for r in rows:
        d = dict(r)
        d["id"] = str(d["id"])
        d["variant_id"] = str(d["variant_id"])
        d["amount_cents"] = int(d["unit_price_cents"] or 0) * int(d["quantity"])
        out.append(d)
    return out


@router.get("/cart")
async def my_cart(
    request: Request,
    principal: dict = Depends(get_current_customer),
):
    """自助购物车：已认领称重行 + 扫码件 + 合并应付试算。"""
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        weigh = await conn.fetch(
            "SELECT * FROM scale_pending_line "
            "WHERE status = 'pending' AND claimed_by = $1 "
            "ORDER BY created_at ASC",
            uuid.UUID(customer_id),
        )
        pieces = await _cart_piece_rows(conn, customer_id)
        entries = [
            {"variant_id": r["variant_id"], "amount_cents": r["amount_cents"]} for r in weigh
        ]
        entries += [
            {"variant_id": uuid.UUID(x["variant_id"]), "amount_cents": x["amount_cents"]}
            for x in pieces
        ]
        quote = await compute_claim_quote(conn, customer_id, entries)
    return {
        "weigh_lines": [_line_out(r) for r in weigh],
        "piece_items": pieces,
        "quote": quote,
    }


class CartQuantityRequest(BaseModel):
    quantity: int


@router.post("/cart/items/{item_id}/quantity")
async def set_cart_item_quantity(
    request: Request,
    item_id: str,
    data: CartQuantityRequest,
    principal: dict = Depends(get_current_customer),
):
    """改扫码件数量（0 = 删除，上限 99）。"""
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    try:
        item_uuid = uuid.UUID(item_id)
    except ValueError:
        raise HTTPException(404, "item not found") from None
    qty = int(data.quantity)
    if qty < 0 or qty > 99:
        raise HTTPException(422, "quantity out of range")
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        if qty == 0:
            deleted = await conn.execute(
                "DELETE FROM self_scan_cart_item WHERE id = $1 AND customer_id = $2",
                item_uuid,
                uuid.UUID(customer_id),
            )
            if deleted.endswith(" 0"):
                raise HTTPException(404, "item not found")
            return {"removed": True}
        row = await conn.fetchrow(
            "UPDATE self_scan_cart_item SET quantity = $3, updated_at = now() "
            "WHERE id = $1 AND customer_id = $2 RETURNING id",
            item_uuid,
            uuid.UUID(customer_id),
            qty,
        )
    if row is None:
        raise HTTPException(404, "item not found")
    return {"id": str(row["id"]), "quantity": qty}


@router.post("/cart/items/{item_id}/remove")
async def remove_cart_item(
    request: Request,
    item_id: str,
    principal: dict = Depends(get_current_customer),
):
    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    try:
        item_uuid = uuid.UUID(item_id)
    except ValueError:
        raise HTTPException(404, "item not found") from None
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        deleted = await conn.execute(
            "DELETE FROM self_scan_cart_item WHERE id = $1 AND customer_id = $2",
            item_uuid,
            uuid.UUID(customer_id),
        )
    if deleted.endswith(" 0"):
        raise HTTPException(404, "item not found")
    return {"removed": True}


# ──────────────────────────────────────────────────────────────────────────────
# 店员：商品条码绑定（到货时扫一次，之后顾客可自助扫码购）
# ──────────────────────────────────────────────────────────────────────────────

admin_router = APIRouter(prefix="/admin/scale", tags=["scale"])


class BindBarcodeRequest(BaseModel):
    sku_code: str
    barcode: str


@admin_router.post("/bind-barcode")
async def bind_barcode(
    request: Request,
    data: BindBarcodeRequest,
    principal: dict = Depends(require_staff_role("admin", "support", "staff")),
):
    """把商品自身条码绑定到变体。条码已被其它变体占用 → 409。"""
    pool = _pool(request)
    code = data.barcode.strip()
    if not code:
        raise HTTPException(422, "barcode required")
    async with pool.acquire() as conn:
        await ensure_claims_schema(conn)
        variant = await conn.fetchrow(
            "SELECT id FROM product_variant WHERE sku_code = $1 AND deleted_at IS NULL",
            data.sku_code,
        )
        if variant is None:
            raise HTTPException(404, "sku not found")
        clash = await conn.fetchrow(
            "SELECT sku_code FROM product_variant WHERE barcode = $1 AND id <> $2",
            code,
            variant["id"],
        )
        if clash is not None:
            raise HTTPException(409, f"条码已绑定到 {clash['sku_code']}")
        await conn.execute(
            "UPDATE product_variant SET barcode = $1 WHERE id = $2",
            code,
            variant["id"],
        )
    return {"sku_code": data.sku_code, "barcode": code}
