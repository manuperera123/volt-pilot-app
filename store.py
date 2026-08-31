"""SQLite persistence with tenant predicates mandatory on every owned read."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TenantStore:
    OWNED_TABLES = {"projects", "simulations", "reports", "ai_usage", "sms_usage", "simulation_attempts", "repair_attempts", "subscriptions"}

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        self.migrate()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.database_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def migrate(self) -> None:
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS tenants (id TEXT PRIMARY KEY, name TEXT NOT NULL, plan TEXT NOT NULL DEFAULT 'STARTER', status TEXT NOT NULL DEFAULT 'ACTIVE', created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, storage_path TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS simulations (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, simulation_id TEXT NOT NULL, storage_path TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ai_usage (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, simulation_id TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER, estimated_cost REAL, status TEXT NOT NULL, error_code TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sms_usage (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, simulation_id TEXT NOT NULL, destination_e164 TEXT NOT NULL, message_type TEXT NOT NULL, twilio_sid TEXT, estimated_cost REAL, status TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, simulation_id TEXT, event TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, is_verified INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS profiles (id TEXT PRIMARY KEY, first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '', email TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS subscriptions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, stripe_customer_id TEXT, stripe_subscription_id TEXT UNIQUE, plan TEXT NOT NULL, status TEXT NOT NULL, price_usd INTEGER NOT NULL, billing_period TEXT NOT NULL DEFAULT 'month', current_period_start TEXT, current_period_end TEXT, cancel_at_period_end INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS simulation_attempts (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, simulation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, duration_seconds REAL, pscad_version TEXT, exit_code INTEGER, logs TEXT NOT NULL DEFAULT '{}', errors TEXT NOT NULL DEFAULT '[]', warnings TEXT NOT NULL DEFAULT '[]');
            CREATE TABLE IF NOT EXISTS repair_attempts (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, simulation_id TEXT NOT NULL, attempt_number INTEGER NOT NULL, fix_id TEXT NOT NULL, parameter TEXT NOT NULL, original_value TEXT, new_value TEXT, backup_path TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, user_id TEXT, action TEXT NOT NULL, resource_type TEXT, resource_id TEXT, details TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_ai_usage_tenant_created ON ai_usage(tenant_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_sms_usage_tenant_created ON sms_usage(tenant_id, created_at);
            """)
            columns = [row[1] for row in db.execute("PRAGMA table_info(tenants)").fetchall()]
            if "status" not in columns:
                db.execute("ALTER TABLE tenants ADD COLUMN status TEXT NOT NULL DEFAULT 'ACTIVE'")
            if "stripe_customer_id" not in columns:
                db.execute("ALTER TABLE tenants ADD COLUMN stripe_customer_id TEXT")
            if "billing_email" not in columns:
                db.execute("ALTER TABLE tenants ADD COLUMN billing_email TEXT")

    def insert(self, table: str, values: dict[str, Any]) -> None:
        if table not in self.OWNED_TABLES | {"tenants", "users", "profiles", "sessions", "audit_events", "audit_logs"}:
            raise ValueError("unsupported persistence table")
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        with self.connection() as db:
            db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values()))

    def owned_one(self, table: str, tenant_id: str, resource_id: str) -> dict[str, Any] | None:
        if table not in self.OWNED_TABLES:
            raise ValueError("unsupported owned table")
        with self.connection() as db:
            row = db.execute(f"SELECT * FROM {table} WHERE id = ? AND tenant_id = ?", (resource_id, tenant_id)).fetchone()
            return dict(row) if row else None

    def count_since(self, table: str, tenant_id: str, since: str) -> int:
        if table not in self.OWNED_TABLES:
            raise ValueError("unsupported owned table")
        with self.connection() as db:
            return int(db.execute(f"SELECT COUNT(*) FROM {table} WHERE tenant_id = ? AND created_at >= ?", (tenant_id, since)).fetchone()[0])
