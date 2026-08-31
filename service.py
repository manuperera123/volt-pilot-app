"""Authorization, quotas, isolated storage, and provider usage accounting."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .plans import SubscriptionStatus, normalize_plan_name, plan_limits
from .providers import AIProvider, SMSProvider
from .settings import OwnerSettings
from .store import TenantStore, utc_now

PHONE = re.compile(r"^\+[1-9]\d{7,14}$")


class PermissionDenied(Exception): pass
class UsageLimitExceeded(Exception): pass


class SaaSService:
    def __init__(self, store: TenantStore, storage_root: str | Path, ai_provider: AIProvider | None = None,
                 sms_provider: SMSProvider | None = None, settings: OwnerSettings | None = None) -> None:
        self.store, self.storage_root, self.ai_provider, self.sms_provider = store, Path(storage_root).resolve(), ai_provider, sms_provider
        self.settings = settings or OwnerSettings.from_environment()

    def create_tenant(self, name: str, plan: str = "STARTER") -> str:
        tenant_id = str(uuid.uuid4())
        self.store.insert("tenants", {"id": tenant_id, "name": name, "plan": normalize_plan_name(plan), "status": SubscriptionStatus.ACTIVE.value, "created_at": utc_now()})
        return tenant_id

    def subscription_status(self, tenant_id: str) -> str:
        tenant = self._tenant(tenant_id)
        status = str(tenant.get("status", SubscriptionStatus.ACTIVE.value)).upper()
        return status if status in {member.value for member in SubscriptionStatus} else SubscriptionStatus.ACTIVE.value

    def validate_subscription(self, tenant_id: str) -> str:
        status = self.subscription_status(tenant_id)
        if status in {SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIAL.value}:
            return status
        raise PermissionDenied(f"subscription is {status.lower().replace('_', ' ')}")

    def usage_snapshot(self, tenant_id: str) -> dict[str, int]:
        with self.store.connection() as db:
            counts = {
                "simulations": db.execute("SELECT COUNT(*) FROM simulations WHERE tenant_id = ?", (tenant_id,)).fetchone()[0],
                "ai_diagnostics": db.execute("SELECT COUNT(*) FROM ai_usage WHERE tenant_id = ?", (tenant_id,)).fetchone()[0],
                "sms_messages": db.execute("SELECT COUNT(*) FROM sms_usage WHERE tenant_id = ?", (tenant_id,)).fetchone()[0],
                "reports": db.execute("SELECT COUNT(*) FROM reports WHERE tenant_id = ?", (tenant_id,)).fetchone()[0],
            }
        return counts

    def create_project(self, tenant_id: str, name: str) -> dict[str, str]:
        self.validate_subscription(tenant_id)
        self._tenant(tenant_id); project_id = str(uuid.uuid4()); directory = self._safe_directory(tenant_id, project_id)
        directory.mkdir(parents=True, exist_ok=False)
        record = {"id": project_id, "tenant_id": tenant_id, "name": name[:200], "storage_path": str(directory), "created_at": utc_now()}; self.store.insert("projects", record); return record

    def project(self, tenant_id: str, project_id: str) -> dict[str, Any]:
        return self._owned("projects", tenant_id, project_id)

    def create_simulation(self, tenant_id: str, project_id: str) -> str:
        self.validate_subscription(tenant_id)
        self.project(tenant_id, project_id)
        self._check_plan(tenant_id, "simulations", "simulations_per_month")
        simulation_id = str(uuid.uuid4())
        self.store.insert("simulations", {"id": simulation_id, "tenant_id": tenant_id, "project_id": project_id, "status": "QUEUED", "created_at": utc_now()})
        self.audit(tenant_id, "simulation_start", "simulation", simulation_id)
        return simulation_id

    def update_simulation_status(self, tenant_id: str, simulation_id: str, status: str) -> None:
        allowed = {"QUEUED", "RUNNING", "COMPLETED", "FAILED", "AI_ANALYZING", "FIX_PROPOSED",
                   "APPLYING_FIX", "RETRYING", "MANUAL_REVIEW"}
        if status not in allowed:
            raise ValueError("unsupported simulation status")
        self._owned("simulations", tenant_id, simulation_id)
        with self.store.connection() as db:
            db.execute("UPDATE simulations SET status = ? WHERE id = ? AND tenant_id = ?", (status, simulation_id, tenant_id))
        self.audit(tenant_id, f"simulation_{status.lower()}", "simulation", simulation_id)

    def report(self, tenant_id: str, report_id: str) -> dict[str, Any]: return self._owned("reports", tenant_id, report_id)
    def add_report(self, tenant_id: str, project_id: str, simulation_id: str, path: Path) -> str:
        self.project(tenant_id, project_id); self._owned("simulations", tenant_id, simulation_id)
        resolved = path.resolve()
        if resolved.exists():
            try:
                resolved.relative_to(self.storage_root)
            except ValueError as error:
                raise PermissionDenied("report is outside tenant storage") from error
        identifier = str(uuid.uuid4())
        self.store.insert("reports", {"id": identifier, "tenant_id": tenant_id, "project_id": project_id, "simulation_id": simulation_id, "storage_path": str(resolved), "created_at": utc_now()})
        self.audit(tenant_id, "report_generated", "report", identifier, simulation_id)
        return identifier

    def diagnose(self, tenant_id: str, simulation_id: str, context: dict[str, Any], model: str) -> dict[str, Any]:
        self.validate_subscription(tenant_id)
        self._owned("simulations", tenant_id, simulation_id); self._check_ai_limits(tenant_id, simulation_id)
        usage = {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "simulation_id": simulation_id, "provider": "anthropic", "model": model, "input_tokens": 0, "output_tokens": 0, "estimated_cost": 0.0, "status": "failed", "error_code": None, "created_at": utc_now()}
        try:
            if not self.ai_provider: raise RuntimeError("AI provider unavailable")
            diagnosis, tokens = self.ai_provider.diagnose(self._bounded_context(context)); usage.update(input_tokens=tokens.get("input", 0), output_tokens=tokens.get("output", 0), status="success")
            return diagnosis
        except Exception as error:
            usage["error_code"] = type(error).__name__; return {"status": "AI_UNAVAILABLE", "diagnosis": None}
        finally: self.store.insert("ai_usage", usage)

    def send_event_sms(self, tenant_id: str, simulation_id: str, destination: str, message_type: str, body: str) -> dict[str, str]:
        self.validate_subscription(tenant_id)
        self._owned("simulations", tenant_id, simulation_id)
        if message_type not in {"simulation_completed", "simulation_failed", "repair_completed", "manual_review", "report_generated"}: raise PermissionDenied("SMS event type is not allowed")
        if not PHONE.fullmatch(destination): raise ValueError("destination must be E.164")
        self._check_plan(tenant_id, "sms_usage", "sms_per_month")
        day = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        if self.store.count_since("sms_usage", tenant_id, day) >= self.settings.max_sms_per_day:
            raise UsageLimitExceeded("SMS requests per day")
        record = {"id": str(uuid.uuid4()), "tenant_id": tenant_id, "simulation_id": simulation_id, "destination_e164": destination, "message_type": message_type, "twilio_sid": None, "estimated_cost": 0.0, "status": "failed", "created_at": utc_now()}
        try:
            if not self.sms_provider: raise RuntimeError("SMS provider unavailable")
            record.update(twilio_sid=self.sms_provider.send(destination, body[:1600]), status="sent")
        except Exception as error: record["status"] = "failed"
        finally: self.store.insert("sms_usage", record)
        return {"status": record["status"]}

    def audit(self, tenant_id: str, action: str, resource_type: str | None = None,
              resource_id: str | None = None, simulation_id: str | None = None,
              details: dict[str, Any] | None = None) -> None:
        payload = json.dumps(details or {}, separators=(",", ":"))
        self.store.insert("audit_logs", {"tenant_id": tenant_id, "user_id": None, "action": action,
                                         "resource_type": resource_type, "resource_id": resource_id,
                                         "details": payload, "created_at": utc_now()})
        if simulation_id:
            self.store.insert("audit_events", {"tenant_id": tenant_id, "simulation_id": simulation_id,
                                               "event": action, "details": payload, "created_at": utc_now()})

    def _tenant(self, tenant_id: str) -> dict[str, Any]:
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)).fetchone()
        if not row: raise PermissionDenied("tenant not found")
        return dict(row)
    def _owned(self, table: str, tenant_id: str, resource_id: str) -> dict[str, Any]:
        record = self.store.owned_one(table, tenant_id, resource_id)
        if not record: raise PermissionDenied("resource is not owned by tenant")
        return record
    def _safe_directory(self, tenant_id: str, project_id: str) -> Path:
        path = self.storage_root / "tenants" / tenant_id / "projects" / project_id
        path.resolve().relative_to(self.storage_root); return path
    def _check_plan(self, tenant_id: str, table: str, limit_name: str) -> None:
        tenant = self._tenant(tenant_id); limit = getattr(plan_limits(tenant["plan"]), limit_name)
        month = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
        if self.store.count_since(table, tenant_id, month) >= limit: raise UsageLimitExceeded(limit_name)
    def _check_ai_limits(self, tenant_id: str, simulation_id: str) -> None:
        self._check_plan(tenant_id, "ai_usage", "ai_requests_per_month")
        now = datetime.now(timezone.utc); hour = (now - timedelta(hours=1)).isoformat(); day = (now - timedelta(days=1)).isoformat()
        if self.store.count_since("ai_usage", tenant_id, hour) >= self.settings.max_ai_requests_per_hour or self.store.count_since("ai_usage", tenant_id, day) >= self.settings.max_ai_requests_per_day: raise UsageLimitExceeded("AI rate limit")
        with self.store.connection() as db:
            count = db.execute("SELECT COUNT(*) FROM ai_usage WHERE tenant_id=? AND simulation_id=?", (tenant_id, simulation_id)).fetchone()[0]
        if count >= self.settings.max_ai_requests_per_simulation: raise UsageLimitExceeded("AI requests per simulation")
    @staticmethod
    def _bounded_context(context: dict[str, Any]) -> dict[str, Any]:
        # Only expected diagnostic fields enter the provider boundary; cap serialized content.
        allowed = {key: context.get(key) for key in ("errors", "warnings", "simulation", "components", "previous_attempts", "result_metadata")}
        import json
        # Bound each field before encoding so truncation cannot produce invalid JSON.
        bounded: dict[str, Any] = {}
        for key, value in allowed.items():
            encoded = json.dumps(value, default=str)
            bounded[key] = json.loads(encoded[:10_000]) if len(encoded) <= 10_000 else encoded[:10_000]
        return bounded
