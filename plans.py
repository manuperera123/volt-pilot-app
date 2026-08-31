"""Central plan catalog and subscription statuses for the Volt Pilot SaaS backend."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SubscriptionStatus(str, Enum):
    ACTIVE = "ACTIVE"
    TRIAL = "TRIAL"
    PAST_DUE = "PAST_DUE"
    CANCELED = "CANCELED"
    EXPIRED = "EXPIRED"
    SUSPENDED = "SUSPENDED"


@dataclass(frozen=True)
class PlanLimits:
    monthly_price_usd: int
    simulations_per_month: int
    ai_requests_per_month: int
    sms_per_month: int
    repair_attempt_limit: int
    storage_bytes: int
    users: int
    retention_days: int
    device_limit: int


PLANS = {
    "STARTER": PlanLimits(49, 25, 50, 100, 3, 5_000_000_000, 3, 30, 1),
    "PROFESSIONAL": PlanLimits(149, 150, 500, 500, 5, 100_000_000_000, 25, 180, 2),
    "BUSINESS": PlanLimits(399, 500, 2_000, 2_000, 8, 1_000_000_000_000, 500, 365, 5),
    "ENTERPRISE": PlanLimits(0, 10_000, 50_000, 10_000, 12, 1_000_000_000_000, 500, 365, 999),
}

PLAN_ALIASES = {
    "PRO": "PROFESSIONAL",
    "PROFESSIONAL": "PROFESSIONAL",
    "STARTER": "STARTER",
    "BUSINESS": "BUSINESS",
    "ENTERPRISE": "ENTERPRISE",
}


def normalize_plan_name(name: str | None) -> str:
    raw = (name or "STARTER").strip().upper()
    return PLAN_ALIASES.get(raw, raw if raw in PLANS else "STARTER")


def plan_limits(name: str | None) -> PlanLimits:
    return PLANS[normalize_plan_name(name)]


def plan_catalog() -> dict[str, dict[str, int | str]]:
    catalog: dict[str, dict[str, int | str]] = {}
    for key, value in PLANS.items():
        catalog[key] = {
            "price_usd": value.monthly_price_usd,
            "simulations_per_month": value.simulations_per_month,
            "ai_requests_per_month": value.ai_requests_per_month,
            "sms_per_month": value.sms_per_month,
            "device_limit": value.device_limit,
            "users": value.users,
        }
    return catalog
