"""Minimal authenticated HTTP API boundary for Volt Pilot.

Install the production dependencies from requirements.txt before running:
``uvicorn backend.main:app``
"""
from __future__ import annotations

import os
import json
import hmac
import hashlib
from datetime import datetime, timezone
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from saas_backend.accounts import AccountService
from saas_backend.auth import AuthenticationError, SessionManager
from saas_backend.providers import AnthropicOwnerProvider, TwilioOwnerProvider
from saas_backend.service import PermissionDenied, SaaSService
from saas_backend.store import TenantStore
from saas_backend.supabase_client import build_supabase_admin_client, build_supabase_client, supabase_status
from saas_backend.supabase_auth import SupabaseAuth, SupabaseAuthError
from saas_backend.plans import normalize_plan_name, plan_limits

database_path = Path(os.getenv("VOLT_PILOT_DATABASE_PATH", "./data/volt_pilot.db"))
database_path.parent.mkdir(parents=True, exist_ok=True)
store = TenantStore(database_path)
secret_key = os.getenv("SECRET_KEY") or os.getenv("VOLTPILOT_SECRET_KEY") or "volt-pilot-dev-secret-key-32-bytes-1234"
sessions = SessionManager(secret_key)
accounts = AccountService(store, sessions)

ai_provider = None
claude_key = os.getenv("CLAUDE_API_KEY") or os.getenv("ANTHROPIC_API_KEY")
if claude_key:
    import anthropic
    ai_provider = AnthropicOwnerProvider(anthropic.Anthropic(api_key=claude_key),
                                         os.getenv("CLAUDE_MODEL") or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6"))

sms_provider = None
twilio_sid = os.getenv("TWILIO_ACCOUNT_SID")
twilio_token = os.getenv("TWILIO_AUTH_TOKEN") or os.getenv("TWILIO_API_SECRET") or os.getenv("TWILIO_API_KEY")
if twilio_sid and twilio_token:
    from twilio.rest import Client
    sms_provider = TwilioOwnerProvider(Client(twilio_sid, twilio_token), os.getenv("TWILIO_PHONE_NUMBER", ""))

service = SaaSService(store, os.getenv("PSCAD_STORAGE_ROOT", "./data"), ai_provider, sms_provider)
supabase = build_supabase_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_ANON_KEY"))
supabase_admin = build_supabase_admin_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_ROLE_KEY"))
supabase_auth = SupabaseAuth(supabase, supabase_admin) if supabase else None
site_url = (os.getenv("SITE_URL") or os.getenv("VOLTPILOT_SITE_URL") or os.getenv("VOLTPILOT_API_URL") or "http://localhost:8000").rstrip("/")

try:
    from fastapi import FastAPI, Header, HTTPException
    from pydantic import BaseModel
except ImportError as error:  # pragma: no cover - exercised when API deps are absent
    raise RuntimeError("Install requirements.txt to run the Volt Pilot API") from error

app = FastAPI(title="Volt Pilot", version="0.4.0")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stripe_date(value: object) -> str | None:
    if not value:
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()


def _stripe_price_id(stripe: object, configured_id: str, expected_amount: int) -> str:
    """Accept a price ID, or safely resolve a product's default recurring price."""
    if configured_id.startswith("price_"):
        price = stripe.Price.retrieve(configured_id)
    elif configured_id.startswith("prod_"):
        product = stripe.Product.retrieve(configured_id)
        default_price = getattr(product, "default_price", None)
        if not default_price:
            raise ValueError("Stripe product has no default price")
        price = stripe.Price.retrieve(default_price if isinstance(default_price, str) else default_price.id)
    else:
        raise ValueError("Stripe configuration must contain a price_ or prod_ ID")
    if (getattr(price, "type", None) != "recurring"
            or getattr(price, "unit_amount", None) != expected_amount * 100
            or getattr(price, "currency", None) != "usd"):
        raise ValueError("Stripe price does not match the configured VoltPilot plan")
    return str(price.id)


def _profile_for_user(user: object) -> dict[str, object]:
    user_id = str(user.id)
    metadata = getattr(user, "user_metadata", {}) or {}
    with store.connection() as db:
        row = db.execute("SELECT id, first_name, last_name, created_at, updated_at FROM profiles WHERE id = ?", (user_id,)).fetchone()
    return {
        "id": user_id,
        "first_name": (row["first_name"] if row else metadata.get("first_name", "")),
        "last_name": (row["last_name"] if row else metadata.get("last_name", "")),
        "email": getattr(user, "email", None),
        "created_at": row["created_at"] if row else None,
        "updated_at": row["updated_at"] if row else None,
    }


def _supabase_account(user: object) -> dict[str, object]:
    user_id = str(user.id)
    with store.connection() as db:
        row = db.execute(
            "SELECT plan, status, price_usd, billing_period, current_period_end, cancel_at_period_end, stripe_customer_id FROM subscriptions WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
    subscription_data = dict(row) if row else {
        "plan": None, "status": "NONE", "price_usd": None, "billing_period": "month",
        "current_period_end": None, "cancel_at_period_end": False, "stripe_customer_id": None,
    }
    subscription_data["next_billing_date"] = subscription_data.get("current_period_end")
    return {
        "user_id": user_id,
        "email": getattr(user, "email", None),
        "email_verified": bool(getattr(user, "email_confirmed_at", None)),
        "profile": _profile_for_user(user),
        "subscription": subscription_data,
    }


class Registration(BaseModel):
    email: str
    password: str
    first_name: str
    last_name: str
    terms_accepted: bool
    privacy_accepted: bool
    organization: str = "VoltPilot"


class Login(BaseModel):
    email: str
    password: str


class PasswordReset(BaseModel):
    email: str


class PasswordUpdate(BaseModel):
    password: str


class ChangePassword(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


class ProfileUpdate(BaseModel):
    first_name: str
    last_name: str


class CheckoutInput(BaseModel):
    plan: str


class ProjectInput(BaseModel):
    name: str


def session_from_header(authorization: str | None) -> object:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "authentication required")
    if supabase_auth is not None:
        try:
            user = supabase_auth.user_from_token(authorization[7:])
        except SupabaseAuthError as error:
            raise HTTPException(401, str(error)) from error
        return user
    try:
        return sessions.resolve(authorization[7:])
    except AuthenticationError as error:
        raise HTTPException(401, str(error)) from error


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "product": "Volt Pilot",
        "supabase": supabase_status(),
    }


@app.post("/auth/register")
def register(payload: Registration) -> dict[str, object]:
    if not payload.terms_accepted or not payload.privacy_accepted:
        raise HTTPException(400, "Terms of Service and Privacy Policy must be accepted")
    if len(payload.password) < 12:
        raise HTTPException(400, "password must contain at least 12 characters")
    if supabase_auth is None:
        raise HTTPException(503, "Supabase Auth is not configured")
    try:
        result = supabase_auth.sign_up(payload.email, payload.password, payload.first_name, payload.last_name, site_url)
    except (SupabaseAuthError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    user = result.user
    return {"account_created": True, "email_verification_required": not bool(getattr(user, "email_confirmed_at", None)), "user_id": str(user.id)}


@app.post("/auth/login")
def login(payload: Login) -> dict[str, str]:
    if supabase is not None:
        try:
            result = supabase.auth.sign_in_with_password({"email": payload.email, "password": payload.password})
        except Exception as error:
            raise HTTPException(401, "invalid email or password") from error
        session = getattr(result, "session", None)
        if session is None:
            raise HTTPException(401, "email verification is required before login")
        return {"access_token": session.access_token, "refresh_token": session.refresh_token, "token_type": "bearer"}
    try:
        session = accounts.login(payload.email, payload.password, "api:" + payload.email)
    except AuthenticationError as error:
        raise HTTPException(401, str(error)) from error
    return {"access_token": session.token, "token_type": "bearer"}


@app.get("/auth/me")
def me(authorization: str | None = Header(default=None)) -> dict[str, object]:
    session = session_from_header(authorization)
    if supabase_auth is not None:
        return _supabase_account(session)
    with store.connection() as db:
        user = db.execute("SELECT id, email, tenant_id, is_verified, created_at FROM users WHERE id = ?", (session.user_id,)).fetchone()
        tenant = db.execute("SELECT id, name, plan, status, created_at FROM tenants WHERE id = ?", (session.tenant_id,)).fetchone()
    if not user or not tenant:
        raise HTTPException(401, "account no longer available")
    return {
        "user_id": user["id"],
        "email": user["email"],
        "tenant_id": tenant["id"],
        "organization": tenant["name"],
        "plan": tenant["plan"],
        "subscription_status": tenant["status"],
        "usage": service.usage_snapshot(session.tenant_id),
    }


@app.get("/billing/subscription")
def subscription(authorization: str | None = Header(default=None)) -> dict[str, object]:
    session = session_from_header(authorization)
    if supabase_auth is not None:
        account = _supabase_account(session)
        return account["subscription"]
    tenant = service._tenant(session.tenant_id)
    return {
        "tenant_id": tenant["id"],
        "plan": tenant["plan"],
        "status": tenant.get("status", "ACTIVE"),
        "usage": service.usage_snapshot(session.tenant_id),
    }


@app.post("/auth/logout")
def logout(authorization: str | None = Header(default=None)) -> dict[str, str]:
    session = session_from_header(authorization)
    if supabase_auth is not None:
        try:
            supabase.auth.sign_out()
        except Exception as error:
            raise HTTPException(502, "could not sign out") from error
        return {"status": "signed_out"}
    accounts.logout(authorization[7:])  # token was validated above
    return {"status": "signed_out"}


@app.post("/auth/forgot-password")
def forgot_password(payload: PasswordReset) -> dict[str, str]:
    if supabase is None:
        raise HTTPException(503, "Supabase Auth is not configured")
    try:
        supabase.auth.reset_password_for_email(payload.email, {"redirect_to": f"{site_url}/reset-password"})
    except Exception as error:
        raise HTTPException(400, "password reset email could not be sent") from error
    return {"status": "reset_email_sent"}


@app.post("/auth/reset-password")
def reset_password(payload: PasswordUpdate, authorization: str | None = Header(default=None)) -> dict[str, str]:
    session_from_header(authorization)
    if len(payload.password) < 12:
        raise HTTPException(400, "password must contain at least 12 characters")
    try:
        supabase.auth.update_user({"password": payload.password})
    except Exception as error:
        raise HTTPException(400, "password could not be updated") from error
    return {"status": "password_updated"}


@app.post("/account/change-password")
def change_password(payload: ChangePassword, authorization: str | None = Header(default=None)) -> dict[str, str]:
    user = session_from_header(authorization)
    if len(payload.new_password) < 12:
        raise HTTPException(400, "new password must contain at least 12 characters")
    if payload.new_password != payload.confirm_password:
        raise HTTPException(400, "password confirmation does not match")
    try:
        supabase.auth.sign_in_with_password({"email": getattr(user, "email", ""), "password": payload.current_password})
        supabase.auth.update_user({"password": payload.new_password})
    except Exception as error:
        raise HTTPException(400, "current password is incorrect or password could not be updated") from error
    return {"status": "password_updated"}


@app.get("/auth/confirm")
def auth_confirm() -> dict[str, str]:
    return {"status": "verified", "message": "Your email has been verified. You can now log in."}


@app.get("/account/profile")
def profile(authorization: str | None = Header(default=None)) -> dict[str, object]:
    user = session_from_header(authorization)
    if supabase_auth is not None:
        return _profile_for_user(user)
    raise HTTPException(503, "Supabase Auth is not configured")


@app.patch("/account/profile")
def update_profile(payload: ProfileUpdate, authorization: str | None = Header(default=None)) -> dict[str, object]:
    user = session_from_header(authorization)
    if not payload.first_name.strip() or not payload.last_name.strip():
        raise HTTPException(400, "first name and last name are required")
    try:
        result = supabase.auth.update_user({"data": {"first_name": payload.first_name.strip(), "last_name": payload.last_name.strip()}})
    except Exception as error:
        raise HTTPException(400, "profile could not be updated") from error
    now = utc_now()
    with store.connection() as db:
        db.execute(
            "INSERT INTO profiles (id, first_name, last_name, email, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET first_name=excluded.first_name, last_name=excluded.last_name, email=excluded.email, updated_at=excluded.updated_at",
            (str(user.id), payload.first_name.strip(), payload.last_name.strip(), getattr(user, "email", None), now, now),
        )
    return _profile_for_user(result.user)


@app.delete("/account")
def delete_account(authorization: str | None = Header(default=None)) -> dict[str, str]:
    user = session_from_header(authorization)
    if supabase_admin is None:
        raise HTTPException(503, "secure account deletion is not configured")
    try:
        supabase_auth.delete_user(str(user.id))
    except SupabaseAuthError as error:
        raise HTTPException(503, str(error)) from error
    return {"status": "deleted"}


@app.get("/dashboard")
@app.get("/simulations")
@app.get("/diagnostics")
@app.get("/reports")
@app.get("/settings")
def protected_application_page(authorization: str | None = Header(default=None)) -> dict[str, object]:
    """Shared auth gate for hosted clients; premium handlers must check subscription."""
    account = _supabase_account(session_from_header(authorization))
    return {"authenticated": True, "account": account, "premium_access": account["subscription"]["status"] in {"ACTIVE", "TRIAL"}}


@app.post("/billing/checkout")
def checkout(payload: CheckoutInput, authorization: str | None = Header(default=None)) -> dict[str, str]:
    user = session_from_header(authorization)
    plan = normalize_plan_name(payload.plan)
    if plan not in {"STARTER", "PROFESSIONAL", "BUSINESS"}:
        raise HTTPException(400, "unsupported plan")
    try:
        import stripe
        stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
        configured_id = (os.getenv(f"STRIPE_PRICE_ID_{plan}") or "").strip()
        if not stripe.api_key or not configured_id:
            raise RuntimeError("Stripe is not configured")
        price_id = _stripe_price_id(stripe, configured_id, plan_limits(plan).monthly_price_usd)
        checkout_session = stripe.checkout.Session.create(
            mode="subscription", line_items=[{"price": price_id, "quantity": 1}],
            customer_email=getattr(user, "email", None),
            success_url=f"{site_url}/billing/success?session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{site_url}/pricing",
            client_reference_id=str(user.id),
            metadata={"user_id": str(user.id), "plan": plan},
        )
    except Exception as error:
        raise HTTPException(503, "checkout is not available") from error
    return {"checkout_url": checkout_session.url}


@app.post("/billing/portal")
def billing_portal(authorization: str | None = Header(default=None)) -> dict[str, str]:
    user = session_from_header(authorization)
    with store.connection() as db:
        row = db.execute("SELECT stripe_customer_id FROM subscriptions WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1", (str(user.id),)).fetchone()
    if not row or not row["stripe_customer_id"]:
        raise HTTPException(404, "no billing account exists")
    try:
        import stripe
        stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
        portal = stripe.billing_portal.Session.create(customer=row["stripe_customer_id"], return_url=f"{site_url}/settings")
    except Exception as error:
        raise HTTPException(503, "billing portal is not available") from error
    return {"portal_url": portal.url}


@app.post("/billing/webhook")
def stripe_webhook(payload: bytes, stripe_signature: str | None = Header(default=None, alias="Stripe-Signature")) -> dict[str, str]:
    try:
        import stripe
        event = stripe.Webhook.construct_event(payload, stripe_signature, os.getenv("STRIPE_WEBHOOK_SECRET"))
    except Exception as error:
        raise HTTPException(400, "invalid Stripe webhook") from error
    event_type = event["type"]
    obj = event["data"]["object"]
    if event_type in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
        metadata = obj.get("metadata", {})
        user_id = metadata.get("user_id")
        plan = normalize_plan_name(metadata.get("plan"))
        if not user_id:
            raise HTTPException(400, "webhook subscription is missing user_id")
        status = "CANCELED" if event_type.endswith("deleted") else str(obj.get("status", "active")).upper()
        now = utc_now()
        record = {"id": str(obj["id"]), "user_id": user_id, "tenant_id": user_id, "stripe_customer_id": obj.get("customer"), "stripe_subscription_id": obj["id"], "plan": plan, "status": status, "price_usd": plan_limits(plan).monthly_price_usd, "billing_period": "month", "current_period_start": _stripe_date(obj.get("current_period_start")), "current_period_end": _stripe_date(obj.get("current_period_end")), "cancel_at_period_end": int(bool(obj.get("cancel_at_period_end"))), "created_at": now, "updated_at": now}
        with store.connection() as db:
            db.execute("INSERT OR REPLACE INTO subscriptions (id,user_id,tenant_id,stripe_customer_id,stripe_subscription_id,plan,status,price_usd,billing_period,current_period_start,current_period_end,cancel_at_period_end,created_at,updated_at) VALUES (:id,:user_id,:tenant_id,:stripe_customer_id,:stripe_subscription_id,:plan,:status,:price_usd,:billing_period,:current_period_start,:current_period_end,:cancel_at_period_end,:created_at,:updated_at)", record)
    elif event_type == "invoice.payment_failed":
        sub_id = obj.get("subscription")
        with store.connection() as db:
            db.execute("UPDATE subscriptions SET status = 'PAST_DUE', updated_at = ? WHERE stripe_subscription_id = ?", (utc_now(), sub_id))
    return {"status": "processed"}


@app.post("/projects")
def create_project(payload: ProjectInput, authorization: str | None = Header(default=None)) -> dict[str, str]:
    session = session_from_header(authorization)
    try:
        return service.create_project(session.tenant_id, payload.name)
    except PermissionDenied as error:
        raise HTTPException(403, str(error)) from error


@app.get("/projects/{project_id}")
def get_project(project_id: str, authorization: str | None = Header(default=None)) -> dict[str, object]:
    session = session_from_header(authorization)
    try:
        return service.project(session.tenant_id, project_id)
    except PermissionDenied as error:
        raise HTTPException(404, "project not found") from error
