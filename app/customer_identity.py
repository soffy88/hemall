"""顾客身份口径：手机号 + 6 位数字密码为主，邮箱为存量兼容。

2026-12-12 用户定：注册简化为手机号 + 6 位密码。
- 新注册（带手机号）：手机号须为 11 位大陆手机号，密码须为 6 位数字；
  email 不再必填，缺省用 phone_{手机号}@mp.local 占位（与微信
  wx_phone_{手机号}@mp.local 同理，手机号才是主身份，柜台/返券都认手机号）。
- 存量兼容：只带 email 的旧客户端注册仍放行（密码不强制 6 位）；
  登录可用手机号或邮箱，老账号原密码照常登录，不锁死存量用户。
"""

from __future__ import annotations

import re

_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_SIX_DIGIT_RE = re.compile(r"^\d{6}$")


def normalize_phone(raw: str | None) -> str | None:
    """归一化手机号：去空格/连字符/+86 前缀；合法返回 11 位，非法返回 None。"""
    if not raw:
        return None
    digits = re.sub(r"[\s\-()]", "", str(raw).strip())
    if digits.startswith("+86"):
        digits = digits[3:]
    elif digits.startswith("86") and len(digits) == 13:
        digits = digits[2:]
    return digits if _PHONE_RE.match(digits) else None


def is_six_digit_password(password: str | None) -> bool:
    return bool(password) and bool(_SIX_DIGIT_RE.match(str(password)))


def placeholder_email_for_phone(phone: str) -> str:
    return f"phone_{phone}@mp.local"


def resolve_register_identity(
    *, email: str | None, phone: str | None, password: str
) -> tuple[str, str]:
    """返回 (email, phone)。手机号注册强制 6 位数字密码；纯邮箱走存量兼容。"""
    email = (email or "").strip().lower()
    raw_phone = (phone or "").strip()
    if raw_phone:
        normalized = normalize_phone(raw_phone)
        if normalized is None:
            raise ValueError("手机号格式不正确，请填写 11 位手机号")
        if not is_six_digit_password(password):
            raise ValueError("密码须为 6 位数字")
        return email or placeholder_email_for_phone(normalized), normalized
    if email:
        if not password:
            raise ValueError("请填写密码")
        return email, ""
    raise ValueError("请填写手机号")


def resolve_login_lookup(
    *, account: str | None = None, email: str | None = None, phone: str | None = None
) -> tuple[str, str]:
    """返回 (字段, 值)：含 @ 按邮箱查，否则按手机号查。"""
    identifier = (account or "").strip() or (email or "").strip() or (phone or "").strip()
    if "@" in identifier:
        return "email", identifier.lower()
    normalized = normalize_phone(identifier)
    return "phone", normalized or identifier
