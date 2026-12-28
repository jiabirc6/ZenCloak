"""Pure-Python RFC 6238 TOTP generator for per-profile 2FA codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time
from urllib.parse import parse_qs, urlsplit

_BASE32_CLEAN_RE = re.compile(r"[\s\-]+")


def normalize_totp_secret(raw: str | None) -> str | None:
    """Validate and normalize a Base32 TOTP secret or otpauth://totp/... URI."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.lower().startswith("otpauth://"):
        parsed = urlsplit(text)
        qs = parse_qs(parsed.query)
        secret_list = qs.get("secret")
        if not secret_list or not secret_list[0].strip():
            raise ValueError("otpauth 链接中缺少 secret 参数")
        text = secret_list[0].strip()
    cleaned = _BASE32_CLEAN_RE.sub("", text).upper()
    if len(cleaned) < 8:
        raise ValueError("2FA 密钥长度过短，请输入有效的 Base32 密钥")
    padded = cleaned + "=" * ((8 - len(cleaned) % 8) % 8)
    try:
        decoded = base64.b32decode(padded, casefold=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("2FA 密钥不是合法的 Base32 编码") from exc
    if not decoded:
        raise ValueError("2FA 密钥无效")
    return cleaned


def generate_totp(
    secret: str,
    *,
    period: int = 30,
    digits: int = 6,
    now: float | None = None,
) -> dict[str, int | str]:
    """Generate the current RFC 6238 TOTP code and remaining validity seconds."""
    cleaned = normalize_totp_secret(secret)
    if not cleaned:
        raise ValueError("未配置 2FA 密钥")
    padded = cleaned + "=" * ((8 - len(cleaned) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    ts = time.time() if now is None else float(now)
    counter = int(ts // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = (
        ((digest[offset] & 0x7F) << 24)
        | ((digest[offset + 1] & 0xFF) << 16)
        | ((digest[offset + 2] & 0xFF) << 8)
        | (digest[offset + 3] & 0xFF)
    )
    code = str(binary % (10**digits)).zfill(digits)
    remaining = max(1, period - int(ts % period))
    return {
        "code": code,
        "remaining_seconds": remaining,
        "period": period,
    }
