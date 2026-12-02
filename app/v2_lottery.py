"""小宋菜园 v2 注册抽奖（R8，预热定版 2026-12-02）。

定版口径（xiaosong-preheat-decisions-dec5.md，用户逐档拍板）：
- 注册三重礼之一：每个注册会员 1 次抽奖机会，100% 中奖。
- 奖池五档：200 元购物券 5% / 一板鲜鸡蛋（30 枚）3% / 西红柿+土豆 7% /
  20 元购物券 35% / 5 元购物券 50%。一等奖不设名额上限，按概率执行。
- 购物券奖：满 29 可用、30 天有效，经 _accrue_shopping_voucher 入账
  （幂等键 lottery:draw:<draw_id>）。
- 实物奖：中奖记录待领取，开业后到店领，店员在管理端核销；
  实物库存上限等到货量（管理端可设 stock_remaining）；某档实物售罄
  （stock_remaining=0）时其概率自动降档并入五等 5 元购物券。
- 开放期默认 2026-12-05 00:00 ~ 12-14 23:59（+08:00），管理端可改。
- 常态化（2026-12-02 用户定）：活动期后转长期开放——每月最后一天
  为抽奖日（上海日期），当天每位会员自动获得 1 次机会
  （source='lotteryday'，按日期唯一，未用完可攒到下个抽奖日）。
  每周六会员日做其它福利活动、不开放抽奖（用户同日修正）。
  常态化起始日 recurring_from 默认 2026-12-15（活动期次日），管理端可改。

机会发放：注册礼的机会在顾客首次访问抽奖状态/抽奖时惰性补发
（signup 来源一人一次，唯一索引守卫），覆盖全部注册路径；
管理端可按手机号/顾客 ID 额外补发（source='admin'）。
抽奖在单个事务内完成：锁机会行 + 锁奖池行（串行化库存扣减），
服务端 secrets 抽签，券奖同事务入账，失败整体回滚。
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import get_current_customer, require_staff_role
from .v2_rewards import _accrue_shopping_voucher

logger = logging.getLogger("hemall.v2_lottery")

VOUCHER_VALIDITY_DAYS = 30  # 抽奖购物券有效期（定版）
FALLBACK_TIER = 5  # 实物售罄降档目标：五等 5 元购物券

_LOTTERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS lottery_prize (
    id UUID PRIMARY KEY,
    tier INTEGER NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    probability_bp INTEGER NOT NULL DEFAULT 0,
    stock_remaining INTEGER,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS lottery_config (
    id INTEGER PRIMARY KEY,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    starts_at TIMESTAMPTZ NOT NULL,
    ends_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS lottery_chance (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL,
    source TEXT NOT NULL DEFAULT 'signup',
    used_draw_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    used_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_lottery_chance_signup
    ON lottery_chance (customer_id) WHERE source = 'signup';
CREATE INDEX IF NOT EXISTS idx_lottery_chance_customer
    ON lottery_chance (customer_id, used_at);
CREATE TABLE IF NOT EXISTS lottery_draw (
    id UUID PRIMARY KEY,
    customer_id UUID NOT NULL,
    chance_id UUID NOT NULL,
    prize_id UUID NOT NULL,
    substituted_from_prize_id UUID,
    redemption_status TEXT NOT NULL DEFAULT 'not_applicable',
    redeemed_at TIMESTAMPTZ,
    redeemed_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lottery_draw_customer
    ON lottery_draw (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_lottery_draw_redemption
    ON lottery_draw (redemption_status, created_at);
INSERT INTO lottery_config (id, enabled, starts_at, ends_at)
VALUES (1, TRUE, '2026-12-05T00:00:00+08:00', '2026-12-14T23:59:59+08:00')
ON CONFLICT (id) DO NOTHING;
INSERT INTO lottery_prize (id, tier, name, kind, amount_cents, probability_bp)
VALUES ('00000000-0000-4000-8000-000000000101', 1, '200元购物券', 'shopping_voucher', 20000, 500)
ON CONFLICT (id) DO NOTHING;
INSERT INTO lottery_prize (id, tier, name, kind, amount_cents, probability_bp)
VALUES ('00000000-0000-4000-8000-000000000102', 2, '一板鲜鸡蛋（30枚）', 'physical', 0, 300)
ON CONFLICT (id) DO NOTHING;
INSERT INTO lottery_prize (id, tier, name, kind, amount_cents, probability_bp)
VALUES ('00000000-0000-4000-8000-000000000103', 3, '西红柿+土豆（两颗）', 'physical', 0, 700)
ON CONFLICT (id) DO NOTHING;
INSERT INTO lottery_prize (id, tier, name, kind, amount_cents, probability_bp)
VALUES ('00000000-0000-4000-8000-000000000104', 4, '20元购物券', 'shopping_voucher', 2000, 3500)
ON CONFLICT (id) DO NOTHING;
INSERT INTO lottery_prize (id, tier, name, kind, amount_cents, probability_bp)
VALUES ('00000000-0000-4000-8000-000000000105', 5, '5元购物券', 'shopping_voucher', 500, 5000)
ON CONFLICT (id) DO NOTHING;
ALTER TABLE lottery_config ADD COLUMN IF NOT EXISTS recurring_enabled
    BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE lottery_config ADD COLUMN IF NOT EXISTS recurring_from DATE;
ALTER TABLE lottery_chance ADD COLUMN IF NOT EXISTS chance_date DATE;
CREATE UNIQUE INDEX IF NOT EXISTS idx_lottery_chance_lotteryday
    ON lottery_chance (customer_id, chance_date) WHERE source = 'lotteryday';
"""


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        from .db_recovery import kick_pool_recovery

        kick_pool_recovery(request.app)
        raise HTTPException(503, "database not ready")
    return pool


async def ensure_lottery_schema(conn: Any) -> None:
    for stmt in _LOTTERY_SCHEMA.split(";"):
        if stmt.strip():
            await conn.execute(stmt)


async def ensure_signup_chance(conn: Any, customer_id: str) -> None:
    """注册礼抽奖机会：一人一次（部分唯一索引 + ON CONFLICT 守卫）。"""
    await conn.execute(
        "INSERT INTO lottery_chance (customer_id, source) VALUES ($1, 'signup') "
        "ON CONFLICT (customer_id) WHERE source = 'signup' DO NOTHING",
        uuid.UUID(customer_id),
    )


async def ensure_lotteryday_chance(conn: Any, customer_id: str, today: date) -> None:
    """抽奖日机会：每个抽奖日一人一次（按日期唯一索引守卫）。"""
    await conn.execute(
        "INSERT INTO lottery_chance (customer_id, source, chance_date) "
        "VALUES ($1, 'lotteryday', $2) "
        "ON CONFLICT (customer_id, chance_date) WHERE source = 'lotteryday' DO NOTHING",
        uuid.UUID(customer_id),
        today,
    )


async def _get_config(conn: Any) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM lottery_config WHERE id = 1")
    return dict(row) if row else {}


def _config_open(cfg: dict[str, Any], now: datetime) -> bool:
    return bool(
        cfg
        and cfg.get("enabled")
        and cfg.get("starts_at") is not None
        and cfg["starts_at"] <= now <= cfg["ends_at"]
    )


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _shanghai_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(_SHANGHAI).date()


def _is_open_day(d: date) -> bool:
    """抽奖日：每月最后一天（周六会员日做其它福利，不开放抽奖）。"""
    return (d + timedelta(days=1)).day == 1


def _recurring_open(cfg: dict[str, Any], today: date) -> bool:
    return bool(
        cfg.get("recurring_enabled")
        and cfg.get("recurring_from") is not None
        and today >= cfg["recurring_from"]
        and _is_open_day(today)
    )


def _config_out(cfg: dict[str, Any], now: datetime, today: date) -> dict[str, Any]:
    recurring = _recurring_open(cfg, today)
    return {
        "enabled": bool(cfg.get("enabled")),
        "starts_at": cfg["starts_at"].isoformat() if cfg.get("starts_at") else None,
        "ends_at": cfg["ends_at"].isoformat() if cfg.get("ends_at") else None,
        "open_now": _config_open(cfg, now) or recurring,
        "recurring_enabled": bool(cfg.get("recurring_enabled")),
        "recurring_from": cfg["recurring_from"].isoformat() if cfg.get("recurring_from") else None,
        "recurring_open_today": recurring,
    }


def _prize_out(row: Any, *, public: bool = False) -> dict[str, Any]:
    out = {
        "id": str(row["id"]),
        "tier": row["tier"],
        "name": row["name"],
        "kind": row["kind"],
        "amount_cents": row["amount_cents"],
        "probability_bp": row["probability_bp"],
        "active": row["active"],
    }
    if not public:
        out["stock_remaining"] = row["stock_remaining"]
    return out


def _draw_out(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in ("id", "customer_id", "chance_id", "prize_id", "substituted_from_prize_id"):
        if out.get(key) is not None:
            out[key] = str(out[key])
    for key in ("created_at", "redeemed_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    return out


async def get_lottery_status(
    pool: Any, customer_id: str, *, today: date | None = None
) -> dict[str, Any]:
    now = datetime.now(UTC)
    today = today or _shanghai_today(now)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            await ensure_signup_chance(conn, customer_id)
            cfg = await _get_config(conn)
            if _recurring_open(cfg, today):
                await ensure_lotteryday_chance(conn, customer_id, today)
            prizes = await conn.fetch("SELECT * FROM lottery_prize WHERE active ORDER BY tier")
            chances_left = await conn.fetchval(
                "SELECT COUNT(*) FROM lottery_chance WHERE customer_id = $1 AND used_at IS NULL",
                uuid.UUID(customer_id),
            )
            draws = await conn.fetch(
                "SELECT d.*, p.name AS prize_name, p.kind AS prize_kind, "
                "p.amount_cents AS prize_amount_cents, p.tier AS prize_tier "
                "FROM lottery_draw d JOIN lottery_prize p ON p.id = d.prize_id "
                "WHERE d.customer_id = $1 ORDER BY d.created_at DESC LIMIT 50",
                uuid.UUID(customer_id),
            )
    return {
        "campaign": _config_out(cfg, now, today),
        "chances_left": int(chances_left or 0),
        "prizes": [_prize_out(p, public=True) for p in prizes],
        "draws": [_draw_out(d) for d in draws],
    }


class LotteryError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def perform_draw(pool: Any, customer_id: str, *, today: date | None = None) -> dict[str, Any]:
    """抽一次奖：单事务内锁机会+奖池、抽签、扣库存、券奖入账。"""
    now = datetime.now(UTC)
    today = today or _shanghai_today(now)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            await ensure_signup_chance(conn, customer_id)
            cfg = await _get_config(conn)
            if _recurring_open(cfg, today):
                await ensure_lotteryday_chance(conn, customer_id, today)
            if not (_config_open(cfg, now) or _recurring_open(cfg, today)):
                raise LotteryError("lottery_not_open")
            chance = await conn.fetchrow(
                "SELECT * FROM lottery_chance WHERE customer_id = $1 "
                "AND used_at IS NULL ORDER BY created_at LIMIT 1 FOR UPDATE",
                uuid.UUID(customer_id),
            )
            if chance is None:
                raise LotteryError("no_chance")
            prizes = await conn.fetch(
                "SELECT * FROM lottery_prize WHERE active ORDER BY tier FOR UPDATE"
            )
            fallback = next((p for p in prizes if p["tier"] == FALLBACK_TIER), None)
            # 概率分段：售罄实物档的概率质量整段改记到五等奖上，
            # 命中该段时 awarded=五等、substituted_from=原实物档。
            segments: list[tuple[Any, int, Any]] = []
            total = 0
            for p in prizes:
                w = int(p["probability_bp"])
                if w <= 0:
                    continue
                sold_out = (
                    p["kind"] == "physical"
                    and p["stock_remaining"] is not None
                    and p["stock_remaining"] <= 0
                )
                if sold_out and fallback is not None:
                    segments.append((fallback, w, p))
                else:
                    segments.append((p, w, None))
                total += w
            if total <= 0:
                raise LotteryError("pool_empty")
            roll = secrets.randbelow(total)
            awarded = None
            substituted_from = None
            cursor = 0
            for seg_prize, width, origin in segments:
                if roll < cursor + width:
                    awarded = seg_prize
                    substituted_from = origin
                    break
                cursor += width
            if awarded is None:  # pragma: no cover - roll < total 保证命中
                raise LotteryError("pool_empty")
            if awarded["kind"] == "physical" and awarded["stock_remaining"] is not None:
                await conn.execute(
                    "UPDATE lottery_prize SET stock_remaining = stock_remaining - 1, "
                    "updated_at = now() WHERE id = $1",
                    awarded["id"],
                )
            draw_id = uuid.uuid4()
            redemption = "pending" if awarded["kind"] == "physical" else "not_applicable"
            await conn.execute(
                "INSERT INTO lottery_draw (id, customer_id, chance_id, prize_id, "
                "substituted_from_prize_id, redemption_status) "
                "VALUES ($1, $2, $3, $4, $5, $6)",
                draw_id,
                uuid.UUID(customer_id),
                chance["id"],
                awarded["id"],
                substituted_from["id"] if substituted_from else None,
                redemption,
            )
            await conn.execute(
                "UPDATE lottery_chance SET used_at = now(), used_draw_id = $1 WHERE id = $2",
                draw_id,
                chance["id"],
            )
            if awarded["kind"] == "shopping_voucher":
                ok = await _accrue_shopping_voucher(
                    conn,
                    customer_id=customer_id,
                    order_id=None,
                    amount_cents=int(awarded["amount_cents"]),
                    base_cents=0,
                    idempotency_key=f"lottery:draw:{draw_id}",
                    validity_days=VOUCHER_VALIDITY_DAYS,
                )
                if not ok:
                    raise LotteryError("grant_conflict")
            row = await conn.fetchrow(
                "SELECT d.*, p.name AS prize_name, p.kind AS prize_kind, "
                "p.amount_cents AS prize_amount_cents, p.tier AS prize_tier "
                "FROM lottery_draw d JOIN lottery_prize p ON p.id = d.prize_id "
                "WHERE d.id = $1",
                draw_id,
            )
    return _draw_out(row)


# ── 顾客端 ────────────────────────────────────────────────────────────────

router = APIRouter(prefix="/store/lottery", tags=["lottery"])


@router.get("/status")
async def lottery_status(
    request: Request,
    principal: dict = Depends(get_current_customer),
):
    pool = _pool(request)
    return await get_lottery_status(pool, str(principal["customer_id"]))


@router.post("/draw")
async def lottery_draw(
    request: Request,
    principal: dict = Depends(get_current_customer),
):
    pool = _pool(request)
    try:
        draw = await perform_draw(pool, str(principal["customer_id"]))
    except LotteryError as exc:
        status = {
            "lottery_not_open": 403,
            "no_chance": 400,
            "pool_empty": 503,
            "grant_conflict": 409,
        }.get(exc.code, 400)
        raise HTTPException(status, exc.code) from exc
    return {"draw": draw}


# ── 管理端 ────────────────────────────────────────────────────────────────

admin_router = APIRouter(prefix="/admin/lottery", tags=["lottery-admin"])

_STAFF = Depends(require_staff_role("admin", "support", "staff"))


@admin_router.get("/draws")
async def admin_list_draws(
    request: Request,
    redemption_status: str | None = None,
    principal: dict = _STAFF,
):
    pool = _pool(request)
    async with pool.acquire() as conn:
        await ensure_lottery_schema(conn)
        if redemption_status:
            rows = await conn.fetch(
                "SELECT d.*, p.name AS prize_name, p.tier AS prize_tier, "
                "c.email AS customer_email, c.phone AS customer_phone, "
                "c.name AS customer_name FROM lottery_draw d "
                "JOIN lottery_prize p ON p.id = d.prize_id "
                'JOIN "customer" c ON c.id = d.customer_id '
                "WHERE d.redemption_status = $1 "
                "ORDER BY d.created_at DESC LIMIT 200",
                redemption_status,
            )
        else:
            rows = await conn.fetch(
                "SELECT d.*, p.name AS prize_name, p.tier AS prize_tier, "
                "c.email AS customer_email, c.phone AS customer_phone, "
                "c.name AS customer_name FROM lottery_draw d "
                "JOIN lottery_prize p ON p.id = d.prize_id "
                'JOIN "customer" c ON c.id = d.customer_id '
                "ORDER BY d.created_at DESC LIMIT 200"
            )
    return {"draws": [_draw_out(r) for r in rows]}


@admin_router.post("/draws/{draw_id}/redeem")
async def admin_redeem_draw(
    request: Request,
    draw_id: str,
    principal: dict = _STAFF,
):
    pool = _pool(request)
    try:
        draw_uuid = uuid.UUID(draw_id)
    except ValueError:
        raise HTTPException(404, "draw not found") from None
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            updated = await conn.execute(
                "UPDATE lottery_draw SET redemption_status = 'redeemed', "
                "redeemed_at = now(), redeemed_by = $2 WHERE id = $1 "
                "AND redemption_status = 'pending'",
                draw_uuid,
                str(principal.get("customer_id") or principal.get("email") or "staff"),
            )
    if updated.endswith(" 0"):
        raise HTTPException(409, "draw not pending or not found")
    return {"redeemed": True, "draw_id": draw_id}


@admin_router.get("/prizes")
async def admin_list_prizes(request: Request, principal: dict = _STAFF):
    pool = _pool(request)
    async with pool.acquire() as conn:
        await ensure_lottery_schema(conn)
        rows = await conn.fetch("SELECT * FROM lottery_prize ORDER BY tier")
        cfg = await _get_config(conn)
    now = datetime.now(UTC)
    return {
        "prizes": [_prize_out(r) for r in rows],
        "config": _config_out(cfg, now, _shanghai_today(now)),
    }


class PrizeUpdate(BaseModel):
    stock_remaining: int | None = Field(default=None, ge=0)
    probability_bp: int | None = Field(default=None, ge=0, le=10000)
    active: bool | None = None


@admin_router.put("/prizes/{prize_id}")
async def admin_update_prize(
    request: Request,
    prize_id: str,
    data: PrizeUpdate,
    principal: dict = _STAFF,
):
    pool = _pool(request)
    try:
        prize_uuid = uuid.UUID(prize_id)
    except ValueError:
        raise HTTPException(404, "prize not found") from None
    fields = data.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "nothing to update")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            exists = await conn.fetchval("SELECT id FROM lottery_prize WHERE id = $1", prize_uuid)
            if exists is None:
                raise HTTPException(404, "prize not found")
            if "stock_remaining" in fields:
                await conn.execute(
                    "UPDATE lottery_prize SET stock_remaining = $2, "
                    "updated_at = now() WHERE id = $1",
                    prize_uuid,
                    fields["stock_remaining"],
                )
            if "probability_bp" in fields:
                await conn.execute(
                    "UPDATE lottery_prize SET probability_bp = $2, "
                    "updated_at = now() WHERE id = $1",
                    prize_uuid,
                    fields["probability_bp"],
                )
            if "active" in fields:
                await conn.execute(
                    "UPDATE lottery_prize SET active = $2, updated_at = now() WHERE id = $1",
                    prize_uuid,
                    fields["active"],
                )
            row = await conn.fetchrow("SELECT * FROM lottery_prize WHERE id = $1", prize_uuid)
    return {"prize": _prize_out(row)}


class ConfigUpdate(BaseModel):
    enabled: bool | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    recurring_enabled: bool | None = None
    recurring_from: date | None = None


@admin_router.put("/config")
async def admin_update_config(
    request: Request,
    data: ConfigUpdate,
    principal: dict = _STAFF,
):
    pool = _pool(request)
    fields = data.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "nothing to update")
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            if "enabled" in fields:
                await conn.execute(
                    "UPDATE lottery_config SET enabled = $1, updated_at = now() WHERE id = 1",
                    fields["enabled"],
                )
            if "starts_at" in fields:
                await conn.execute(
                    "UPDATE lottery_config SET starts_at = $1, updated_at = now() WHERE id = 1",
                    fields["starts_at"],
                )
            if "ends_at" in fields:
                await conn.execute(
                    "UPDATE lottery_config SET ends_at = $1, updated_at = now() WHERE id = 1",
                    fields["ends_at"],
                )
            if "recurring_enabled" in fields:
                await conn.execute(
                    "UPDATE lottery_config SET recurring_enabled = $1, "
                    "updated_at = now() WHERE id = 1",
                    fields["recurring_enabled"],
                )
            if "recurring_from" in fields:
                await conn.execute(
                    "UPDATE lottery_config SET recurring_from = $1, "
                    "updated_at = now() WHERE id = 1",
                    fields["recurring_from"],
                )
            cfg = await _get_config(conn)
    now = datetime.now(UTC)
    return {"config": _config_out(cfg, now, _shanghai_today(now))}


class GrantRequest(BaseModel):
    customer_id: str | None = None
    phone: str | None = None
    count: int = Field(default=1, ge=1, le=10)


@admin_router.post("/grant")
async def admin_grant_chances(
    request: Request,
    data: GrantRequest,
    principal: dict = _STAFF,
):
    pool = _pool(request)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_lottery_schema(conn)
            target = None
            if data.customer_id:
                target = await conn.fetchval(
                    'SELECT id FROM "customer" WHERE id = $1',
                    uuid.UUID(data.customer_id),
                )
            elif data.phone:
                target = await conn.fetchval(
                    'SELECT id FROM "customer" WHERE phone = $1',
                    data.phone.strip(),
                )
            if target is None:
                raise HTTPException(404, "customer not found")
            for _ in range(data.count):
                await conn.execute(
                    "INSERT INTO lottery_chance (customer_id, source) VALUES ($1, 'admin')",
                    target,
                )
    return {"granted": data.count, "customer_id": str(target)}
