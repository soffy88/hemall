"""小宋菜园 v2 店员端点（S5）：手机号预登记 + 收银端绑定。

挂载于 app/routers.py 的 build_router（与 product_photo 同模式），
权限用 deps.require_staff_role（admin/support/staff）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.cangzhu import resolve_referrer_id
from app.deps import require_staff_role
from app.v2_binding import (
    ensure_v2_binding_schema,
    normalize_phone,
    preregister_phone,
    staff_bind_referral,
)

_STAFF_ROLES = ("admin", "support", "staff")

router = APIRouter(tags=["v2-admin"])


def _pool(request: Any) -> Any:
    from .routers import _pool as pool_of

    return pool_of(request)


def _operator(principal: dict[str, Any]) -> str:
    return str(principal.get("id") or principal.get("sub") or principal.get("email") or "staff")


class PreregisterRequest(BaseModel):
    phone: str
    referral_code: str


class CounterBindRequest(BaseModel):
    customer_phone: str
    referral_code: str


@router.post("/admin/v2/referral/preregister")
async def admin_preregister(
    body: PreregisterRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    pool = _pool(request)
    await ensure_v2_binding_schema(pool)
    if normalize_phone(body.phone) is None:
        raise HTTPException(400, f"invalid phone: {body.phone}")
    async with pool.acquire() as conn:
        try:
            referrer_id = await resolve_referrer_id(conn, body.referral_code)
            preregister_id = await preregister_phone(
                conn,
                phone=body.phone,
                referrer_id=referrer_id,
                created_by=_operator(principal),
            )
        except Exception as exc:  # 唯一冲突（已有 pending）等落到 400
            if isinstance(exc, ValueError):
                raise HTTPException(400, str(exc)) from exc
            raise HTTPException(409, "phone already preregistered") from exc
    return {"preregister_id": preregister_id, "referrer_id": referrer_id}


@router.post("/admin/v2/referral/bind")
async def admin_counter_bind(
    body: CounterBindRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    pool = _pool(request)
    await ensure_v2_binding_schema(pool)
    try:
        return await staff_bind_referral(
            pool,
            customer_phone=body.customer_phone,
            referral_code=body.referral_code,
            operator=_operator(principal),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class OwnerActivateRequest(BaseModel):
    customer_phone: str


class OwnerStatusRequest(BaseModel):
    customer_phone: str
    note: str = ""


async def _customer_id_by_phone(pool: Any, phone: str) -> str:
    normalized = normalize_phone(phone)
    if normalized is None:
        raise HTTPException(400, f"invalid phone: {phone}")
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            'SELECT id FROM "customer" WHERE phone = $1 AND deleted_at IS NULL '
            "AND status = 'active'",
            normalized,
        )
    if row is None:
        raise HTTPException(404, f"customer not found for phone: {normalized}")
    return str(row["id"])


@router.post("/admin/v2/owner/activate")
async def admin_owner_activate(
    body: OwnerActivateRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    from app.v2_owner import activate_owner, ensure_v2_owner_schema

    pool = _pool(request)
    await ensure_v2_owner_schema(pool)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    return await activate_owner(pool, customer_id=customer_id, operator=_operator(principal))


@router.post("/admin/v2/owner/freeze")
async def admin_owner_freeze(
    body: OwnerStatusRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    from app.v2_owner import set_owner_status

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    try:
        return await set_owner_status(
            pool,
            customer_id=customer_id,
            status="frozen",
            operator=_operator(principal),
            note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/admin/v2/owner/unfreeze")
async def admin_owner_unfreeze(
    body: OwnerStatusRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    from app.v2_owner import set_owner_status

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    try:
        return await set_owner_status(
            pool,
            customer_id=customer_id,
            status="active",
            operator=_operator(principal),
            note=body.note,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/admin/v2/owner/cooling-off-cancel")
async def admin_owner_cooling_off_cancel(
    body: OwnerStatusRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    from app.v2_owner import cancel_within_cooling_off

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    try:
        return await cancel_within_cooling_off(
            pool, customer_id=customer_id, operator=_operator(principal)
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class RegpackSellRequest(BaseModel):
    customer_phone: str
    payment_method: str


class RegpackByPhoneRequest(BaseModel):
    customer_phone: str


@router.post("/admin/v2/regpack/sell", status_code=201)
async def admin_regpack_sell(
    body: RegpackSellRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    """柜台售卖注册礼包（v3 C6）：记账收款 200 元 → 发 200 元购物券 +
    大米待领取。每人限购 1 份，已购返回 409。"""

    from app.v2_regpack import sell_regpack

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    try:
        return await sell_regpack(
            pool,
            customer_id=customer_id,
            payment_method=body.payment_method,
            operator=_operator(principal),
        )
    except ValueError as exc:
        if "already purchased" in str(exc):
            raise HTTPException(409, str(exc)) from exc
        raise HTTPException(400, str(exc)) from exc


@router.post("/admin/v2/regpack/claim-rice")
async def admin_regpack_claim_rice(
    body: RegpackByPhoneRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    """大米领取核销：待领取 → 已领取并记时间。"""

    from app.v2_regpack import claim_regpack_rice

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    try:
        return await claim_regpack_rice(
            pool, customer_id=customer_id, operator=_operator(principal)
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/admin/v2/regpack/status")
async def admin_regpack_status(
    body: RegpackByPhoneRequest,
    request: Request,
    principal: dict[str, Any] = Depends(require_staff_role(*_STAFF_ROLES)),
) -> dict[str, Any]:
    """员工查询某顾客的礼包购买/大米领取状态。"""

    from app.v2_regpack import regpack_status

    pool = _pool(request)
    customer_id = await _customer_id_by_phone(pool, body.customer_phone)
    return await regpack_status(pool, customer_id)
