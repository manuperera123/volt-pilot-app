"""Optional Supabase client factory for Volt Pilot.

This keeps Supabase support server-side only. The desktop app never receives
service-role credentials or secret tokens.
"""
from __future__ import annotations

import os
from typing import Any


def build_supabase_client(url: str | None = None, key: str | None = None) -> Any | None:
    """Create a Supabase client when the required environment variables are set."""
    url = (url or os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    if url.endswith("/rest/v1"):
        url = url[:-7]
    key = (key or os.getenv("SUPABASE_ANON_KEY") or "").strip()
    if not url or not key:
        return None
    try:
        from supabase import create_client
    except ImportError:  # pragma: no cover - dependency installed in production
        return None
    return create_client(url, key)


def build_supabase_admin_client(url: str | None = None, key: str | None = None) -> Any | None:
    """Create the server-only client used for account deletion and admin jobs."""
    return build_supabase_client(url, key or os.getenv("SUPABASE_SERVICE_ROLE_KEY"))


def supabase_status() -> dict[str, str]:
    url = (os.getenv("SUPABASE_URL") or "").strip()
    key = (os.getenv("SUPABASE_ANON_KEY") or "").strip()
    if url and key:
        return {"status": "configured", "url": url}
    return {"status": "not_configured", "url": ""}
