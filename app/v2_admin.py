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
