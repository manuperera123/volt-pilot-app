"""Owner-controlled server configuration. Never serialize this object to clients."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class OwnerSettings:
    anthropic_api_key: str
    anthropic_model: str
    twilio_account_sid: str
    twilio_api_key: str
    twilio_api_secret: str
    twilio_phone_number: str
    storage_root: str
    max_ai_requests_per_simulation: int = 5
    max_ai_requests_per_hour: int = 20
    max_ai_requests_per_day: int = 100
    max_sms_per_day: int = 20
    max_sms_per_month: int = 100
    max_ai_repair_attempts: int = 3

    @classmethod
    def from_environment(cls) -> "OwnerSettings":
        value = os.getenv
        return cls(
            anthropic_api_key=value("ANTHROPIC_API_KEY", ""), anthropic_model=value("ANTHROPIC_MODEL", "claude-sonnet-4-1"),
            twilio_account_sid=value("TWILIO_ACCOUNT_SID", ""), twilio_api_key=value("TWILIO_API_KEY", ""),
            twilio_api_secret=value("TWILIO_API_SECRET", ""), twilio_phone_number=value("TWILIO_PHONE_NUMBER", ""),
            storage_root=value("PSCAD_STORAGE_ROOT", "./data"),
            max_ai_requests_per_simulation=int(value("MAX_AI_REQUESTS_PER_SIMULATION", "5")),
            max_ai_requests_per_hour=int(value("MAX_AI_REQUESTS_PER_HOUR", "20")),
            max_ai_requests_per_day=int(value("MAX_AI_REQUESTS_PER_DAY", "100")),
            max_sms_per_day=int(value("MAX_SMS_PER_DAY", "20")), max_sms_per_month=int(value("MAX_SMS_PER_MONTH", "100")),
            max_ai_repair_attempts=int(value("MAX_AI_REPAIR_ATTEMPTS", "3")),
        )
