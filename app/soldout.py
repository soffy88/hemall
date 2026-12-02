"""沽清 (sold out for today) — 员工手动标记某商品今日售罄。

借鉴富掌柜「沽清」：货在系统里还有账面库存、但实物已卖完/挑剩不能卖时，
店员一键标记，当天顾客端立即停售，不必等库存归零或下架商品。

口径：
- 标记按上海日历日生效：行里存 soldout_date，只对当日有效，
  次日自动失效（隔日行不生效），不需要定时任务清理；
- 商城列表/详情返回 sold_out 标记，前台展示「今日售罄」并停加购；
- 加购接口 (POST /store/carts/line-items) 对沽清商品硬拦截 409，
  按件与称重两条路径都拦（在 variant 定价加载后、路径分叉前统一查）；
- 柜台结算不拦截：店员就在现场，卖没卖完以实物为准。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .deps import get_current_user, get_pool, require_staff_role

TZ = ZoneInfo("Asia/Shanghai")

DDL = """
CREATE TABLE IF NOT EXISTS product_soldout (
    product_id TEXT PRIMARY KEY,
    soldout_date DATE NOT NULL,
    operator_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""

router = APIRouter(
    prefix="/admin/soldout",
    tags=["soldout"],
    dependencies=[Depends(require_staff_role("admin", "support", "staff"))],
)


def shanghai_today(now: datetime | None = None) -> date:
    """当前上海日历日 (沽清的生效口径)。"""
    return (now or datetime.now(TZ)).astimezone(TZ).date()


async def ensure_soldout_schema(conn: Any) -> None:
    await conn.execute(DDL)


async def fetch_soldout_ids(conn: Any, *, on: date | None = None) -> set[str]:
    """某日生效中的沽清商品 id 集合 (默认今天)。"""
    await ensure_soldout_schema(conn)
    rows = await conn.fetch(
        "SELECT product_id FROM product_soldout WHERE soldout_date = $1",
        on or shanghai_today(),
    )
    return {str(r["product_id"]) for r in rows}


async def is_sold_out(conn: Any, product_id: str, *, on: date | None = None) -> bool:
    """某商品在某日是否沽清生效中 (默认今天)。"""
    await ensure_soldout_schema(conn)
    hit = await conn.fetchval(
        "SELECT 1 FROM product_soldout WHERE product_id = $1 AND soldout_date = $2",
        product_id,
        on or shanghai_today(),
    )
    return hit is not None


class SoldoutBody(BaseModel):
    product_id: str


@router.get("")
async def list_soldout(pool: Any = Depends(get_pool)) -> dict[str, Any]:
    """今日沽清清单 (带商品名)。"""
    today = shanghai_today()
    async with pool.acquire() as conn:
        await ensure_soldout_schema(conn)
        rows = await conn.fetch(
            """
            SELECT s.product_id, p.title, p.slug, s.soldout_date,
                   s.operator_id, s.created_at
            FROM product_soldout s
            LEFT JOIN product p ON p.id::text = s.product_id
            WHERE s.soldout_date = $1
            ORDER BY s.created_at DESC
            """,
            today,
        )
    return {
        "date": today.isoformat(),
        "items": [
            {
                "product_id": str(r["product_id"]),
                "title": r["title"],
                "slug": r["slug"],
                "soldout_date": r["soldout_date"].isoformat(),
                "operator_id": r["operator_id"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ],
    }


@router.post("", status_code=201)
async def set_soldout(
    body: SoldoutBody,
    pool: Any = Depends(get_pool),
    principal: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """标记某商品今日沽清 (重复标记幂等, 刷新日期与经办)。"""
    operator_id = str(
        principal.get("id")
        or principal.get("sub")
        or principal.get("email")
        or "staff"
    )
    today = shanghai_today()
    async with pool.acquire() as conn:
        await ensure_soldout_schema(conn)
        exists = await conn.fetchval(
            "SELECT 1 FROM product WHERE id::text = $1 AND deleted_at IS NULL",
            body.product_id,
        )
        if exists is None:
            raise HTTPException(404, "product not found")
        row = await conn.fetchrow(
            """
            INSERT INTO product_soldout (product_id, soldout_date, operator_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (product_id) DO UPDATE
                SET soldout_date = EXCLUDED.soldout_date,
                    operator_id = EXCLUDED.operator_id,
                    created_at = NOW()
            RETURNING product_id, soldout_date, created_at
            """,
            body.product_id,
            today,
            operator_id,
        )
    return {
        "product_id": str(row["product_id"]),
        "soldout_date": row["soldout_date"].isoformat(),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


@router.delete("/{product_id}")
async def clear_soldout(
    product_id: str,
    pool: Any = Depends(get_pool),
) -> dict[str, Any]:
    """取消沽清 (幂等：没标记过也返回 ok)。"""
    async with pool.acquire() as conn:
        await ensure_soldout_schema(conn)
        await conn.execute(
            "DELETE FROM product_soldout WHERE product_id = $1", product_id
        )
    return {"ok": True, "product_id": product_id}
