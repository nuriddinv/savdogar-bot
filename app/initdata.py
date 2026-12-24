"""Проверка подписи Telegram WebApp initData."""
from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import parse_qsl

MAX_AGE = 24 * 3600
MAX_SKEW = 300


def verify(init_data: str, token: str, now: float) -> dict:
    """-> user dict. ValueError('unauthorized'|'expired')."""
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError
        received = data.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), received.encode()):
            raise ValueError
        auth_date = int(data["auth_date"])
        user = json.loads(data["user"])
        if type(user["id"]) is not int:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("unauthorized") from None
    if now - auth_date > MAX_AGE or auth_date - now > MAX_SKEW:
        raise ValueError("expired")
    return user
