"""Supabase Auth adapter used by the HTTP API.

Passwords and sessions are owned by Supabase. This module never persists either.
"""
from __future__ import annotations

from typing import Any


class SupabaseAuthError(Exception):
    pass


class SupabaseAuth:
    def __init__(self, client: Any, admin_client: Any | None = None) -> None:
        if client is None:
            raise ValueError("SUPABASE_URL and SUPABASE_ANON_KEY are required")
        self.client, self.admin_client = client, admin_client

    def sign_up(self, email: str, password: str, first_name: str, last_name: str, site_url: str) -> Any:
        try:
            result = self.client.auth.sign_up({
                "email": email.strip().lower(),
                "password": password,
                "options": {
                    "data": {"first_name": first_name.strip(), "last_name": last_name.strip()},
                    "email_redirect_to": f"{site_url.rstrip('/')}/auth/confirm",
                },
            })
        except Exception as error:
            message = str(error)
            if "rate limit" in message.lower():
                message = "signup email rate limit exceeded; please try again later"
            elif "invalid" in message.lower() and "email" in message.lower():
                message = "please enter a valid email address"
            raise SupabaseAuthError(message) from error
        if getattr(result, "user", None) is None:
            raise SupabaseAuthError("account could not be created")
        return result

    def user_from_token(self, token: str) -> Any:
        try:
            result = self.client.auth.get_user(token)
        except Exception as error:
            raise SupabaseAuthError("invalid or expired session") from error
        user = getattr(result, "user", None)
        if user is None:
            raise SupabaseAuthError("invalid or expired session")
        return user

    def delete_user(self, user_id: str) -> None:
        if self.admin_client is None:
            raise SupabaseAuthError("account deletion is not configured")
        try:
            self.admin_client.auth.admin.delete_user(user_id)
        except Exception as error:
            raise SupabaseAuthError("account could not be deleted") from error
