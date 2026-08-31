"""Account registration and login orchestration over TenantStore."""
from __future__ import annotations

import re
from typing import Any

from .auth import AuthenticationError, LoginRateLimiter, Session, SessionManager, hash_password, verify_password
from .store import TenantStore, utc_now

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AccountService:
    def __init__(self, store: TenantStore, sessions: SessionManager) -> None:
        self.store, self.sessions, self.rate_limiter = store, sessions, LoginRateLimiter()

    def register(self, email: str, password: str, organization: str) -> Session:
        email = email.strip().lower()
        if not EMAIL.fullmatch(email) or not organization.strip():
            raise ValueError("valid email and organization are required")
        with self.store.connection() as db:
            if db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise ValueError("email is already registered")
        tenant_id = self._new_tenant(organization.strip())
        user_id = __import__("uuid").uuid4().hex
        try:
            self.store.insert("users", {"id": user_id, "tenant_id": tenant_id, "email": email,
                                       "password_hash": hash_password(password), "is_verified": 0, "created_at": utc_now()})
        except Exception as error:
            raise ValueError("account could not be created") from error
        return self.sessions.create(user_id, tenant_id)

    def login(self, email: str, password: str, client_key: str) -> Session:
        self.rate_limiter.check(client_key)
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise AuthenticationError("invalid email or password")
        return self.sessions.create(row["id"], row["tenant_id"])

    def logout(self, token: str) -> None:
        self.sessions.revoke(token)

    def _new_tenant(self, name: str) -> str:
        tenant_id = __import__("uuid").uuid4().hex
        self.store.insert("tenants", {"id": tenant_id, "name": name[:200], "plan": "STARTER", "status": "ACTIVE", "created_at": utc_now()})
        return tenant_id
