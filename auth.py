"""Password and session primitives for an authenticated API boundary.

The HTTP framework should derive the tenant from the verified session, never
from a request body or query parameter.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import time
import uuid
from dataclasses import dataclass


class AuthenticationError(Exception):
    """Raised for invalid credentials without revealing which field failed."""


class RateLimitExceeded(AuthenticationError):
    pass


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("password must contain at least 12 characters")
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$16384$8$1${}${}".format(
        base64.urlsafe_b64encode(salt).decode(), base64.urlsafe_b64encode(digest).decode()
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_text, digest_text = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True)
class Session:
    token: str
    user_id: str
    tenant_id: str
    expires_at: float


class LoginRateLimiter:
    def __init__(self, max_attempts: int = 10, window_seconds: int = 900) -> None:
        self.max_attempts, self.window_seconds = max_attempts, window_seconds
        self._attempts: dict[str, list[float]] = {}

    def check(self, key: str) -> None:
        now = time.time()
        recent = [stamp for stamp in self._attempts.get(key, []) if now - stamp < self.window_seconds]
        if len(recent) >= self.max_attempts:
            raise RateLimitExceeded("too many authentication attempts")
        recent.append(now)
        self._attempts[key] = recent


class SessionManager:
    def __init__(self, secret_key: str, ttl_seconds: int = 8 * 60 * 60) -> None:
        if len(secret_key) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        self.secret_key, self.ttl_seconds = secret_key.encode(), ttl_seconds
        self._revoked: set[str] = set()

    def create(self, user_id: str, tenant_id: str) -> Session:
        expires_at = time.time() + self.ttl_seconds
        body = f"{user_id}|{tenant_id}|{expires_at:.6f}".encode()
        signature = hmac.new(self.secret_key, body, hashlib.sha256).digest()
        token = ".".join((base64.urlsafe_b64encode(body).decode().rstrip("="),
                          base64.urlsafe_b64encode(signature).decode().rstrip("=")))
        session = Session(token, user_id, tenant_id, expires_at)
        return session

    def resolve(self, token: str) -> Session:
        if token in self._revoked:
            raise AuthenticationError("invalid or expired session")
        try:
            encoded_body, encoded_signature = token.split(".", 1)
            body = base64.urlsafe_b64decode(encoded_body + "===")
            signature = base64.urlsafe_b64decode(encoded_signature + "===")
            expected = hmac.new(self.secret_key, body, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise AuthenticationError("invalid or expired session")
            user_id, tenant_id, expires_text = body.decode().split("|", 2)
            expires_at = float(expires_text)
            if expires_at <= time.time():
                raise AuthenticationError("invalid or expired session")
            return Session(token, user_id, tenant_id, expires_at)
        except (ValueError, UnicodeDecodeError, TypeError, binascii.Error):
            raise AuthenticationError("invalid or expired session")

    def revoke(self, token: str) -> None:
        self._revoked.add(token)


def new_user_id() -> str:
    return str(uuid.uuid4())
