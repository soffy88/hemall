"""app.scale_pending — 秤称重自动入账池 + 汇总收银。

托利多自助秤完成一笔称重打签后，秤端桥（bridge.py）把交易完成
事件转发到 POST /admin/scale/pending-lines：本模块按 HEMALL 系统
现价重算金额入账（秤上总价只作交叉核对，差 >2 分标记
price_match=false 供收银员复核），同一顾客称的几笔都进待结算池。

收银端 GET /admin/scale/pending-lines 取待结算列表，勾选同一顾客
的几笔后 POST /admin/scale/pending-lines/settle 一次汇总收银：
与 /admin/scale/settle 同一条柜台建单链（counter_ticket +
hardware_event + _create_counter_order + counter_settlement）；
支付方式与会员处理见 settle_pending_lines；批次在结算时按入库
先后自动匹配（先入先出）。

汇总结算同时支持称重品与按件品（2026-12-02 起）：按件行按数量
匹配批次、按数量扣库存，可与称重行在同一单汇总。

预包装保鲜袋费（2026-12-17 用户定）：预包装行金额含 0.10 元/包
袋费（amount_cents = 商品金额 + bag_fee_cents），标签/小票不单列、
不显示包装费字样，只是行金额加上。bag_fee_cents 单独记账是为了
隔离口径：98 折/会员日特价/购物券合资格池/园主返券基数都按
商品金额算，袋费不打折、不返券（见 _create_counter_order 与
app.v2_rewards.compute_order_rewards）。普通称重不加袋费；手动
标预包装补加、移回普通区扣回，bag_fee_cents 即幂等标记位，
重复标记/扫签勾中都不重复加。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from .deps import require_staff_role
from .product_photo import _actor, require_staff_or_merchant

logger = logging.getLogger("hemall.scale_pending")

router = APIRouter(prefix="/admin/scale", tags=["scale"])

_STAFF_ROLES = ("admin", "support", "staff")

PRICE_BASIS_GRAMS = 500  # 称重价以「元/斤」计，500 克为基准
PRICE_MATCH_TOLERANCE_CENTS = 2  # 秤按元/kg 计价的舍入差容忍
PREPACK_BAG_FEE_CENTS = 10  # 预包装每包保鲜袋费 0.10 元（并入行金额，不单列）

_DDL = """
CREATE TABLE IF NOT EXISTS scale_pending_line (
    id UUID PRIMARY KEY,
    transaction_id TEXT NOT NULL UNIQUE,
    plu TEXT NOT NULL DEFAULT '',
    sku_code TEXT NOT NULL,
    variant_id UUID NOT NULL,
    name TEXT NOT NULL,
    pricing_mode TEXT NOT NULL,
    weight_grams INTEGER,
    quantity INTEGER,
    unit_price_cents INTEGER NOT NULL,
    price_basis_grams INTEGER NOT NULL DEFAULT 500,
    amount_cents INTEGER NOT NULL,
    scale_total_cents INTEGER NOT NULL,
    price_match BOOLEAN NOT NULL DEFAULT TRUE,
    status TEXT NOT NULL DEFAULT 'pending',
    order_id UUID,
    ticket_id UUID,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_scale_pending_status_created
    ON scale_pending_line (status, created_at);
ALTER TABLE scale_pending_line
    ADD COLUMN IF NOT EXISTS is_prepackaged BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE scale_pending_line
    ADD COLUMN IF NOT EXISTS bag_fee_cents INTEGER NOT NULL DEFAULT 0;
-- 袋费上线前已在池里的预包装待售包：补加袋费使「预包装行金额含
-- 0.10」口径统一。bag_fee_cents=0 守卫保证只补一次（幂等）；
-- 已结算/作废行不动，历史账不回溯。
UPDATE scale_pending_line
    SET amount_cents = amount_cents + 10, bag_fee_cents = 10
    WHERE is_prepackaged AND bag_fee_cents = 0 AND status = 'pending';
-- 订单行同步记袋费，供返券基数剔除（app.v2_rewards）。
ALTER TABLE IF EXISTS order_line_item
    ADD COLUMN IF NOT EXISTS bag_fee_cents INTEGER NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS scale_prepack_mode (
    id INTEGER PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO scale_prepack_mode (id, enabled) VALUES (1, FALSE)
    ON CONFLICT (id) DO NOTHING;
"""


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        from .db_recovery import kick_pool_recovery

        kick_pool_recovery(request.app)
        raise HTTPException(503, "database not ready")
    return pool


# ──────────────────────────────────────────────────────────────────────────────
# 纯函数（计价）
# ──────────────────────────────────────────────────────────────────────────────


def compute_amount_cents(
    pricing_mode: str,
    unit_price_cents: int,
    *,
    weight_grams: int | None = None,
    quantity: int | None = None,
) -> int:
    """按系统现价重算一笔称重/计件的应收金额（分）。

    称重：单价为「分/斤（500 克）」，(克数×单价+250)//500，
    与标签条码重算（app.scale_barcode.recompute_total_cents）同口径。
    计件：数量×单价。
    """
    if pricing_mode == "weight":
        if not weight_grams or int(weight_grams) <= 0:
            raise ValueError("weight line requires weight_grams > 0")
        return (
            int(weight_grams) * int(unit_price_cents) + PRICE_BASIS_GRAMS // 2
        ) // PRICE_BASIS_GRAMS
    if not quantity or int(quantity) <= 0:
        raise ValueError("piece line requires quantity > 0")
    return int(quantity) * int(unit_price_cents)


def price_matches(scale_total_cents: int, computed_cents: int) -> bool:
    return abs(int(scale_total_cents) - int(computed_cents)) <= PRICE_MATCH_TOLERANCE_CENTS


# ──────────────────────────────────────────────────────────────────────────────
# 入账池核心
# ──────────────────────────────────────────────────────────────────────────────


async def ensure_table(conn: Any) -> None:
    await conn.execute(_DDL)


def _row_out(row: Any) -> dict:
    out = dict(row)
    for key in ("id", "variant_id", "order_id", "ticket_id", "claimed_by"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    for key in ("created_at", "settled_at", "claimed_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    return out


async def ingest_pending_line(pool: Any, data: dict, actor: str) -> dict:
    """一笔秤交易入账。按 transaction_id 幂等：重复转发返回既有行。"""
    async with pool.acquire() as conn:
        await ensure_table(conn)
        variant = await conn.fetchrow(
            """
            SELECT v.id AS variant_id, v.sku_code, v.pricing_mode,
                   v.unit_price_cents, p.title AS name
            FROM product_variant v
            JOIN product p ON p.id = v.product_id AND p.deleted_at IS NULL
            WHERE v.sku_code = $1 AND v.deleted_at IS NULL
            """,
            data["sku_code"],
        )
        if variant is None:
            raise HTTPException(404, f"sku not found: {data['sku_code']}")
        unit_price = variant["unit_price_cents"]
        if not unit_price or int(unit_price) <= 0:
            raise HTTPException(422, f"variant has no price: {data['sku_code']}")
        try:
            goods_amount = compute_amount_cents(
                variant["pricing_mode"],
                int(unit_price),
                weight_grams=data.get("weight_grams"),
                quantity=data.get("quantity"),
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # 预包装模式开着时，秤上新称重行自动标记为预包装待售，
        # 进待结算池单独分区、默认不勾，防误结进下一位顾客账里。
        # data 显式带 is_prepackaged 时以显式值为准（扫签补建行等）。
        if "is_prepackaged" in data and data["is_prepackaged"] is not None:
            is_prepackaged = bool(data["is_prepackaged"])
        elif variant["pricing_mode"] == "weight":
            is_prepackaged = bool(
                await conn.fetchval(
                    "SELECT enabled FROM scale_prepack_mode WHERE id = 1"
                )
            )
        else:
            is_prepackaged = False
        # 预包装行金额含 0.10 元保鲜袋费；秤面总价/标签总价不含袋费，
        # price_match 仍只对商品金额核对，避免每包都误报价格不符。
        bag_fee = PREPACK_BAG_FEE_CENTS if is_prepackaged else 0
        amount = goods_amount + bag_fee
        line_id = uuid.uuid4()
        row = await conn.fetchrow(
            """
            INSERT INTO scale_pending_line
            (id, transaction_id, plu, sku_code, variant_id, name,
             pricing_mode, weight_grams, quantity, unit_price_cents,
             price_basis_grams, amount_cents, scale_total_cents,
             price_match, created_by, is_prepackaged, bag_fee_cents)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                    $13, $14, $15, $16, $17)
            ON CONFLICT (transaction_id) DO NOTHING
            RETURNING *
            """,
            line_id,
            data["transaction_id"],
            data.get("plu") or "",
            variant["sku_code"],
            variant["variant_id"],
            variant["name"],
            variant["pricing_mode"],
            data.get("weight_grams"),
            data.get("quantity"),
            int(unit_price),
            PRICE_BASIS_GRAMS,
            amount,
            int(data["scale_total_cents"]),
            price_matches(int(data["scale_total_cents"]), goods_amount),
            actor,
            is_prepackaged,
            bag_fee,
        )
        if row is None:
            row = await conn.fetchrow(
                "SELECT * FROM scale_pending_line WHERE transaction_id = $1",
                data["transaction_id"],
            )
            out = _row_out(row)
            out["duplicate"] = True
            return out
        out = _row_out(row)
        out["duplicate"] = False
        return out


async def ingest_scan_line(
    pool: Any, barcode: str, transaction_id: str, actor: str
) -> dict:
    """秤旁扫码器（桥 evdev 直读）扫一笔包装品入账：按条码查商品，
    按件数量 1 入待结算池。称重品拒绝扫码入账（必须过秤打签）。
    幂等与计价复用 ingest_pending_line（扫码无秤端总价，系统价即总价）。
    """
    from .scale_claims import ensure_claims_schema

    code = (barcode or "").strip()
    if not code:
        raise HTTPException(422, "barcode required")
    if not (transaction_id or "").strip():
        raise HTTPException(422, "transaction_id required")
    # 称重标签店内码（18 位、2 开头）：柜台扫预包装标签时自动勾中
    # 池里对应那一行，不新建行；池里没有对应行（已作废/未入池）则
    # 按标签重量补建一行普通待结算行，照常结算。
    from .scale_barcode import LabelBarcodeError, parse_label_barcode

    try:
        label = parse_label_barcode(code)
    except LabelBarcodeError:
        label = None
    if label is not None:
        return await _scan_label_line(pool, code, label, transaction_id, actor)
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await ensure_claims_schema(conn)
        variant = await conn.fetchrow(
            """
            SELECT pv.sku_code, pv.pricing_mode, pv.unit_price_cents
            FROM product_variant pv
            JOIN product p ON p.id = pv.product_id
            WHERE pv.barcode = $1 AND pv.deleted_at IS NULL
              AND pv.status = 'active'
              AND p.deleted_at IS NULL AND p.status = 'published'
            """,
            code,
        )
    if variant is None:
        raise HTTPException(404, f"barcode not registered: {code}")
    if variant["pricing_mode"] == "weight":
        raise HTTPException(422, "称重商品请过秤打签，不能扫码入账")
    price = variant["unit_price_cents"]
    if not price or int(price) <= 0:
        raise HTTPException(422, f"variant has no price: {variant['sku_code']}")
    out = await ingest_pending_line(
        pool,
        {
            "transaction_id": transaction_id,
            "sku_code": variant["sku_code"],
            "plu": "",
            "scale_total_cents": int(price),
            "quantity": 1,
        },
        actor,
    )
    out["barcode"] = code
    return out


async def _scan_label_line(pool: Any, code: str, label: dict, transaction_id: str, actor: str) -> dict:
    """扫称重标签码：匹配池中待结算行（同 SKU+同重量+金额容差内，
    预包装行优先、最老优先）并返回 matched 标记供前端自动勾中；
    无匹配行则按标签补建普通行。"""
    from .scale_barcode import ensure_scale_label_map_schema

    async with pool.acquire() as conn:
        await ensure_table(conn)
        await ensure_scale_label_map_schema(pool)
        sku = await conn.fetchval(
            "SELECT sku_code FROM scale_label_item_map WHERE item_code = $1",
            label["item_code"],
        )
        if not sku:
            raise HTTPException(404, f"标签商品号未登记: {label['item_code']}")
        row = await conn.fetchrow(
            """
            SELECT * FROM scale_pending_line
            WHERE status = 'pending' AND sku_code = $1
              AND pricing_mode = 'weight' AND weight_grams = $2
              AND abs((amount_cents - bag_fee_cents) - $3) <= $4
            ORDER BY is_prepackaged DESC, created_at ASC
            LIMIT 1
            """,
            sku,
            label["weight_g"],
            label["total_cents"],
            PRICE_MATCH_TOLERANCE_CENTS,
        )
    if row is not None:
        out = _row_out(row)
        out["duplicate"] = True
        out["barcode"] = code
        out["scan_action"] = "matched"
        return out
    out = await ingest_pending_line(
        pool,
        {
            "transaction_id": transaction_id,
            "sku_code": sku,
            "plu": "",
            "scale_total_cents": label["total_cents"],
            "weight_grams": label["weight_g"],
            "is_prepackaged": False,
        },
        actor,
    )
    out["barcode"] = code
    out["scan_action"] = "created"
    return out


async def set_line_prepackaged(pool: Any, line_id: str, is_prepackaged: bool) -> dict:
    """手动标预包装补加 0.10 元袋费、移回普通区扣回。

    bag_fee_cents 是幂等标记位：已含袋费的行重复标预包装不再加，
    已扣回的行重复移回不再扣；单条 UPDATE 内完成，金额与标记
    原子一致。
    """
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "UPDATE scale_pending_line SET is_prepackaged = $2, "
            "amount_cents = amount_cents + CASE WHEN $2 "
            "THEN ($3 - bag_fee_cents) ELSE -bag_fee_cents END, "
            "bag_fee_cents = CASE WHEN $2 THEN $3 ELSE 0 END "
            "WHERE id = $1 AND status = 'pending' RETURNING *",
            uuid.UUID(line_id),
            bool(is_prepackaged),
            PREPACK_BAG_FEE_CENTS,
        )
        if row is None:
            raise HTTPException(409, "line not found or not pending")
        return _row_out(row)


async def get_prepack_mode(pool: Any) -> dict:
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "SELECT enabled, updated_by, updated_at FROM scale_prepack_mode WHERE id = 1"
        )
    return {
        "enabled": bool(row["enabled"]) if row else False,
        "updated_by": row["updated_by"] if row else "",
        "updated_at": row["updated_at"].isoformat() if row and row["updated_at"] else None,
    }


async def set_prepack_mode(pool: Any, enabled: bool, actor: str) -> dict:
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            "UPDATE scale_prepack_mode SET enabled = $1, updated_by = $2, "
            "updated_at = now() WHERE id = 1",
            bool(enabled),
            actor,
        )
    return await get_prepack_mode(pool)


async def list_pending_lines(pool: Any, status: str, limit: int) -> list[dict]:
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            "SELECT * FROM scale_pending_line WHERE status = $1 ORDER BY created_at ASC LIMIT $2",
            status,
            limit,
        )
    return [_row_out(r) for r in rows]


async def void_pending_line(pool: Any, line_id: str) -> dict:
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "UPDATE scale_pending_line SET status = 'void' "
            "WHERE id = $1 AND status = 'pending' RETURNING *",
            uuid.UUID(line_id),
        )
        if row is None:
            raise HTTPException(409, "line not found or not pending")
        return _row_out(row)


async def settle_pending_lines(
    pool: Any,
    line_ids: list[str],
    cash_received_cents: int,
    customer_id: str | None,
    actor: str,
    payment_method: str = "cash",
    customer_phone: str | None = None,
) -> dict:
    """把选中的待结算行一次汇总收银，复用柜台建单链。

    支付方式：cash 现金；wechat/alipay 记账式扫码（收银员在商户端确认
    到账后结算）。customer_phone 可按手机号挂会员，会员价/券由柜台建单
    链处理，应付额以订单为准，现金充足性在建单后按应付校验（失败回滚）。
    """
    from asyncpg import UniqueViolationError

    from .counter_closeout import compute_change_cents
    from .counter_settlement_order import weigh_stock_units
    from .storefront import _create_counter_order

    if not line_ids:
        raise HTTPException(400, "no lines selected")
    wanted = [uuid.UUID(x) for x in line_ids]
    async with pool.acquire() as conn:
        await ensure_table(conn)
        try:
            async with conn.transaction():
                rows = await conn.fetch(
                    "SELECT * FROM scale_pending_line WHERE id = ANY($1::uuid[]) FOR UPDATE",
                    wanted,
                )
                if len(rows) != len(set(wanted)):
                    raise HTTPException(409, "some lines not found")
                for r in rows:
                    if r["status"] != "pending":
                        raise HTTPException(409, f"line already {r['status']}: {r['name']}")
                total_cents = sum(int(r["amount_cents"]) for r in rows)
                if payment_method not in ("cash", "wechat", "alipay"):
                    raise HTTPException(422, f"unsupported payment_method={payment_method}")
                # 会员识别（2026-12-02）：手机号解析优先，冲突 422。
                if customer_phone:
                    from .counter_member import resolve_customer_by_phone

                    member_row = await resolve_customer_by_phone(conn, customer_phone)
                    if member_row is None:
                        raise HTTPException(422, f"member not found for phone {customer_phone}")
                    if customer_id and str(customer_id) != str(member_row["id"]):
                        raise HTTPException(422, "customer_id conflicts with phone member")
                    customer_id = str(member_row["id"])

                # 结算时按入库先后自动匹配批次（先入先出）
                batch_by_line: dict[str, Any] = {}
                for r in rows:
                    if r["pricing_mode"] == "weight":
                        units = weigh_stock_units(
                            int(r["weight_grams"]), int(r["price_basis_grams"])
                        )
                    else:
                        if not r["quantity"] or int(r["quantity"]) <= 0:
                            raise HTTPException(422, f"按件商品数量缺失: {r['name']}")
                        units = int(r["quantity"])
                    batch_id = await conn.fetchval(
                        """
                        SELECT id FROM inventory_batch
                        WHERE variant_id = $1 AND status = 'active'
                          AND inspection_status = 'passed'
                          AND deleted_at IS NULL
                          AND (stock_qty - reserved_qty) >= $2
                        ORDER BY created_at ASC
                        FOR UPDATE
                        LIMIT 1
                        """,
                        r["variant_id"],
                        units,
                    )
                    if batch_id is None:
                        raise HTTPException(409, f"{r['name']} 尚未入库或库存不足，无法结算")
                    batch_by_line[str(r["id"])] = batch_id

                ticket_id = await conn.fetchval(
                    """
                    INSERT INTO counter_ticket (status, tote_id, customer_id, created_by, note)
                    VALUES ('pending_settlement', $1, $2, $3, $4)
                    RETURNING id
                    """,
                    None,
                    uuid.UUID(customer_id) if customer_id else None,
                    actor,
                    f"秤入账汇总结算: {len(rows)} 项",
                )
                ticket = await conn.fetchrow(
                    'SELECT * FROM "counter_ticket" WHERE id = $1', ticket_id
                )
                for r in rows:
                    payload = {
                        "variant_id": str(r["variant_id"]),
                        "sku_code": r["sku_code"],
                        "name": r["name"],
                        "pricing_mode": r["pricing_mode"],
                        "quantity": r["quantity"],
                        "weight_grams": r["weight_grams"],
                        "unit_price_cents": r["unit_price_cents"],
                        "price_basis_grams": r["price_basis_grams"],
                        "amount_cents": r["amount_cents"],
                        "bag_fee_cents": int(r["bag_fee_cents"] or 0),
                        "is_prepackaged": bool(r["is_prepackaged"]),
                        "batch_id": str(batch_by_line[str(r["id"])]),
                        "source": "scale_pending",
                        "pending_line_id": str(r["id"]),
                        "transaction_id": r["transaction_id"],
                    }
                    await conn.execute(
                        """
                        INSERT INTO hardware_event
                        (message_id, event_type, payload, session_id,
                         settlement_status, weight_grams, unit_price_cents,
                         price_basis_grams, amount_cents, source, ticket_id, batch_id, status)
                        VALUES ($1, 'weigh', $2, $3, 'unsettled', $4, $5, $6, $7,
                            'scale', $8, $9, 'processed')
                        """,
                        f"pending-{uuid.uuid4().hex}",
                        json.dumps(payload),
                        f"pending_{uuid.uuid4().hex[:8]}",
                        r["weight_grams"],
                        r["unit_price_cents"],
                        r["price_basis_grams"],
                        r["amount_cents"],
                        ticket_id,
                        batch_by_line[str(r["id"])],
                    )
                try:
                    order = await _create_counter_order(conn, ticket=ticket, due_cents=total_cents)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                if order is None:
                    raise HTTPException(409, "ticket has no priced lines")
                payable = int(order["grand_total_cents"])
                if payment_method == "cash":
                    if int(cash_received_cents) < payable:
                        raise HTTPException(400, "cash received less than total")
                    received = int(cash_received_cents)
                    change = compute_change_cents(payable, received)
                else:
                    # 扫码记账：收银员在商户端确认到账后结算，实收即应付。
                    received = payable
                    change = 0
                await conn.execute(
                    'INSERT INTO "counter_settlement" '
                    "(ticket_id, cashier_id, method, amount_due_cents, "
                    "amount_received_cents, change_cents) VALUES ($1, $2, $3, $4, $5, $6)",
                    ticket_id,
                    actor,
                    payment_method,
                    payable,
                    received,
                    change,
                )
                await conn.execute(
                    "UPDATE \"hardware_event\" SET settlement_status = 'settled' "
                    "WHERE ticket_id = $1 AND event_type = 'weigh' AND status = 'processed'",
                    ticket_id,
                )
                await conn.execute(
                    "UPDATE counter_ticket SET status = 'settled', updated_at = NOW() "
                    "WHERE id = $1",
                    ticket_id,
                )
                await conn.execute(
                    "UPDATE scale_pending_line SET status = 'settled', "
                    "order_id = $2, ticket_id = $3, settled_at = now() "
                    "WHERE id = ANY($1::uuid[])",
                    wanted,
                    order["order_id"],
                    ticket_id,
                )
        except UniqueViolationError:
            raise HTTPException(
                409, "ticket already settled: duplicate settlement or order"
            ) from None
    return {
        "order_id": str(order["order_id"]),
        "order_no": order.get("order_no"),
        "ticket_id": str(ticket_id),
        "total_cents": total_cents,
        "payable_cents": int(order["grand_total_cents"]),
        "discount_cents": int(order["discount_cents"]),
        "payment_method": payment_method,
        "customer_id": order.get("customer_id"),
        "lines": [str(item["line_id"]) for item in order["lines"]],
    }


# ──────────────────────────────────────────────────────────────────────────────
# 端点
# ──────────────────────────────────────────────────────────────────────────────


class PendingLineIngest(BaseModel):
    transaction_id: str
    sku_code: str
    scale_total_cents: int
    plu: str | None = None
    weight_grams: int | None = None
    quantity: int | None = None


class PendingScanIngest(BaseModel):
    barcode: str
    transaction_id: str


class PendingSettleRequest(BaseModel):
    line_ids: list[str]
    cash_received_cents: int
    customer_id: str | None = None
    customer_phone: str | None = None
    payment_method: str = "cash"


@router.post("/pending-lines")
async def create_pending_line(
    request: Request,
    data: PendingLineIngest,
    principal: dict = Depends(require_staff_role(*_STAFF_ROLES)),
):
    """秤端桥转发一笔已完成的称重交易，自动入账到待结算池。"""
    return await ingest_pending_line(_pool(request), data.model_dump(), _actor(principal))


@router.post("/pending-lines/by-barcode")
async def create_pending_line_by_barcode(
    request: Request,
    data: PendingScanIngest,
    principal: dict = Depends(require_staff_or_merchant),
):
    """扫包装品条码入账待结算池（按件×1）：秤旁固定扫码器（桥直读
    转发）与柜台待结算池页「扫码添加商品」框共用此端点。

    鉴权双通道（员工令牌或商家/员工顾客令牌），与同文件 GET 列表 /
    settle / void 三个兄弟路由同口径（PR #68）；桥走员工通道不受影响。
    """
    return await ingest_scan_line(
        _pool(request), data.barcode, data.transaction_id, _actor(principal)
    )


@router.get("/pending-lines")
async def get_pending_lines(
    request: Request,
    status: str = Query("pending"),
    limit: int = Query(200, ge=1, le=500),
    _=Depends(require_staff_or_merchant),
):
    lines = await list_pending_lines(_pool(request), status, limit)
    return {
        "lines": lines,
        "total_cents": sum(int(x["amount_cents"]) for x in lines) if status == "pending" else None,
    }



class PrepackagedMarkRequest(BaseModel):
    is_prepackaged: bool


class PrepackModeRequest(BaseModel):
    enabled: bool


@router.post("/pending-lines/{line_id}/prepackaged")
async def mark_pending_line_prepackaged(
    request: Request,
    line_id: str,
    data: PrepackagedMarkRequest,
    _=Depends(require_staff_or_merchant),
):
    """把一行标为预包装待售（或取消标记回到普通区）。"""
    return await set_line_prepackaged(_pool(request), line_id, data.is_prepackaged)


@router.get("/prepack-mode")
async def read_prepack_mode(request: Request, _=Depends(require_staff_or_merchant)):
    return await get_prepack_mode(_pool(request))


@router.post("/prepack-mode")
async def write_prepack_mode(
    request: Request,
    data: PrepackModeRequest,
    principal: dict = Depends(require_staff_or_merchant),
):
    """预包装模式开关：开着时秤上新称重行自动进预包装区。"""
    return await set_prepack_mode(_pool(request), data.enabled, _actor(principal))


@router.post("/pending-lines/settle")
async def settle_pending(
    request: Request,
    data: PendingSettleRequest,
    principal: dict = Depends(require_staff_or_merchant),
):
    """勾选同一顾客的几笔待结算行，一次汇总收银。

    鉴权双通道（员工令牌或商家/员工顾客令牌），与工作台页面会话一致；
    操作员标识 _actor(principal) 两通道同为邮箱字符串，落
    counter_ticket.created_by / counter_settlement.cashier_id。
    """
    result = await settle_pending_lines(
        _pool(request),
        data.line_ids,
        data.cash_received_cents,
        data.customer_id,
        _actor(principal),
        payment_method=data.payment_method,
        customer_phone=data.customer_phone,
    )
    if result.get("customer_id"):
        from .counter_member import settle_counter_rewards

        result["rewards"] = await settle_counter_rewards(_pool(request), str(result["order_id"]))
    return result



# ──────────────────────────────────────────────────────────────────────────────
# 线上单柜台确认收款：顾客在商城/小程序下单（人工确认收款）后订单停在
# draft，库存已预留。以前柜台待结算池看不到这些单，只能去后台草稿订单
# 页标记已付，柜台收了钱账上却还挂着。本段把它们带到柜台：
# GET 列表 + POST 确认收款，鉴权与待结算池同口径（双通道）。
# ──────────────────────────────────────────────────────────────────────────────

#: 称重金额尚未定版的状态：这类单不能在柜台直接确认收款，
#: 须先走称重结算定版（app.weigh_settle），否则会按预估价落账。
_WEIGH_UNSETTLED = ("pending_customer", "disputed", "rejected_estimate")


def _online_order_out(row: Any) -> dict:
    out = dict(row)
    out["id"] = str(out["id"])
    if out.get("customer_id") is not None:
        out["customer_id"] = str(out["customer_id"])
    if out.get("created_at") is not None:
        out["created_at"] = out["created_at"].isoformat()
    items = out.get("line_items") or []
    if isinstance(items, str):
        items = json.loads(items)
    out["line_items"] = items
    out["confirmable"] = out.get("weigh_status") not in _WEIGH_UNSETTLED
    return out


async def list_online_draft_orders(pool: Any, limit: int = 100) -> list[dict]:
    """线上待确认收款订单（status='draft'，库存已预留），新单在前。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT o.id, o.customer_id, o.status, o.grand_total_cents,
                   o.weigh_status, o.shipping_method_code, o.created_at,
                   c.name AS customer_name, c.phone AS customer_phone,
                   COALESCE(items.line_items, '[]'::jsonb) AS line_items
            FROM customer_order o
            LEFT JOIN customer c ON c.id = o.customer_id
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'product_title', prod.title,
                    'quantity', oli.quantity,
                    'line_total_cents', oli.line_total_cents
                ) ORDER BY oli.id) AS line_items
                FROM order_line_item oli
                LEFT JOIN inventory_batch ib ON oli.batch_id = ib.id
                LEFT JOIN product_variant pv ON ib.variant_id = pv.id
                LEFT JOIN product prod ON pv.product_id = prod.id
                WHERE oli.order_id = o.id
            ) items ON true
            WHERE o.status = 'draft'
            ORDER BY o.created_at DESC
            LIMIT $1
            """,
            limit,
        )
        return [_online_order_out(r) for r in rows]


#: 线上单柜台确认允许的收款方式（与 counter_settlement.method 的
#: CHECK 集合对齐；储值不走线上单确认，柜台页只给这三项）。
_ONLINE_PAYMENT_METHODS = ("cash", "wechat", "alipay")


async def confirm_online_order_paid(
    pool: Any, order_id: str, payment_method: str, actor: str
) -> dict:
    """柜台确认线上单已收款：draft → confirmed，写结算单据与状态历史。

    幂等：已 confirmed 的单重复确认直接返回现状（柜台连点/重试安全）；
    其它状态（已取消等）409。称重金额未定版的单 409，先走称重结算。
    不伪造 payment_intent：payment_provider_name 记柜台收款方式，
    与人工确认收款口径一致。

    2026-12-14 P1 补全：确认动作与柜台结算同构落账——同一事务内建
    counter_ticket（settled）+ counter_settlement（应收=实收=订单总额、
    找零 0）并把 customer_order.counter_ticket_id 链上。否则小票接口
    （app.receipt 经 counter_ticket_id 取支付信息）打不出支付方式/实收，
    日结报表与交班现金（只算 counter_settlement）也漏掉这笔钱。
    事务提交后补跑状态机确认钩子同款的持有券核销（finalize_*，只动
    held 行、幂等；失败只记日志不回滚已确认收款，与
    app.orders.service._run_voucher_hook 口径一致）。园主返券/裂变仍在
    订单 completed 时由 settle_v2_rewards 结算，本函数不提前触发。
    """
    method = (payment_method or "cash").strip().lower() or "cash"
    if method not in _ONLINE_PAYMENT_METHODS:
        raise HTTPException(422, f"unsupported payment_method: {method}")
    result: dict
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT id, status, weigh_status, grand_total_cents, "
                "customer_id, counter_ticket_id "
                "FROM customer_order WHERE id = $1 FOR UPDATE",
                order_id,
            )
            if row is None:
                raise HTTPException(404, "order not found")
            if row["status"] == "confirmed":
                return {
                    "order_id": str(row["id"]),
                    "status": "confirmed",
                    "grand_total_cents": int(row["grand_total_cents"]),
                    "already_confirmed": True,
                    "counter_ticket_id": (
                        str(row["counter_ticket_id"])
                        if row.get("counter_ticket_id") is not None
                        else None
                    ),
                }
            if row["status"] != "draft":
                raise HTTPException(409, f"order status {row['status']} cannot confirm payment")
            if row["weigh_status"] in _WEIGH_UNSETTLED:
                raise HTTPException(409, "称重金额尚未定版，请先完成称重结算再确认收款")
            if row.get("counter_ticket_id") is not None:
                raise HTTPException(409, "order already linked to a counter ticket")
            total_cents = int(row["grand_total_cents"])
            ticket = await conn.fetchrow(
                "INSERT INTO counter_ticket (status, customer_id, created_by, note) "
                "VALUES ('settled', $1, $2, $3) RETURNING id",
                row.get("customer_id"),
                actor,
                f"online order {order_id} counter confirm",
            )
            ticket_id = ticket["id"]
            settlement = await conn.fetchrow(
                'INSERT INTO "counter_settlement" '
                "(ticket_id, cashier_id, method, amount_due_cents, "
                "amount_received_cents, change_cents) "
                "VALUES ($1, $2, $3, $4, $5, 0) RETURNING id",
                ticket_id,
                actor,
                method,
                total_cents,
                total_cents,
            )
            await conn.execute(
                """
                UPDATE customer_order
                SET status = 'confirmed', payment_provider_name = $1,
                    payment_verified_at = NOW(), counter_ticket_id = $3,
                    version = version + 1, updated_at = NOW()
                WHERE id = $2 AND status = 'draft'
                """,
                f"counter:{method}",
                order_id,
                ticket_id,
            )
            await conn.execute(
                """
                INSERT INTO order_status_history
                    (order_id, from_status, to_status, reason, metadata)
                VALUES ($1, 'draft', 'confirmed', 'counter confirm payment', $2::jsonb)
                """,
                order_id,
                json.dumps(
                    {
                        "payment_method": method,
                        "actor": actor,
                        "counter_ticket_id": str(ticket_id),
                        "counter_settlement_id": str(settlement["id"]),
                    },
                    ensure_ascii=False,
                ),
            )
            result = {
                "order_id": str(row["id"]),
                "status": "confirmed",
                "grand_total_cents": total_cents,
                "already_confirmed": False,
                "counter_ticket_id": str(ticket_id),
                "counter_settlement_id": str(settlement["id"]),
                "payment_method": method,
            }
    # 持有券核销（购物券+代金券 held → posted）：本函数绕过了订单状态机
    # 的确认钩子，须在此补跑；幂等，失败只记日志（钱已确认落账，
    # 不能因券账本抖动把确认打回）。
    try:
        from app.cangzhu import finalize_redemption
        from app.v2_rewards import finalize_cash_redemption

        await finalize_redemption(pool, order_id)
        await finalize_cash_redemption(pool, order_id)
        result["voucher_finalized"] = True
    except Exception:
        logger.exception("voucher finalize failed for online order %s", order_id)
        result["voucher_finalized"] = False
    return result

class OnlineConfirmRequest(BaseModel):
    payment_method: str = "cash"


@router.get("/online-orders")
async def get_online_orders(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    _=Depends(require_staff_or_merchant),
):
    """线上待确认收款订单列表（柜台待结算池页同屏展示）。"""
    orders = await list_online_draft_orders(_pool(request), limit)
    return {
        "orders": orders,
        "total_cents": sum(int(o["grand_total_cents"]) for o in orders),
    }


@router.post("/online-orders/{order_id}/confirm-paid")
async def confirm_online_paid(
    request: Request,
    order_id: str,
    data: OnlineConfirmRequest,
    principal: dict = Depends(require_staff_or_merchant),
):
    """柜台收到钱后确认线上单：draft → confirmed（幂等）。"""
    return await confirm_online_order_paid(
        _pool(request), order_id, data.payment_method, _actor(principal)
    )


@router.post("/pending-lines/{line_id}/void")
async def void_pending(
    request: Request,
    line_id: str,
    _=Depends(require_staff_or_merchant),
):
    """作废一笔待结算行（顾客放弃购买/选错商品）。"""
    return await void_pending_line(_pool(request), line_id)


# ──────────────────────────────────────────────────────────────────────────────
# 预包装工作台（借鉴富掌柜「预包装」）：今日打签待售总览
#
# 秤上打签的每一包（预包装上架的、顾客自助称重的）都进待结算池；
# 工作台按日汇总：每个商品打了多少包、售出多少、还剩多少待售、
# 作废多少，售出率供次日定打包量参考。待售明细可直接作废
# （卖不掉/打错签），作废走既有 void 端点。
# ──────────────────────────────────────────────────────────────────────────────


_PREPACK_TZ = ZoneInfo("Asia/Shanghai")


def prepack_day_bounds(day: date) -> tuple[datetime, datetime]:
    """上海日历日的 [起, 止) 时间界。"""
    start = datetime.combine(day, time.min, tzinfo=_PREPACK_TZ)
    return start, start + timedelta(days=1)


def summarize_prepack(lines: list[dict]) -> dict:
    """把一天的待结算行汇总成预包装看板：按商品分组 + 全局合计。"""
    groups: dict[str, dict] = {}
    totals = {
        "packs": 0,
        "pending": 0,
        "settled": 0,
        "void": 0,
        "pending_amount_cents": 0,
        "settled_amount_cents": 0,
    }
    for line in lines:
        status = str(line.get("status") or "pending")
        key = f"{line.get('sku_code')}|{line.get('pricing_mode')}"
        g = groups.setdefault(
            key,
            {
                "sku_code": line.get("sku_code"),
                "name": line.get("name"),
                "pricing_mode": line.get("pricing_mode"),
                "packs": 0,
                "pending": 0,
                "settled": 0,
                "void": 0,
                "weight_grams": 0,
                "quantity": 0,
                "pending_amount_cents": 0,
                "settled_amount_cents": 0,
            },
        )
        g["packs"] += 1
        if line.get("weight_grams"):
            g["weight_grams"] += int(line["weight_grams"])
        if line.get("quantity"):
            g["quantity"] += int(line["quantity"])
        amount = int(line.get("amount_cents") or 0)
        totals["packs"] += 1
        if status == "pending":
            g["pending"] += 1
            g["pending_amount_cents"] += amount
            totals["pending"] += 1
            totals["pending_amount_cents"] += amount
        elif status == "settled":
            g["settled"] += 1
            g["settled_amount_cents"] += amount
            totals["settled"] += 1
            totals["settled_amount_cents"] += amount
        elif status == "void":
            g["void"] += 1
            totals["void"] += 1
    for g in groups.values():
        denom = g["settled"] + g["pending"]
        g["sell_through"] = round(g["settled"] / denom, 4) if denom else None
    return {
        "totals": totals,
        "groups": sorted(
            groups.values(), key=lambda x: (-x["pending"], x["name"] or "")
        ),
    }


@router.get("/prepack-board")
async def prepack_board(
    request: Request,
    day: str | None = Query(None, description="日期 YYYY-MM-DD（上海），默认今天"),
    _=Depends(require_staff_role(*_STAFF_ROLES)),
):
    """预包装工作台：某日秤上打签的待售/售出/作废总览。"""
    if day:
        try:
            target = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "day must be YYYY-MM-DD") from None
    else:
        target = datetime.now(_PREPACK_TZ).date()
    start, end = prepack_day_bounds(target)
    pool = _pool(request)
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            "SELECT * FROM scale_pending_line "
            "WHERE created_at >= $1 AND created_at < $2 "
            "ORDER BY created_at ASC",
            start,
            end,
        )
    lines = [_row_out(r) for r in rows]
    board = summarize_prepack(lines)
    return {
        "date": target.isoformat(),
        **board,
        "pending_lines": [x for x in lines if x["status"] == "pending"],
    }


# ──────────────────────────────────────────────────────────────────────────────
# 秤与外设状态页（借鉴富掌柜「设备状态」）：待结算池现状 + 桥活性推断
#
# 桥（秤端 bridge.py）没有心跳机制，API 侧无从直接知道桥进程死活；
# 本页只报 API 真能知道的：待结算池现状（桥转发入账的落点）、设备
# 配置清单（scale_device 表）、识别器在本进程内的加载状态。宿主机
# 层面的 socat/Tailscale/秤本机进程从 api 容器看不见，一律不报。
# ──────────────────────────────────────────────────────────────────────────────

_BRIDGE_HINT_NOTE = (
    "桥无心跳机制，本页以待结算池最后一笔入账时间推断桥活性；"
    "长时间无入账也可能只是没有顾客称重，不能断定桥已离线。"
)


def summarize_scale_status(
    pending_counts: dict,
    last_activity_at: datetime | str | None,
    devices: list[dict],
    recognition: dict | None = None,
    *,
    now: datetime | None = None,
) -> dict:
    """组装设备状态页响应（纯函数）。

    pending_counts 取 {"pending_total", "today_pending", "today_settled",
    "today_void"}；last_activity_at 为待结算池任意状态的最新 created_at。
    """
    if isinstance(last_activity_at, str):
        last_activity_at = datetime.fromisoformat(last_activity_at)
    minutes_ago: int | None = None
    if last_activity_at is not None:
        current = now or datetime.now(_PREPACK_TZ)
        if last_activity_at.tzinfo is None:
            last_activity_at = last_activity_at.replace(tzinfo=_PREPACK_TZ)
        delta_seconds = (current - last_activity_at).total_seconds()
        minutes_ago = max(0, int(delta_seconds // 60))
    out: dict[str, Any] = {
        "pending": {
            "pending_total": int(pending_counts.get("pending_total") or 0),
            "today": {
                "pending": int(pending_counts.get("today_pending") or 0),
                "settled": int(pending_counts.get("today_settled") or 0),
                "void": int(pending_counts.get("today_void") or 0),
            },
            "last_pending_at": (
                last_activity_at.isoformat() if last_activity_at else None
            ),
        },
        "bridge_hint": {"note": _BRIDGE_HINT_NOTE, "minutes_ago": minutes_ago},
        "devices": devices,
    }
    if recognition is not None:
        out["recognition"] = recognition
    return out


def _recognition_status() -> dict | None:
    """读识别器在本进程内的加载状态（只读单例，不触发初始化）。

    识别器是懒加载的进程内单例（get_scale_recognizer 首次调用才建）；
    状态页只看现状：单例不存在即尚未加载，绝不为看状态而加载模型。
    模块不可用时返回 None，响应整段省略识别状态。
    """
    try:
        from . import scale_vision
    except Exception:
        return None
    inst = getattr(scale_vision, "_recognizer_instance", None)
    if inst is None:
        return {"loaded": False, "index_size": None}
    index_size: int | None = None
    try:
        if getattr(inst, "index", None) is not None:
            index_size = int(inst.index.index.ntotal)
    except Exception:
        index_size = None
    return {
        "loaded": bool(getattr(inst, "_initialized", False)),
        "index_size": index_size,
    }


@router.get("/status")
async def scale_status(
    request: Request,
    _=Depends(require_staff_role(*_STAFF_ROLES)),
):
    """秤与外设状态：待结算池现状、桥活性推断、设备配置清单、识别状态。"""
    from .scale import ScaleService

    pool = _pool(request)
    target = datetime.now(_PREPACK_TZ).date()
    start, end = prepack_day_bounds(target)
    async with pool.acquire() as conn:
        await ensure_table(conn)
        pending_total = await conn.fetchval(
            "SELECT count(*) FROM scale_pending_line WHERE status = 'pending'"
        )
        today_rows = await conn.fetch(
            "SELECT status, count(*) AS n FROM scale_pending_line "
            "WHERE created_at >= $1 AND created_at < $2 GROUP BY status",
            start,
            end,
        )
        last_activity_at = await conn.fetchval(
            "SELECT max(created_at) FROM scale_pending_line"
        )
    today_counts = {str(r["status"]): int(r["n"]) for r in today_rows}
    pending_counts = {
        "pending_total": int(pending_total or 0),
        "today_pending": today_counts.get("pending", 0),
        "today_settled": today_counts.get("settled", 0),
        "today_void": today_counts.get("void", 0),
    }
    devices = await ScaleService(pool).list_devices()
    status = summarize_scale_status(
        pending_counts,
        last_activity_at,
        devices,
        recognition=_recognition_status(),
    )
    return {"date": target.isoformat(), **status}
