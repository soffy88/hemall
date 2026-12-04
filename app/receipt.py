"""结算小票（顾客对单联 + 店存联）只读接口。

需求（2026-12-04 用户定版）：顾客付款后必须打印小票——顾客对单、店里
留底、防纠纷。小票一律从**已落库**数据渲染，结算当下的内存响应不作数，
这样事后按订单号补打与原件逐分一致。

数据来源（柜台两条结算链同构，殊途同归）：
- 柜台页 /shop/counter 的单据结算与待结算池 /store/pos/pending 的汇总
  结算，都经 app.storefront._create_counter_order 落同一批表：
  customer_order（channel='counter'、status='completed'、order_no、
  subtotal/discount/voucher/cash_voucher/grand_total）+
  order_line_item（quantity 为库存份数、unit_price_cents 为每
  price_basis_grams 的价、weight_grams 称重行有/按件行为 NULL）+
  counter_settlement（经 customer_order.counter_ticket_id 关联：
  method/实收/找零/cashier_id/settled_at）。
- 优惠口径与落库一致，不另算：customer_order.discount_cents 是
  「会员 98 折 + 会员日特价 + 购物券 + 代金券」的总额，其中购物券
  （voucher_redeemed_cents）与代金券（cash_voucher_redeemed_cents）
  分别落列；98 折与会员日特价未分别落库，小票合并展示为「会员优惠」
  = discount_cents − 购物券 − 代金券（见 get_order_receipt）。
- 称重行单价展示「元/斤」：unit_price_cents × 500 ÷ price_basis_grams，
  与秤计价基准（元/斤）同口径；金额一律取落库 line_total_cents。

鉴权：小票含会员手机号（脱敏后仍属敏感）与全单金额，只许两类主体看：
员工令牌（admin/support/staff，与待结算池同白名单），或顾客令牌且该
顾客是商家账号（is_merchant，柜台页会话）/同邮箱员工（is_staff，
工作台会话）。其余一律 401/403。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from .deps import (
    _bearer,
    assert_staff_role,
    get_current_customer,
    get_current_user,
    get_settings,
)
from .product_photo import customer_is_staff

router = APIRouter(prefix="/admin", tags=["receipt"])

_STAFF_ROLES = ("admin", "support", "staff")

#: 支付方式落库值 → 小票展示名（counter_settlement.method 的 CHECK 集合）。
PAYMENT_METHOD_LABELS = {
    "cash": "现金",
    "wechat": "微信",
    "alipay": "支付宝",
    "stored_value": "储值",
}

STORE_NAME = "小宋菜园"


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        from .db_recovery import kick_pool_recovery

        kick_pool_recovery(request.app)
        raise HTTPException(503, "database not ready")
    return pool


def mask_phone(phone: str | None) -> str | None:
    """手机号脱敏：138****8000。长度不足的原样返回（座机等不硬套）。"""
    if not phone:
        return None
    digits = str(phone).strip()
    if len(digits) == 11 and digits.isdigit():
        return f"{digits[:3]}****{digits[-4:]}"
    return digits


def per_jin_cents(unit_price_cents: int, price_basis_grams: int) -> int:
    """每基准价 → 元/斤（分/500g），四舍五入到分。"""
    basis = int(price_basis_grams) if price_basis_grams else 500
    value = (Decimal(int(unit_price_cents)) * Decimal(500)) / Decimal(basis)
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


async def get_order_receipt(pool: Any, order_id: str) -> dict[str, Any] | None:
    """按订单 id 组装小票数据；订单不存在返回 None。

    全部金额/数量取落库值，本函数只做展示所需的换算（元/斤、脱敏、
    会员优惠合并额），不重算任何结算口径。
    """
    async with pool.acquire() as conn:
        order = await conn.fetchrow(
            "SELECT o.id, o.order_no, o.channel, o.status, o.customer_id, "
            "o.subtotal_cents, o.discount_cents, o.discount_kind, "
            "o.voucher_redeemed_cents, o.cash_voucher_redeemed_cents, "
            "o.grand_total_cents, o.counter_ticket_id, o.created_at, "
            "c.phone AS customer_phone "
            'FROM "customer_order" o '
            'LEFT JOIN "customer" c ON c.id = o.customer_id '
            "WHERE o.id = $1",
            order_id,
        )
        if order is None:
            return None
        line_rows = await conn.fetch(
            "SELECT oli.quantity, oli.unit_price_cents, oli.line_total_cents, "
            "oli.weight_grams, pv.sku_code, pv.pricing_mode, "
            "COALESCE(pv.price_basis_grams, 500) AS price_basis_grams, "
            "p.title AS product_title "
            'FROM "order_line_item" oli '
            'LEFT JOIN "product_variant" pv ON pv.id = oli.variant_id '
            'LEFT JOIN "product" p ON p.id = pv.product_id '
            "WHERE oli.order_id = $1 ORDER BY oli.id",
            order["id"],
        )
        settlement = None
        if order["counter_ticket_id"] is not None:
            settlement = await conn.fetchrow(
                "SELECT method, amount_due_cents, amount_received_cents, "
                "change_cents, cashier_id, settled_at "
                'FROM "counter_settlement" WHERE ticket_id = $1 '
                "ORDER BY settled_at DESC LIMIT 1",
                order["counter_ticket_id"],
            )

    lines: list[dict[str, Any]] = []
    for row in line_rows:
        weight_grams = row["weight_grams"]
        pricing_mode = row["pricing_mode"] or ("weight" if weight_grams is not None else "piece")
        basis = int(row["price_basis_grams"] or 500)
        lines.append(
            {
                "title": row["product_title"] or row["sku_code"] or "商品",
                "sku_code": row["sku_code"],
                "pricing_mode": pricing_mode,
                "quantity": int(row["quantity"]),
                "weight_grams": int(weight_grams) if weight_grams is not None else None,
                "price_basis_grams": basis,
                "unit_price_cents": int(row["unit_price_cents"]),
                "unit_price_per_jin_cents": per_jin_cents(int(row["unit_price_cents"]), basis),
                "line_total_cents": int(row["line_total_cents"]),
            }
        )

    discount_total = int(order["discount_cents"] or 0)
    voucher = int(order["voucher_redeemed_cents"] or 0)
    cash_voucher = int(order["cash_voucher_redeemed_cents"] or 0)
    # 98 折与会员日特价未分别落库，合并展示（总额与落库 discount 对齐）。
    member_discount = max(0, discount_total - voucher - cash_voucher)

    payment = None
    settled_at = None
    cashier_id = None
    if settlement is not None:
        method = str(settlement["method"])
        payment = {
            "method": method,
            "method_label": PAYMENT_METHOD_LABELS.get(method, method),
            "amount_due_cents": int(settlement["amount_due_cents"]),
            "amount_received_cents": int(settlement["amount_received_cents"]),
            "change_cents": int(settlement["change_cents"]),
        }
        settled_at = settlement["settled_at"]
        cashier_id = settlement["cashier_id"]

    return {
        "order_id": str(order["id"]),
        "order_no": order["order_no"],
        "channel": order["channel"],
        "status": order["status"],
        "store_name": STORE_NAME,
        "created_at": order["created_at"],
        "settled_at": settled_at,
        "cashier_id": cashier_id,
        "customer_phone_masked": mask_phone(order["customer_phone"]),
        "lines": lines,
        "subtotal_cents": int(order["subtotal_cents"] or 0),
        "member_discount_cents": member_discount,
        "voucher_redeemed_cents": voucher,
        "cash_voucher_redeemed_cents": cash_voucher,
        "discount_cents": discount_total,
        "discount_kind": order["discount_kind"],
        "grand_total_cents": int(order["grand_total_cents"] or 0),
        "payment": payment,
    }


async def require_receipt_viewer(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings=Depends(get_settings),
) -> dict[str, Any]:
    """小票查看权限：员工令牌（角色白名单）或商家/员工顾客令牌。"""
    try:
        principal = get_current_user(request, creds, settings)
        assert_staff_role(principal, _STAFF_ROLES)
        return {"kind": "staff", "user_id": principal["user_id"]}
    except HTTPException as exc:
        if exc.status_code == 403:
            raise  # 员工令牌但角色不够：明确 403，不降级去试顾客通道
    try:
        customer = get_current_customer(request, creds, settings)
    except HTTPException:
        raise HTTPException(401, "not authenticated") from None
    pool = _pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT is_merchant FROM "customer" WHERE id = $1 AND deleted_at IS NULL',
            customer["customer_id"],
        )
    if row is None:
        raise HTTPException(401, "not authenticated")
    if bool(row["is_merchant"]) or await customer_is_staff(pool, customer["customer_id"]):
        return {"kind": "customer", "customer_id": customer["customer_id"]}
    raise HTTPException(403, "receipt requires a staff or merchant account")


@router.get("/orders/{order_id}/receipt")
async def get_receipt(
    order_id: str,
    request: Request,
    _viewer=Depends(require_receipt_viewer),
):
    """小票数据（落库渲染，支持事后按订单号补打）。"""
    receipt = await get_order_receipt(_pool(request), order_id)
    if receipt is None:
        raise HTTPException(404, "order not found")
    return receipt
