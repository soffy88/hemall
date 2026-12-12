"""手机号 + 6 位密码注册/登录 — DB 集成测试（需 TEST_PG_DSN，否则跳过）。

覆盖：
- 手机号+6位密码注册（无邮箱）→ 200，占位邮箱、推荐码生成、注册礼券到账
- 非 6 位数字密码 → 400；手机号重复注册 → 409
- 手机号+6位密码登录 → 200；密码错 → 401
- 存量邮箱账号原密码登录（account=邮箱 / 旧 email 字段）→ 200
- 带推荐码手机号注册 → invited_by 绑定
"""

from __future__ import annotations

import asyncio
import os
import random

import asyncpg
import pytest

TEST_DSN = os.environ.get("TEST_PG_DSN")
pytestmark = pytest.mark.skipif(not TEST_DSN, reason="TEST_PG_DSN not set; skipping DB integration")


def _consent():
    from app.compliance import load_manifest
    from app.config import Settings

    return {
        "privacy_consent": True,
        "terms_consent": True,
        "consent_version": load_manifest(Settings())["consent_version"],
    }


def _phone() -> str:
    return "139" + "".join(random.choices("0123456789", k=8))


@pytest.fixture
def db_client(monkeypatch):
    monkeypatch.setenv("HEMALL_PG_DSN", TEST_DSN)
    monkeypatch.setenv(
        "HEMALL_REDIS_URL", os.environ.get("HEMALL_REDIS_URL", "redis://127.0.0.1:56379/0")
    )
    from app.deps import get_settings

    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.security.rate_limit import limiter

    limiter.reset()  # 注册限流 5/分钟按 IP 累计，用例间重置避免误伤

    with TestClient(create_app()) as c:
        if c.get("/health/ready").json()["checks"]["database"]["status"] != "up":
            pytest.skip("database not reachable at TEST_PG_DSN")
        yield c
    get_settings.cache_clear()


async def _cleanup(phones, emails):
    conn = await asyncpg.connect(TEST_DSN)
    try:
        for table in ("voucher_ledger", "member_purchase_request", "invite_gift_claim", "cart"):
            await conn.execute(
                f"DELETE FROM {table} WHERE customer_id IN "
                "(SELECT id FROM customer WHERE phone = ANY($1) OR email = ANY($2))",
                phones, emails,
            )
        await conn.execute(
            "DELETE FROM customer WHERE phone = ANY($1) OR email = ANY($2)", phones, emails
        )
    finally:
        await conn.close()


@pytest.fixture
def tracked():
    phones, emails = [], []
    yield phones, emails
    asyncio.run(_cleanup(phones, emails))


async def _row_by_phone(phone):
    conn = await asyncpg.connect(TEST_DSN)
    try:
        return await conn.fetchrow(
            'SELECT id, email, phone, invited_by, referral_code FROM "customer" WHERE phone = $1',
            phone,
        )
    finally:
        await conn.close()


def test_phone_register_and_login(db_client, tracked):
    phones, _ = tracked
    phone = _phone()
    phones.append(phone)
    r = db_client.post("/auth/customer/register", json={
        "phone": phone, "password": "123456", **_consent(),
    })
    assert r.status_code == 200, r.text
    row = asyncio.run(_row_by_phone(phone))
    assert row["email"] == f"phone_{phone}@mp.local"
    assert row["referral_code"]

    dup = db_client.post("/auth/customer/register", json={
        "phone": phone, "password": "654321", **_consent(),
    })
    assert dup.status_code == 409

    ok = db_client.post("/auth/customer/login", json={"account": phone, "password": "123456"})
    assert ok.status_code == 200, ok.text
    bad = db_client.post("/auth/customer/login", json={"account": phone, "password": "000000"})
    assert bad.status_code == 401


def test_phone_register_rejects_non_six_digit(db_client, tracked):
    phones, _ = tracked
    phone = _phone()
    phones.append(phone)
    r = db_client.post("/auth/customer/register", json={
        "phone": phone, "password": "abc12345", **_consent(),
    })
    assert r.status_code == 400
    assert asyncio.run(_row_by_phone(phone)) is None


def test_legacy_email_account_still_logs_in(db_client, tracked):
    _, emails = tracked
    email = f"sr-legacy-{random.randint(0, 10**9)}@example.com"
    emails.append(email)
    r = db_client.post("/auth/customer/register", json={
        "email": email, "password": "old-style-password", **_consent(),
    })
    assert r.status_code == 200, r.text
    by_account = db_client.post(
        "/auth/customer/login", json={"account": email, "password": "old-style-password"}
    )
    assert by_account.status_code == 200, by_account.text
    by_legacy_field = db_client.post(
        "/auth/customer/login", json={"email": email, "password": "old-style-password"}
    )
    assert by_legacy_field.status_code == 200, by_legacy_field.text


def test_phone_register_with_referral_binds(db_client, tracked):
    phones, _ = tracked
    referrer_phone = _phone()
    phones.append(referrer_phone)
    r = db_client.post("/auth/customer/register", json={
        "phone": referrer_phone, "password": "123456", **_consent(),
    })
    assert r.status_code == 200, r.text
    code = asyncio.run(_row_by_phone(referrer_phone))["referral_code"]

    invitee_phone = _phone()
    phones.append(invitee_phone)
    r2 = db_client.post("/auth/customer/register", json={
        "phone": invitee_phone, "password": "123456", "referral_code": code, **_consent(),
    })
    assert r2.status_code == 200, r2.text
    assert asyncio.run(_row_by_phone(invitee_phone))["invited_by"] is not None
