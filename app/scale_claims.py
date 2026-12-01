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
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .deps import get_current_customer

logger = logging.getLogger("hemall.scale_claims")

router = APIRouter(prefix="/store/scale-claims", tags=["scale-claims"])

_CLAIM_SCHEMA = """
ALTER TABLE scale_pending_line ADD COLUMN IF NOT EXISTS claimed_by UUID;
ALTER TABLE scale_pending_line ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_scale_pending_claimed
    ON scale_pending_line (claimed_by, status);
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

    合资格池 = 非 voucher_excluded 且非 night_clearance 的行（同线上）；
    会员价 → 购物券（满 29 门槛在 compose_discounts 内）→ 代金券封顶。
    余额为当前账面值（未做到期冲销），正式结算时复核，故标记 estimate。
    """
    from .cangzhu import compose_discounts, get_voucher_balance
    from .v2_rewards import get_cash_voucher_balance

    subtotal = sum(int(r["amount_cents"]) for r in lines)
    variant_ids = list({r["variant_id"] for r in lines})
    flags: dict[str, Any] = {}
    if variant_ids:
        flags = {
            str(r["id"]): r
            for r in await conn.fetch(
                "SELECT pv.id, COALESCE(p.voucher_excluded, false) AS voucher_excluded, "
                "COALESCE(p.night_clearance, false) AS night_clearance "
                "FROM product_variant pv JOIN product p ON p.id = pv.product_id "
                "WHERE pv.id = ANY($1)",
                variant_ids,
            )
        }

    def _excluded(row: Any) -> bool:
        f = flags.get(str(row["variant_id"]))
        return bool(f and (f["voucher_excluded"] or f["night_clearance"]))

    eligible = sum(int(r["amount_cents"]) for r in lines if not _excluded(r))
    voucher_balance = await get_voucher_balance(conn, customer_id)
    composed = compose_discounts(eligible, voucher_balance, is_member=True, night_cents=0)
    discount = int(composed["total_cents"])
    cash_balance = await get_cash_voucher_balance(conn, customer_id)
    cash = min(int(cash_balance), max(0, subtotal - discount)) if cash_balance > 0 else 0
    return {
        "subtotal_cents": subtotal,
        "member_discount_cents": int(composed["member_cents"]),
        "voucher_cents": int(composed["voucher_cents"]),
        "cash_voucher_cents": cash,
        "discount_cents": discount + cash,
        "payable_cents": max(0, subtotal - discount - cash),
        "estimate": True,
    }


class ScanClaimRequest(BaseModel):
    barcode: str


@router.post("/scan")
async def claim_by_scan(
    request: Request,
    data: ScanClaimRequest,
    principal: dict = Depends(get_current_customer),
):
    """扫标签条码认领：解析 → 精确匹配一笔未认领记录 → 原子认领。"""
    from .scale_barcode import LabelBarcodeError, parse_label_barcode, resolve_label

    pool = _pool(request)
    customer_id = str(principal["customer_id"])
    try:
        parsed = parse_label_barcode(data.barcode)
    except LabelBarcodeError as exc:
        raise HTTPException(422, f"条码不合法: {exc}") from exc
    resolved = await resolve_label(pool, data.barcode)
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
    return {"line": _line_out(row), "parsed": parsed}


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
