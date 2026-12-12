"""手机号 + 6 位数字密码注册口径 — 纯单元测试。"""

import pytest

from app.customer_identity import (
    is_six_digit_password,
    normalize_phone,
    placeholder_email_for_phone,
    resolve_login_lookup,
    resolve_register_identity,
)


class TestNormalizePhone:
    def test_plain(self):
        assert normalize_phone("13800000000") == "13800000000"

    def test_plus86_and_spaces(self):
        assert normalize_phone("+86 138-0000-0000") == "13800000000"
        assert normalize_phone("8613800000000") == "13800000000"

    def test_invalid(self):
        assert normalize_phone("12345") is None
        assert normalize_phone("23800000000") is None
        assert normalize_phone("") is None
        assert normalize_phone(None) is None


class TestSixDigitPassword:
    def test_ok(self):
        assert is_six_digit_password("123456")
        assert is_six_digit_password("000000")

    def test_bad(self):
        assert not is_six_digit_password("12345")
        assert not is_six_digit_password("1234567")
        assert not is_six_digit_password("abcdef")
        assert not is_six_digit_password("")


class TestResolveRegisterIdentity:
    def test_phone_only_placeholder_email(self):
        email, phone = resolve_register_identity(email="", phone="13800000000", password="123456")
        assert phone == "13800000000"
        assert email == placeholder_email_for_phone("13800000000")

    def test_phone_with_email_keeps_email(self):
        email, phone = resolve_register_identity(
            email="A@Example.com", phone="13800000000", password="123456"
        )
        assert (email, phone) == ("a@example.com", "13800000000")

    def test_phone_bad_password_rejected(self):
        with pytest.raises(ValueError, match="6 位数字"):
            resolve_register_identity(email="", phone="13800000000", password="abc123")

    def test_bad_phone_rejected(self):
        with pytest.raises(ValueError, match="手机号"):
            resolve_register_identity(email="", phone="12345", password="123456")

    def test_legacy_email_only_still_works(self):
        email, phone = resolve_register_identity(
            email="old@example.com", phone="", password="any-old-pw"
        )
        assert (email, phone) == ("old@example.com", "")

    def test_nothing_rejected(self):
        with pytest.raises(ValueError):
            resolve_register_identity(email="", phone="", password="123456")


class TestResolveLoginLookup:
    def test_phone_account(self):
        assert resolve_login_lookup(account="13800000000") == ("phone", "13800000000")

    def test_email_account(self):
        assert resolve_login_lookup(account="Old@Example.com") == ("email", "old@example.com")

    def test_legacy_email_field(self):
        assert resolve_login_lookup(email="old@example.com") == ("email", "old@example.com")
