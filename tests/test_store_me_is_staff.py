"""GET /store/customers/me 的 is_staff 回归测试。

背景：/store 工作台（web/src/app/store/layout.tsx）靠 customerMe().is_staff
放行店员，但 get_my_profile 原先直接返回 queries.get_customer() 的结果，
该查询从不带 is_staff 字段，于是所有人（含店主）都被挡「权限不足」。
修复后 /me 须按 customer_is_staff 的口径（同邮箱、未删除、status='active'
的 app_user）返回 is_staff。本文件覆盖该判定四种情形。
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")

needs_db = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set")


@pytest.fixture
async def me_env(monkeypatch, tmp_path):
    """真实 DB 的 TestClient，可切换顾客主体；按邮箱种子 customer/app_user。"""
    from obase.persistence.pool import PgPool

    from app.deps import get_current_customer, get_settings

    assert TEST_DSN is not None
    pool = await PgPool.create(name="hemall_me_is_staff_test", dsn=TEST_DSN, min_size=1, max_size=5)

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
    # key -> (customer_id, email)
    customers: dict[str, tuple[str, str]] = {}
    app_user_ids: list[str] = []

    async def _customer(key: str) -> tuple[str, str]:
        cid = str(uuid.uuid4())
        email = f"me-{key}-{tag}@test.dev"
        async with pool.acquire() as conn:
            await conn.execute(
                'INSERT INTO "customer" (id, email, status, is_merchant, created_at, updated_at)'
                " VALUES ($1, $2, 'active', false, NOW(), NOW())",
                cid,
                email,
            )
        customers[key] = (cid, email)
        return cid, email

    async def _app_user(email: str, *, status: str = "active", deleted: bool = False) -> str:
        uid = str(uuid.uuid4())
        async with pool.acquire() as conn:
            await conn.execute(
                'INSERT INTO "app_user" (id, email, password_hash, name, status, deleted_at)'
                " VALUES ($1, $2, 'not-a-real-hash', 'Me Staff', $3, $4)",
                uid,
                email,
                status,
                None,
            )
            if deleted:
                await conn.execute('UPDATE "app_user" SET deleted_at = NOW() WHERE id = $1', uid)
        app_user_ids.append(uid)
        return uid

    _, staff_email = await _customer("staff")
    await _app_user(staff_email)
    await _customer("plain")
    _, suspended_email = await _customer("suspended")
    await _app_user(suspended_email, status="suspended")
    _, deleted_email = await _customer("deleted")
    await _app_user(deleted_email, deleted=True)

    with TestClient(app) as c:
        db_health = c.get("/health/ready").json()["checks"]["database"]["status"]
        if db_health != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")

        def _as(cid: str) -> None:
            app.dependency_overrides[get_current_customer] = lambda: {
                "customer_id": cid,
                "email": "test@test.dev",
            }

        yield SimpleNamespace(
            client=c,
            as_principal=_as,
            ids={key: cid for key, (cid, _email) in customers.items()},
        )

    app.dependency_overrides.clear()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM "app_user" WHERE id = ANY($1)', app_user_ids)
        await conn.execute(
            'DELETE FROM "customer" WHERE id = ANY($1)',
            [cid for cid, _email in customers.values()],
        )
    await pool.close()


@needs_db
class TestMeIsStaff:
    def test_active_app_user_same_email_is_staff(self, me_env):
        me_env.as_principal(me_env.ids["staff"])
        r = me_env.client.get("/store/customers/me")
        assert r.status_code == 200, r.text
        assert r.json()["is_staff"] is True

    def test_no_app_user_is_not_staff(self, me_env):
        me_env.as_principal(me_env.ids["plain"])
        r = me_env.client.get("/store/customers/me")
        assert r.status_code == 200, r.text
        assert r.json()["is_staff"] is False

    def test_suspended_app_user_is_not_staff(self, me_env):
        me_env.as_principal(me_env.ids["suspended"])
        r = me_env.client.get("/store/customers/me")
        assert r.status_code == 200, r.text
        assert r.json()["is_staff"] is False

    def test_deleted_app_user_is_not_staff(self, me_env):
        me_env.as_principal(me_env.ids["deleted"])
        r = me_env.client.get("/store/customers/me")
        assert r.status_code == 200, r.text
        assert r.json()["is_staff"] is False
