from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Optional

from fastapi import Cookie, HTTPException, Request, Response

from app.config import Settings, settings as default_settings

SESSION_COOKIE_NAME = "cloudpulse_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600


class AuthManager:
    """Optional session auth enabled only when WEB_PASSWORD is set."""

    def __init__(self, cfg: Optional[Settings] = None):
        self.cfg = cfg or default_settings
        self._signing_secret = self._derive_signing_secret()

    def _derive_signing_secret(self) -> bytes:
        base = f"{self.cfg.web_password}:{self.cfg.key_path}".encode("utf-8")
        if self.cfg.key_path.exists():
            base += self.cfg.key_path.read_bytes()
        return hashlib.sha256(base).digest()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.web_password)

    def verify_password(self, candidate: str) -> bool:
        if not self.enabled:
            return True
        return hmac.compare_digest(candidate.encode("utf-8"), self.cfg.web_password.encode("utf-8"))

    def create_session_token(self) -> str:
        exp = int(time.time()) + SESSION_TTL_SECONDS
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._signing_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def validate_session_token(self, token: Optional[str]) -> bool:
        if not self.enabled:
            return True
        if not token:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        payload = f"{exp_str}.{nonce}"
        expected = hmac.new(self._signing_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def set_session_cookie(self, response: Response) -> None:
        token = self.create_session_token()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=SESSION_TTL_SECONDS,
            path="/",
        )

    def clear_session_cookie(self, response: Response) -> None:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")

    def require_auth(
        self,
        request: Request,
        cloudpulse_session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ) -> None:
        if not self.enabled:
            return
        if self.validate_session_token(cloudpulse_session):
            return
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"X-Auth-Required": "web-password"},
        )
