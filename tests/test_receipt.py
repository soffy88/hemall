"""小票接口测试（feat/receipt-print）。

覆盖：
- 纯函数：手机号脱敏、每基准价 → 元/斤换算。
- 数据组装 get_order_receipt：全部取落库值——称重行（重量/每斤价/行
  小计）、按件行、优惠拆分（会员优惠 = discount 总额 − 购物券 − 代金券）、
  支付方式/实收/找零/收银员、无结算记录时 payment 为空、未知订单 None。
- HTTP 鉴权双通道：员工令牌（角色白名单）放行、商家顾客令牌放行、
  普通顾客 403、无令牌 401、员工令牌查未知订单 404。
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


# ── 纯函数 ────────────────────────────────────────────────────────────────


def test_mask_phone():
    from app.receipt import mask_phone

    assert mask_phone("13800138000") == "138****8000"
    assert mask_phone(None) is None
    assert mask_phone("") is None
    assert mask_phone("0752-1234567") == "0752-1234567"


def test_per_jin_cents():
    from app.receipt import per_jin_cents

    assert per_jin_cents(598, 500) == 598  # 基准 500g：本身即元/斤
    assert per_jin_cents(299, 250) == 598  # 基准 250g：×2
    assert per_jin_cents(100, 300) == 167  # 166.66… 四舍五入
    assert per_jin_cents(598, 0) == 598  # 基准缺失按 500 兜底


# ── 落库种子 ──────────────────────────────────────────────────────────────


async def _seed_counter_order(pool, *, with_settlement: bool = True):
    """种一笔柜台订单：2 称重行（不同计价基准）+ 1 按件行 + 券抵扣。"""
    import asyncpg  # noqa: F401  （仅标注依赖，pool 由 fixture 给）

    cid = uuid.uuid4()
    ticket_id = uuid.uuid4()
    order_id = uuid.uuid4()
    tag = uuid.uuid4().hex[:8]
    async with pool.acquire() as conn:
        await conn.execute(
            'INSERT INTO "customer" (id, email, phone, status, is_merchant, created_at, updated_at)'
            " VALUES ($1, $2, '13800138000', 'active', false, NOW(), NOW())",
            cid,
            f"receipt-{tag}@test.dev",
        )
        variants = {}
        for key, title, mode, price, basis in (
            ("potato", "土豆", "weight", 598, 500),
            ("greens", "青菜", "weight", 299, 250),
            ("eggs", "鸡蛋", "piece", 550, 500),
        ):
            pid, vid = uuid.uuid4(), uuid.uuid4()
            await conn.execute(
                "INSERT INTO product (id, title, slug, status) VALUES ($1, $2, $3, 'published')",
                pid,
                title,
                f"receipt-{key}-{tag}",
            )
            await conn.execute(
                "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode,"
                " unit_price_cents, price_basis_grams, status, option_values)"
                " VALUES ($1, $2, $3, $4, $5, $6, 'active', '{}'::jsonb)",
                vid,
                pid,
                f"RCPT-{key.upper()}-{tag}",
                mode,
                price,
                basis,
            )
            variants[key] = vid
            variants[key + "_sku"] = f"RCPT-{key.upper()}-{tag}"
        await conn.execute(
            'INSERT INTO "counter_ticket" (id, status, created_by)'
            " VALUES ($1, 'settled', 'tester')",
            ticket_id,
        )
        # 小计 371+359+1100=1830；discount 总额 230 = 会员优惠 80 + 购物券 100 + 代金券 50
        await conn.execute(
            'INSERT INTO "customer_order" '
            "(id, cart_id, customer_id, region_code, currency, status,"
            " subtotal_cents, discount_cents, tax_cents, shipping_cents,"
            " grand_total_cents, billing_address, shipping_address,"
            " discount_kind, voucher_redeemed_cents, cash_voucher_redeemed_cents,"
            " channel, counter_ticket_id, order_no)"
            " VALUES ($1, NULL, $2, NULL, 'CNY', 'completed', 1830, 230, 0, 0,"
            " 1600, '{}'::jsonb, '{}'::jsonb, 'member', 100, 50,"
            " 'counter', $3, $4)",
            order_id,
            cid,
            ticket_id,
            f"RCPT{tag}",
        )
        for vid, qty, unit, total, weight in (
            (variants["potato"], 2, 598, 371, 620),
            (variants["greens"], 2, 299, 359, 300),
            (variants["eggs"], 2, 550, 1100, None),
        ):
            await conn.execute(
                'INSERT INTO "order_line_item" '
                "(id, order_id, batch_id, variant_id, quantity, preorder_qty,"
                " unit_price_cents, line_total_cents, location_id, weight_grams)"
                " VALUES ($1, $2, NULL, $3, $4, 0, $5, $6, NULL, $7)",
                uuid.uuid4(),
                order_id,
                vid,
                qty,
                unit,
                total,
                weight,
            )
        if with_settlement:
            await conn.execute(
                'INSERT INTO "counter_settlement" '
                "(ticket_id, cashier_id, method, amount_due_cents,"
                " amount_received_cents, change_cents)"
                " VALUES ($1, 'cashier-1', 'cash', 1600, 2000, 400)",
                ticket_id,
            )
    return SimpleNamespace(
        order_id=str(order_id),
        customer_id=str(cid),
        order_no=f"RCPT{tag}",
        sku={k: variants[k + "_sku"] for k in ("potato", "greens", "eggs")},
    )


@pytest.fixture()
async def pool():
    import asyncpg

    p = await asyncpg.create_pool(dsn=TEST_DSN)
    yield p
    await p.close()


@needs_db
async def test_receipt_assembly_from_stored_order(pool):
    from app.receipt import get_order_receipt

    seed = await _seed_counter_order(pool)
    r = await get_order_receipt(pool, seed.order_id)
    assert r is not None
    assert r["order_no"] == seed.order_no
    assert r["store_name"] == "小宋菜园"
    assert r["customer_phone_masked"] == "138****8000"
    assert r["cashier_id"] == "cashier-1"
    assert r["settled_at"] is not None

    lines = {line["sku_code"]: line for line in r["lines"]}
    potato = lines[seed.sku["potato"]]
    assert potato["pricing_mode"] == "weight"
    assert potato["weight_grams"] == 620
    assert potato["unit_price_per_jin_cents"] == 598
    assert potato["line_total_cents"] == 371
    greens = lines[seed.sku["greens"]]
    assert greens["price_basis_grams"] == 250
    assert greens["unit_price_per_jin_cents"] == 598  # 299/250g → 598/斤
    eggs = lines[seed.sku["eggs"]]
    assert eggs["pricing_mode"] == "piece"
    assert eggs["quantity"] == 2
    assert eggs["weight_grams"] is None

    assert r["subtotal_cents"] == 1830
    assert r["member_discount_cents"] == 80  # 230 − 100 − 50
    assert r["voucher_redeemed_cents"] == 100
    assert r["cash_voucher_redeemed_cents"] == 50
    assert r["discount_cents"] == 230
    assert r["grand_total_cents"] == 1600

    pay = r["payment"]
    assert pay is not None
    assert pay["method"] == "cash"
    assert pay["method_label"] == "现金"
    assert pay["amount_due_cents"] == 1600
    assert pay["amount_received_cents"] == 2000
    assert pay["change_cents"] == 400


@needs_db
async def test_receipt_without_settlement_record(pool):
    from app.receipt import get_order_receipt

    seed = await _seed_counter_order(pool, with_settlement=False)
    r = await get_order_receipt(pool, seed.order_id)
    assert r is not None
    assert r["payment"] is None
    assert r["settled_at"] is None
    assert r["cashier_id"] is None


@needs_db
async def test_receipt_unknown_order_is_none(pool):
    from app.receipt import get_order_receipt

    assert await get_order_receipt(pool, str(uuid.uuid4())) is None


# ── HTTP：双通道鉴权 ─────────────────────────────────────────────────────


@pytest.fixture
async def http_env(monkeypatch, tmp_path):
    """真实 DB 的 TestClient + 一笔已种好的柜台订单 + 令牌工厂。"""
    from obase.persistence.pool import PgPool

    from app.deps import get_settings

    assert TEST_DSN is not None
    pool = await PgPool.create(name="hemall_receipt_test", dsn=TEST_DSN, min_size=1, max_size=5)

    monkeypatch.setenv("HEMALL_PG_DSN", TEST_DSN)
    monkeypatch.setenv("HEMALL_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv(
        "HEMALL_REDIS_URL",
        os.environ.get("HEMALL_REDIS_URL", "redis://127.0.0.1:56379/0"),
    )
    get_settings.cache_clear()

    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app()
    seed = await _seed_counter_order(pool)
    merchant_id = str(uuid.uuid4())
    plain_id = str(uuid.uuid4())
    tag = uuid.uuid4().hex[:8]
    async with pool.acquire() as conn:
        for cid, merchant in ((merchant_id, True), (plain_id, False)):
            await conn.execute(
                'INSERT INTO "customer" (id, email, status, is_merchant, created_at, updated_at)'
                " VALUES ($1, $2, 'active', $3, NOW(), NOW())",
                cid,
                f"receipt-http-{tag}-{cid[:4]}@test.dev",
                merchant,
            )

    import jwt as pyjwt

    settings = get_settings()

    def staff_token(role: str = "admin") -> str:
        return pyjwt.encode(
            {"sub": "receipt-staff", "email": "staff@test.dev", "role": role, "typ": "staff"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    def customer_token(cid: str) -> str:
        return pyjwt.encode(
            {"customer_id": cid, "email": "c@test.dev", "typ": "customer"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    with TestClient(app) as client:
        db_health = client.get("/health/ready").json()["checks"]["database"]["status"]
        if db_health != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")
        yield SimpleNamespace(
            client=client,
            seed=seed,
            staff_token=staff_token,
            customer_token=customer_token,
            merchant_id=merchant_id,
            plain_id=plain_id,
        )

    async with pool.acquire() as conn:
        await conn.execute(
            'DELETE FROM "customer" WHERE id = ANY($1)',
            [seed.customer_id, merchant_id, plain_id],
        )
    await pool.close()


@needs_db
class TestReceiptHttp:
    def test_staff_can_read_receipt(self, http_env):
        r = http_env.client.get(
            f"/admin/orders/{http_env.seed.order_id}/receipt",
            headers={"Authorization": f"Bearer {http_env.staff_token()}"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["order_no"] == http_env.seed.order_no
        assert body["grand_total_cents"] == 1600
        assert body["payment"]["method_label"] == "现金"

    def test_merchant_customer_can_read_receipt(self, http_env):
        r = http_env.client.get(
            f"/admin/orders/{http_env.seed.order_id}/receipt",
            headers={"Authorization": f"Bearer {http_env.customer_token(http_env.merchant_id)}"},
        )
        assert r.status_code == 200

    def test_plain_customer_forbidden(self, http_env):
        r = http_env.client.get(
            f"/admin/orders/{http_env.seed.order_id}/receipt",
            headers={"Authorization": f"Bearer {http_env.customer_token(http_env.plain_id)}"},
        )
        assert r.status_code == 403

    def test_staff_wrong_role_forbidden(self, http_env):
        r = http_env.client.get(
            f"/admin/orders/{http_env.seed.order_id}/receipt",
            headers={"Authorization": f"Bearer {http_env.staff_token(role='clerk')}"},
        )
        assert r.status_code == 403

    def test_anonymous_unauthorized(self, http_env):
        r = http_env.client.get(f"/admin/orders/{http_env.seed.order_id}/receipt")
        assert r.status_code == 401

    def test_unknown_order_404(self, http_env):
        r = http_env.client.get(
            f"/admin/orders/{uuid.uuid4()}/receipt",
            headers={"Authorization": f"Bearer {http_env.staff_token()}"},
        )
        assert r.status_code == 404
