"""工作台 /store/pos 与 /store/pick-weigh 接口双通道鉴权测试（fix/store-workbench-auth）。

背景：门店工作台两页用顾客会话登录，但其数据接口（app/scale_router.py
的 devices 列表、parse、recognize、recognize-pick、search-product、
settle、pick-orders、record-pick-weight、skip-pick-line）原先只认员工
令牌，页面能打开、数据全灭。PR #68 已把待结算池接口改到共用双通道
鉴权 product_photo.require_staff_or_merchant，本次把同一依赖补到上述
接口。本文件覆盖鉴权矩阵：

- 员工令牌（admin/support/staff）放行；错角色 403。
- 商家顾客令牌（is_merchant）放行；同邮箱 active app_user 的顾客
  令牌（is_staff）放行；app_user 被停用的顾客 403。
- 普通顾客 403；无令牌 401。
- 保持员工专属的接口（设备 CRUD、parse-label、vision 管理）顾客
  令牌仍被拒（require_staff_role 既有语义：类型不符 401、员工错
  角色 403），证明改动面没有外溢。
"""

from __future__ import annotations

import base64
import os
import uuid
from types import SimpleNamespace

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")

# 1x1 透明 PNG（PIL 可 verify 通过）
_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
async def http_env(monkeypatch, tmp_path):
    """真实 DB 的 TestClient + 各类操作员主体 + 令牌工厂（同 #68 口径）。"""
    from obase.persistence.pool import PgPool

    from app.deps import get_settings

    assert TEST_DSN is not None
    pool = await PgPool.create(name="hemall_wbauth_test", dsn=TEST_DSN, min_size=1, max_size=5)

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
    merchant_email = f"wbauth-merchant-{tag}@test.dev"
    stafflink_email = f"wbauth-stafflink-{tag}@test.dev"
    suspended_email = f"wbauth-suspended-{tag}@test.dev"
    plain_email = f"wbauth-plain-{tag}@test.dev"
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
        for cid, email, merchant in (
            (merchant_id, merchant_email, True),
            (stafflink_id, stafflink_email, False),
            (suspended_id, suspended_email, False),
            (plain_id, plain_email, False),
        ):
            await conn.execute(
                'INSERT INTO "customer" (id, email, phone, name, status, is_merchant,'
                " created_at, updated_at) VALUES ($1, $2, NULL, '测试顾客', 'active', $3,"
                " NOW(), NOW())",
                cid,
                email,
                merchant,
            )
    await _app_user(stafflink_email, "active")
    await _app_user(suspended_email, "suspended")

    import jwt as pyjwt

    settings = get_settings()

    def staff_token(role: str = "admin", email: str = "wbauth-staff@test.dev") -> str:
        return pyjwt.encode(
            {"sub": "wbauth-staff", "email": email, "role": role, "typ": "staff"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    def customer_token(cid: str, email: str) -> str:
        return pyjwt.encode(
            {"customer_id": cid, "email": email, "typ": "customer"},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )

    with TestClient(app, raise_server_exceptions=False) as client:
        db_health = client.get("/health/ready").json()["checks"]["database"]["status"]
        if db_health != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")
        yield SimpleNamespace(
            client=client,
            pool=pool,
            staff_token=staff_token,
            customer_token=customer_token,
            merchant_id=merchant_id,
            merchant_email=merchant_email,
            stafflink_id=stafflink_id,
            stafflink_email=stafflink_email,
            suspended_id=suspended_id,
            suspended_email=suspended_email,
            plain_id=plain_id,
            plain_email=plain_email,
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


def _merchant(env) -> dict:
    return _auth(env.customer_token(env.merchant_id, env.merchant_email))


def _stafflink(env) -> dict:
    return _auth(env.customer_token(env.stafflink_id, env.stafflink_email))


def _plain(env) -> dict:
    return _auth(env.customer_token(env.plain_id, env.plain_email))


@needs_db
class TestListDevicesAuthMatrix:
    """读类代表端点：GET /admin/scale/devices 全矩阵。"""

    URL = "/admin/scale/devices"

    def test_staff_allowed(self, http_env):
        r = http_env.client.get(self.URL, headers=_auth(http_env.staff_token()))
        assert r.status_code == 200

    def test_merchant_customer_allowed(self, http_env):
        r = http_env.client.get(self.URL, headers=_merchant(http_env))
        assert r.status_code == 200

    def test_staff_linked_customer_allowed(self, http_env):
        r = http_env.client.get(self.URL, headers=_stafflink(http_env))
        assert r.status_code == 200

    def test_suspended_app_user_customer_forbidden(self, http_env):
        r = http_env.client.get(
            self.URL,
            headers=_auth(http_env.customer_token(http_env.suspended_id, http_env.suspended_email)),
        )
        assert r.status_code == 403

    def test_plain_customer_forbidden(self, http_env):
        r = http_env.client.get(self.URL, headers=_plain(http_env))
        assert r.status_code == 403

    def test_staff_wrong_role_forbidden(self, http_env):
        r = http_env.client.get(self.URL, headers=_auth(http_env.staff_token(role="viewer")))
        assert r.status_code == 403

    def test_anonymous_unauthorized(self, http_env):
        r = http_env.client.get(self.URL)
        assert r.status_code == 401


@needs_db
class TestPosReadEndpointsAuth:
    """POS 页其余读/解析端点：pick-orders、search-product、parse。"""

    def test_pick_orders_staff_and_merchant_allowed(self, http_env):
        url = "/admin/scale/pick-orders"
        # 注：本端点的业务 SQL 引用 customer_order.deleted_at，该列由生产
        # 迁移补齐、不在测试 bootstrap schema 内，fresh 测试库上鉴权通过后
        # 会 500（与鉴权无关、基线员工令牌同样如此）。故放行断言只验
        # 「过鉴权」（非 401/403），拒绝断言仍验精确码。
        for headers in (_auth(http_env.staff_token()), _merchant(http_env), _stafflink(http_env)):
            assert http_env.client.get(url, headers=headers).status_code not in (401, 403)
        assert http_env.client.get(url, headers=_plain(http_env)).status_code == 403
        assert http_env.client.get(url).status_code == 401

    def test_search_product_staff_and_merchant_allowed(self, http_env):
        url = "/admin/scale/search-product?q=土豆"
        assert http_env.client.get(url, headers=_auth(http_env.staff_token())).status_code == 200
        assert http_env.client.get(url, headers=_merchant(http_env)).status_code == 200
        assert http_env.client.get(url, headers=_stafflink(http_env)).status_code == 200
        assert http_env.client.get(url, headers=_plain(http_env)).status_code == 403
        assert http_env.client.get(url).status_code == 401

    def test_parse_staff_and_merchant_allowed(self, http_env):
        url = "/admin/scale/parse"
        body = {"line": "ST,+   1.234 kg", "device_id": "dev-test"}
        r = http_env.client.post(url, json=body, headers=_auth(http_env.staff_token()))
        assert r.status_code == 200
        assert http_env.client.post(url, json=body, headers=_merchant(http_env)).status_code == 200
        assert http_env.client.post(url, json=body, headers=_plain(http_env)).status_code == 403
        assert http_env.client.post(url, json=body).status_code == 401


@needs_db
class TestRecognizeAuth:
    """识别端点（桥以员工令牌调用、POS/拣货页以顾客会话调用）。"""

    def _post(self, env, url: str, headers: dict | None, extra: dict | None = None):
        data = {"weight_grams": "100"}
        if extra:
            data.update(extra)
        return env.client.post(
            url,
            files={"file": ("frame.png", _PNG_1PX, "image/png")},
            data=data,
            headers=headers or {},
        )

    def test_recognize_matrix(self, http_env):
        url = "/admin/scale/recognize"
        # 注：测试 venv 未装 onnxruntime，识别器构造在鉴权之后抛
        # RuntimeError → 500（生产装有 onnxruntime、返回 200 + 空候选）。
        # 故放行断言只验「过鉴权」（非 401/403），拒绝断言仍验精确码。
        r = self._post(http_env, url, _auth(http_env.staff_token()))
        assert r.status_code not in (401, 403)
        assert self._post(http_env, url, _merchant(http_env)).status_code not in (401, 403)
        assert self._post(http_env, url, _plain(http_env)).status_code == 403
        assert self._post(http_env, url, None).status_code == 401

    def test_recognize_pick_matrix(self, http_env):
        url = "/admin/scale/recognize-pick"
        extra = {"expected_variant_id": str(uuid.uuid4())}
        r = self._post(http_env, url, _auth(http_env.staff_token()), extra)
        assert r.status_code not in (401, 403)
        assert self._post(http_env, url, _merchant(http_env), extra).status_code not in (401, 403)
        assert self._post(http_env, url, _plain(http_env), extra).status_code == 403
        assert self._post(http_env, url, None, extra).status_code == 401


@needs_db
class TestSettleAuthGate:
    """POS 结算：空单在鉴权之后才报 400，以此区分鉴权是否放行。"""

    URL = "/admin/scale/settle"
    BODY = {"lines": []}

    def test_allowed_principals_pass_auth(self, http_env):
        r = http_env.client.post(self.URL, json=self.BODY, headers=_auth(http_env.staff_token()))
        assert r.status_code == 400
        r = http_env.client.post(self.URL, json=self.BODY, headers=_merchant(http_env))
        assert r.status_code == 400
        r = http_env.client.post(self.URL, json=self.BODY, headers=_stafflink(http_env))
        assert r.status_code == 400

    def test_forbidden_principals(self, http_env):
        r = http_env.client.post(self.URL, json=self.BODY, headers=_plain(http_env))
        assert r.status_code == 403
        viewer = _auth(http_env.staff_token(role="viewer"))
        r = http_env.client.post(self.URL, json=self.BODY, headers=viewer)
        assert r.status_code == 403
        assert http_env.client.post(self.URL, json=self.BODY).status_code == 401


@needs_db
class TestPickWriteAuth:
    """拣货写端点：record-pick-weight（不存在的行 → 鉴权后 404）、skip-pick-line（→ 200）。"""

    def test_record_pick_weight_matrix(self, http_env):
        url = "/admin/scale/record-pick-weight"
        body = {
            "order_id": str(uuid.uuid4()),
            "line_id": str(uuid.uuid4()),
            "weight_grams": 100,
            "confirmed_variant_id": str(uuid.uuid4()),
        }
        r = http_env.client.post(url, json=body, headers=_auth(http_env.staff_token()))
        assert r.status_code == 404
        assert http_env.client.post(url, json=body, headers=_merchant(http_env)).status_code == 404
        assert http_env.client.post(url, json=body, headers=_plain(http_env)).status_code == 403
        assert http_env.client.post(url, json=body).status_code == 401

    def test_skip_pick_line_matrix(self, http_env):
        url = "/admin/scale/skip-pick-line"
        body = {
            "order_id": str(uuid.uuid4()),
            "line_id": str(uuid.uuid4()),
            "reason": "测试跳过",
        }
        # 注：本端点写 order_line_item.note，该列由生产迁移补齐、不在
        # 测试 bootstrap schema 内，fresh 测试库上鉴权通过后会 500
        # （与鉴权无关、基线员工令牌同样如此）。放行断言只验「过鉴权」。
        for headers in (_auth(http_env.staff_token()), _merchant(http_env), _stafflink(http_env)):
            r = http_env.client.post(url, json=body, headers=headers)
            assert r.status_code not in (401, 403)
        assert http_env.client.post(url, json=body, headers=_plain(http_env)).status_code == 403
        assert http_env.client.post(url, json=body).status_code == 401


@needs_db
class TestKeptStaffOnly:
    """保持员工专属的接口：顾客令牌进不来（改动面不外溢）。

    注：require_staff_role 对顾客类型令牌的既有语义是 401（令牌类型
    不符，get_current_user 直接拒绝），对角色不够的员工令牌才是 403；
    本次改动不触碰这些端点，两种拒绝码都证明商家顾客用不了。
    """

    def test_device_create_merchant_forbidden(self, http_env):
        r = http_env.client.post(
            "/admin/scale/devices",
            json={"name": "测试秤", "port_path": "/dev/ttyTEST0"},
            headers=_merchant(http_env),
        )
        assert r.status_code == 401

    def test_device_delete_merchant_forbidden(self, http_env):
        r = http_env.client.delete(
            f"/admin/scale/devices/{uuid.uuid4()}",
            headers=_merchant(http_env),
        )
        assert r.status_code == 401

    def test_parse_label_merchant_forbidden(self, http_env):
        r = http_env.client.post(
            "/admin/scale/parse-label",
            json={"barcode": "20000010009700162"},
            headers=_merchant(http_env),
        )
        assert r.status_code == 401

    def test_vision_rebuild_merchant_forbidden(self, http_env):
        r = http_env.client.post(
            "/admin/scale/vision/rebuild-index",
            headers=_merchant(http_env),
        )
        assert r.status_code == 401

    def test_vision_rebuild_wrong_role_staff_forbidden(self, http_env):
        r = http_env.client.post(
            "/admin/scale/vision/rebuild-index",
            headers=_auth(http_env.staff_token(role="viewer")),
        )
        assert r.status_code == 403

    def test_kept_endpoints_anonymous_unauthorized(self, http_env):
        assert http_env.client.post("/admin/scale/vision/rebuild-index").status_code == 401
        assert http_env.client.delete(f"/admin/scale/devices/{uuid.uuid4()}").status_code == 401

