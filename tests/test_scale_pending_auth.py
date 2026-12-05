"""待结算池接口双通道鉴权测试（fix/pending-dual-auth）。

背景：门店工作台 /store/pos/pending 用顾客会话登录，但其数据接口
（GET/POST /admin/scale/pending-lines、settle、void 与
GET /admin/scale/member-by-phone）原先只认员工令牌，页面报
「expected token type 'staff', got 'customer'」。本次把小票接口
（PR #67）的双通道鉴权抽成 product_photo.authenticate_staff_or_merchant
共用，补到上述接口。本文件覆盖鉴权矩阵与操作员标识落库：

- 员工令牌（admin/support/staff）放行；错角色 403。
- 商家顾客令牌（is_merchant）放行；同邮箱 active app_user 的顾客
  令牌（is_staff）放行；app_user 被停用的顾客 403。
- 普通顾客 403；无令牌 401。
- 结算（写操作）双通道下 cashier_id 落操作员邮箱：员工通道取员工
  令牌邮箱、顾客通道取顾客库内邮箱。
- settle 响应 order_no 回填：与落库 customer_order.order_no 一致
  （修复此前写死 None）。
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def http_env(monkeypatch, tmp_path):
    """真实 DB 的 TestClient + 各类操作员主体 + 令牌工厂 + 种子助手。"""
    from obase.persistence.pool import PgPool

    from app.deps import get_settings

    assert TEST_DSN is not None
    pool = await PgPool.create(name="hemall_pendauth_test", dsn=TEST_DSN, min_size=1, max_size=5)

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
    tag = uuid.uuid4().hex[:8]
    merchant_id = str(uuid.uuid4())
    stafflink_id = str(uuid.uuid4())
    suspended_id = str(uuid.uuid4())
    plain_id = str(uuid.uuid4())
    merchant_email = f"pendauth-merchant-{tag}@test.dev"
    stafflink_email = f"pendauth-stafflink-{tag}@test.dev"
    suspended_email = f"pendauth-suspended-{tag}@test.dev"
    plain_email = f"pendauth-plain-{tag}@test.dev"
    plain_phone = f"139{tag[:8]}"
    app_user_ids: list[str] = []

    async def _app_user(email: str, status: str) -> None:
        uid = str(uuid.uuid4())
        app_user_ids.append(uid)
        async with pool.acquire() as conn:
            await conn.execute(
                'INSERT INTO "app_user" (id, email, password_hash, name, status, deleted_at)'
                " VALUES ($1, $2, 'x', '测试员工', $3, NULL)",
                uid,
                email,
                status,
            )

    async with pool.acquire() as conn:
        for cid, email, merchant, phone in (
            (merchant_id, merchant_email, True, None),
            (stafflink_id, stafflink_email, False, None),
            (suspended_id, suspended_email, False, None),
            (plain_id, plain_email, False, plain_phone),
        ):
            await conn.execute(
                'INSERT INTO "customer" (id, email, phone, name, status, is_merchant,'
                " created_at, updated_at) VALUES ($1, $2, $3, '测试顾客', 'active', $4,"
                " NOW(), NOW())",
                cid,
                email,
                phone,
                merchant,
            )
    await _app_user(stafflink_email, "active")
    await _app_user(suspended_email, "suspended")

    async def seed_line(with_batch: bool = False) -> str:
        """种一笔称重待结算行（162g 土豆、97 分），可选配可结算批次。"""
        pid, vid = uuid.uuid4(), uuid.uuid4()
        sku = f"VEG-PA{uuid.uuid4().hex[:10]}"
        line_id = uuid.uuid4()
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO product (id, title, slug, status)"
                " VALUES ($1, '土豆', $2, 'published')",
                pid,
                f"test-{uuid.uuid4().hex[:12]}",
            )
            await conn.execute(
                "INSERT INTO product_variant (id, product_id, sku_code, pricing_mode,"
                " unit_price_cents, status, option_values)"
                " VALUES ($1, $2, $3, 'weight', 300, 'active', '{}'::jsonb)",
                vid,
                pid,
                sku,
            )
            if with_batch:
                lid, bid = uuid.uuid4(), uuid.uuid4()
                await conn.execute(
                    "INSERT INTO stock_location (id, name, region_code, host_id, address,"
                    " lat, lng, status) VALUES ($1, $2, 'cn-east', 'host-t', '测试仓',"
                    " 31.0, 121.0, 'active')",
                    lid,
                    f"loc_{uuid.uuid4().hex[:8]}",
                )
                await conn.execute(
                    "INSERT INTO inventory_batch (id, variant_id, location_id, batch_no,"
                    " video_url, cost_price_cents, retail_price_cents, stock_qty,"
                    " reserved_qty, inspection_status, status) VALUES ($1, $2, $3, $4,"
                    " 'https://video.example/b.mp4', 150, 300, 100, 0, 'passed', 'active')",
                    bid,
                    vid,
                    lid,
                    f"BATCH-{uuid.uuid4().hex[:10]}",
                )
            await conn.execute(
                "INSERT INTO scale_pending_line (id, transaction_id, plu, sku_code,"
                " variant_id, name, pricing_mode, weight_grams, unit_price_cents,"
                " price_basis_grams, amount_cents, scale_total_cents, price_match,"
                " status, created_by) VALUES ($1, $2, '2011', $3, $4, '土豆', 'weight',"
                " 162, 300, 500, 97, 97, TRUE, 'pending', 'test')",
                line_id,
                f"pa-{uuid.uuid4().hex[:16]}",
                sku,
                vid,
            )
        return str(line_id)

    import jwt as pyjwt

    settings = get_settings()

    def staff_token(role: str = "admin", email: str = "pendauth-staff@test.dev") -> str:
        return pyjwt.encode(
            {"sub": "pendauth-staff", "email": email, "role": role, "typ": "staff"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    def customer_token(cid: str, email: str) -> str:
        return pyjwt.encode(
            {"customer_id": cid, "email": email, "typ": "customer"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    with TestClient(app) as client:
        db_health = client.get("/health/ready").json()["checks"]["database"]["status"]
        if db_health != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")
        yield SimpleNamespace(
            client=client,
            pool=pool,
            staff_token=staff_token,
            customer_token=customer_token,
            seed_line=seed_line,
            merchant_id=merchant_id,
            merchant_email=merchant_email,
            stafflink_id=stafflink_id,
            stafflink_email=stafflink_email,
            suspended_id=suspended_id,
            suspended_email=suspended_email,
            plain_id=plain_id,
            plain_email=plain_email,
            plain_phone=plain_phone,
        )

    async with pool.acquire() as conn:
        await conn.execute(
            'DELETE FROM "customer" WHERE id = ANY($1)',
            [merchant_id, stafflink_id, suspended_id, plain_id],
        )
        await conn.execute('DELETE FROM "app_user" WHERE id = ANY($1)', app_user_ids)
    await pool.close()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@needs_db
class TestPendingListAuthMatrix:
    URL = "/admin/scale/pending-lines"

    def test_staff_allowed(self, http_env):
        r = http_env.client.get(self.URL, headers=_auth(http_env.staff_token()))
        assert r.status_code == 200
        assert "lines" in r.json()

    def test_merchant_customer_allowed(self, http_env):
        r = http_env.client.get(
            self.URL,
            headers=_auth(http_env.customer_token(http_env.merchant_id, http_env.merchant_email)),
        )
        assert r.status_code == 200

    def test_staff_linked_customer_allowed(self, http_env):
        r = http_env.client.get(
            self.URL,
            headers=_auth(http_env.customer_token(http_env.stafflink_id, http_env.stafflink_email)),
        )
        assert r.status_code == 200

    def test_suspended_app_user_customer_forbidden(self, http_env):
        r = http_env.client.get(
            self.URL,
            headers=_auth(http_env.customer_token(http_env.suspended_id, http_env.suspended_email)),
        )
        assert r.status_code == 403

    def test_plain_customer_forbidden(self, http_env):
        r = http_env.client.get(
            self.URL,
            headers=_auth(http_env.customer_token(http_env.plain_id, http_env.plain_email)),
        )
        assert r.status_code == 403

    def test_staff_wrong_role_forbidden(self, http_env):
        r = http_env.client.get(self.URL, headers=_auth(http_env.staff_token(role="clerk")))
        assert r.status_code == 403

    def test_anonymous_unauthorized(self, http_env):
        r = http_env.client.get(self.URL)
        assert r.status_code == 401


@needs_db
class TestMemberByPhoneAuth:
    def _get(self, http_env, headers=None):
        return http_env.client.get(
            "/admin/scale/member-by-phone",
            params={"phone": http_env.plain_phone},
            headers=headers or {},
        )

    def test_staff_allowed_and_finds_member(self, http_env):
        r = self._get(http_env, _auth(http_env.staff_token()))
        assert r.status_code == 200
        body = r.json()
        assert body["found"] is True
        assert body["customer_id"] == http_env.plain_id

    def test_merchant_customer_allowed(self, http_env):
        r = self._get(
            http_env,
            _auth(http_env.customer_token(http_env.merchant_id, http_env.merchant_email)),
        )
        assert r.status_code == 200
        assert r.json()["found"] is True

    def test_plain_customer_forbidden(self, http_env):
        r = self._get(
            http_env,
            _auth(http_env.customer_token(http_env.plain_id, http_env.plain_email)),
        )
        assert r.status_code == 403

    def test_anonymous_unauthorized(self, http_env):
        r = self._get(http_env)
        assert r.status_code == 401


@needs_db
class TestVoidAuth:
    async def _status(self, http_env, line_id: str) -> str:
        async with http_env.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT status FROM scale_pending_line WHERE id = $1", uuid.UUID(line_id)
            )

    async def test_merchant_can_void(self, http_env):
        line_id = await http_env.seed_line()
        r = http_env.client.post(
            f"/admin/scale/pending-lines/{line_id}/void",
            json={},
            headers=_auth(http_env.customer_token(http_env.merchant_id, http_env.merchant_email)),
        )
        assert r.status_code == 200
        assert await self._status(http_env, line_id) == "void"

    async def test_plain_customer_cannot_void(self, http_env):
        line_id = await http_env.seed_line()
        r = http_env.client.post(
            f"/admin/scale/pending-lines/{line_id}/void",
            json={},
            headers=_auth(http_env.customer_token(http_env.plain_id, http_env.plain_email)),
        )
        assert r.status_code == 403
        assert await self._status(http_env, line_id) == "pending"

    async def test_anonymous_cannot_void(self, http_env):
        line_id = await http_env.seed_line()
        r = http_env.client.post(f"/admin/scale/pending-lines/{line_id}/void", json={})
        assert r.status_code == 401
        assert await self._status(http_env, line_id) == "pending"


@needs_db
class TestSettleAuthAndOrderNo:
    URL = "/admin/scale/pending-lines/settle"

    async def _cashier_and_order_no(self, http_env, ticket_id: str, order_id: str):
        async with http_env.pool.acquire() as conn:
            cashier = await conn.fetchval(
                "SELECT cashier_id FROM counter_settlement WHERE ticket_id = $1",
                uuid.UUID(ticket_id),
            )
            order_no = await conn.fetchval(
                'SELECT order_no FROM "customer_order" WHERE id = $1', uuid.UUID(order_id)
            )
        return cashier, order_no

    async def test_merchant_settles_and_cashier_is_merchant_email(self, http_env):
        line_id = await http_env.seed_line(with_batch=True)
        r = http_env.client.post(
            self.URL,
            json={"line_ids": [line_id], "cash_received_cents": 10000, "payment_method": "cash"},
            headers=_auth(http_env.customer_token(http_env.merchant_id, http_env.merchant_email)),
        )
        assert r.status_code == 200, r.text
        body = r.json()
        # order_no 回填：非空且与落库订单一致（修复此前写死 None）
        assert body["order_no"]
        cashier, stored_order_no = await self._cashier_and_order_no(
            http_env, body["ticket_id"], body["order_id"]
        )
        assert body["order_no"] == stored_order_no
        # 顾客通道操作员标识 = 顾客库内邮箱
        assert cashier == http_env.merchant_email

    async def test_staff_settles_and_cashier_is_staff_email(self, http_env):
        line_id = await http_env.seed_line(with_batch=True)
        r = http_env.client.post(
            self.URL,
            json={"line_ids": [line_id], "cash_received_cents": 10000, "payment_method": "cash"},
            headers=_auth(http_env.staff_token(email="pendauth-cashier@test.dev")),
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["order_no"]
        cashier, stored_order_no = await self._cashier_and_order_no(
            http_env, body["ticket_id"], body["order_id"]
        )
        assert body["order_no"] == stored_order_no
        assert cashier == "pendauth-cashier@test.dev"

    async def test_plain_customer_cannot_settle(self, http_env):
        line_id = await http_env.seed_line(with_batch=True)
        r = http_env.client.post(
            self.URL,
            json={"line_ids": [line_id], "cash_received_cents": 10000, "payment_method": "cash"},
            headers=_auth(http_env.customer_token(http_env.plain_id, http_env.plain_email)),
        )
        assert r.status_code == 403

    def test_anonymous_cannot_settle(self, http_env):
        r = http_env.client.post(
            self.URL,
            json={"line_ids": [str(uuid.uuid4())], "cash_received_cents": 10000},
        )
        assert r.status_code == 401

    def test_staff_wrong_role_cannot_settle(self, http_env):
        r = http_env.client.post(
            self.URL,
            json={"line_ids": [str(uuid.uuid4())], "cash_received_cents": 10000},
            headers=_auth(http_env.staff_token(role="clerk")),
        )
        assert r.status_code == 403
