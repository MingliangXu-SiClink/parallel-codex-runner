"""Synthetic ChatGPT auth fixtures for offline unit tests."""

from __future__ import annotations

import base64
import json
import time


def fixture_auth(account: str, revision: int = 1, user: str | None = None) -> dict[str, object]:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    user = user or "user-" + account
    claims = {
        "sub": user,
        "email": account + "@example.invalid",
        "revision": revision,
        "exp": int(time.time()) + 3600,
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account,
            "chatgpt_user_id": user,
            "chatgpt_plan_type": "pro",
        },
    }
    token = part({"alg": "none"}) + "." + part(claims) + ".synthetic"
    return {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": token,
            "access_token": token,
            "refresh_token": "synthetic-" + account,
            "account_id": account,
        },
        "last_refresh": "2026-10-21T00:00:00Z",
    }
