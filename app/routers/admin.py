import hashlib
import hmac
import time
from typing import Optional
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import CustomerUser, GHLLocation, GHLNumber
from app.services.error_log import clear_errors, get_errors
from app.services.evolution import (
    EvolutionAPIError,
    EvolutionClient,
    extract_owner_phone,
    extract_qr_base64,
)
from app.services.security import check_rate_limit, decrypt_secret, encrypt_secret, get_client_ip
from app.services.subscription import (
    apply_agency_plan_to_location,
    cleanup_ghl_location,
    get_or_create_platform_settings,
    has_active_agency_plan,
)

router = APIRouter(prefix="/v1/admin", tags=["GHL Admin"])

SESSION_COOKIE_NAME = "ghl_admin_session"
SESSION_TTL_SECONDS = 86400 * 7


def _sign_session(username: str) -> str:
    settings = get_settings()
    issued = str(int(time.time()))
    secret = (settings.admin_api_key + settings.webhook_secret).encode("utf-8")
    msg = f"{username}:{issued}".encode("utf-8")
    sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    return f"{username}:{issued}:{sig}"


def _verify_session(token: Optional[str]) -> bool:
    if not token or ":" not in token:
        return False
    parts = token.split(":", 2)
    if len(parts) != 3:
        return False
    username, issued_str, sig = parts
    try:
        issued = int(issued_str)
    except ValueError:
        return False
    if time.time() - issued > SESSION_TTL_SECONDS:
        return False
    settings = get_settings()
    if not hmac.compare_digest(username, settings.admin_username):
        return False
    secret = (settings.admin_api_key + settings.webhook_secret).encode("utf-8")
    expected = hmac.new(secret, f"{username}:{issued_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def require_admin(
    x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key"),
    admin_session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE_NAME),
):
    settings = get_settings()
    if x_admin_key and settings.admin_api_key and hmac.compare_digest(x_admin_key, settings.admin_api_key):
        return
    if _verify_session(admin_session):
        return
    raise HTTPException(status_code=401, detail="Admin authentication required.")


class AdminLoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
def admin_login(body: AdminLoginRequest, request: Request, response: Response):
    check_rate_limit("admin_login", get_client_ip(request), max_attempts=10, window_seconds=60)
    settings = get_settings()
    user_ok = hmac.compare_digest(body.username.strip(), settings.admin_username)
    pass_ok = bool(settings.admin_api_key) and hmac.compare_digest(body.password, settings.admin_api_key)
    if not (user_ok and pass_ok):
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    token = _sign_session(settings.admin_username)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=settings.normalized_base_url.startswith("https://"),
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
    )
    return {"status": "ok", "username": settings.admin_username}


@router.post("/logout")
def admin_logout(response: Response):
    response.delete_cookie(key=SESSION_COOKIE_NAME)
    return {"status": "logged_out"}


def _serialize_location(g: GHLLocation) -> dict:
    return {
        "location_id": g.location_id,
        "instance_name": g.instance_name,
        "status": g.wa_status,
        "phone_number": g.phone_number,
        "is_active": g.is_active,
        "max_numbers": g.max_numbers,
        "plan_name": g.plan_name,
        "billing_cycle": g.billing_cycle,
        "subscription_expires_at": g.subscription_expires_at.isoformat() if g.subscription_expires_at else None,
    }


@router.get("/overview", dependencies=[Depends(require_admin)])
def admin_overview(db: Session = Depends(get_db)):
    ghl_locations = db.query(GHLLocation).order_by(GHLLocation.id.desc()).all()
    ghl_numbers = db.query(GHLNumber).all()
    customers = db.query(CustomerUser).order_by(CustomerUser.id.desc()).all()
    open_ghl_nums = sum(1 for n in ghl_numbers if n.wa_status == "open")

    locs_by_customer: dict[int, list[dict]] = {}
    unassigned_locations: list[dict] = []
    for g in ghl_locations:
        serialized = _serialize_location(g)
        if g.customer_id:
            locs_by_customer.setdefault(g.customer_id, []).append(serialized)
        else:
            unassigned_locations.append(serialized)

    return {
        "stats": {
            "customers_count": len(customers),
            "ghl_locations_count": len(ghl_locations),
            "connected_numbers": open_ghl_nums,
        },
        "customers": [
            {
                "id": c.id,
                "name": c.name,
                "email": c.email,
                "phone": c.phone,
                "is_verified": c.is_verified,
                "agency_plan_name": c.agency_plan_name,
                "agency_max_locations": c.agency_max_locations,
                "agency_numbers_per_location": c.agency_numbers_per_location,
                "agency_expires_at": c.agency_expires_at.isoformat() if c.agency_expires_at else None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "locations": locs_by_customer.get(c.id, []),
            }
            for c in customers
        ],
        "unassigned_locations": unassigned_locations,
    }


class UpdateGHLPlanRequest(BaseModel):
    is_active: Optional[bool] = None
    max_numbers: Optional[int] = Field(default=None, ge=1, le=50)
    plan_name: Optional[str] = Field(default=None, max_length=64)
    billing_cycle: Optional[str] = Field(default=None, max_length=32)
    extend_days: Optional[int] = Field(default=None, ge=1, le=3650)


@router.patch("/ghl/{location_id}", dependencies=[Depends(require_admin)])
def update_ghl_plan(location_id: str, body: UpdateGHLPlanRequest, db: Session = Depends(get_db)):
    from datetime import datetime, timedelta, timezone

    loc = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not loc:
        raise HTTPException(status_code=404, detail="GHL location not found.")
    if body.is_active is not None:
        loc.is_active = body.is_active
    if body.max_numbers is not None:
        loc.max_numbers = body.max_numbers
    if body.plan_name is not None:
        loc.plan_name = body.plan_name.strip() or loc.plan_name
    if body.billing_cycle is not None:
        loc.billing_cycle = body.billing_cycle.strip() or loc.billing_cycle
    if body.extend_days is not None:
        now = datetime.now(timezone.utc)
        base = loc.subscription_expires_at
        if base and base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        start = base if (base and base > now) else now
        loc.subscription_expires_at = start + timedelta(days=body.extend_days)
    db.commit()
    return {
        "location_id": loc.location_id,
        "is_active": loc.is_active,
        "max_numbers": loc.max_numbers,
        "plan_name": loc.plan_name,
        "billing_cycle": loc.billing_cycle,
        "subscription_expires_at": loc.subscription_expires_at.isoformat() if loc.subscription_expires_at else None,
    }


class UpdateCustomerAgencyRequest(BaseModel):
    agency_plan_name: Optional[str] = Field(default=None, max_length=64)
    agency_max_locations: int = Field(..., ge=0, le=500)
    agency_numbers_per_location: int = Field(default=3, ge=1, le=50)
    extend_days: Optional[int] = Field(default=None, ge=1, le=3650)
    sync_existing: bool = True


@router.post("/customers/{customer_id}/agency", dependencies=[Depends(require_admin)])
def update_customer_agency_plan(
    customer_id: int,
    body: UpdateCustomerAgencyRequest,
    db: Session = Depends(get_db),
):
    from datetime import datetime, timedelta, timezone

    customer = db.query(CustomerUser).filter(CustomerUser.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found.")

    if body.agency_plan_name is not None:
        customer.agency_plan_name = body.agency_plan_name.strip() or "Agency"
    elif not customer.agency_plan_name:
        customer.agency_plan_name = "Agency"

    customer.agency_max_locations = body.agency_max_locations
    customer.agency_numbers_per_location = body.agency_numbers_per_location

    if body.extend_days is not None:
        now = datetime.now(timezone.utc)
        base = customer.agency_expires_at
        if base and base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        start = base if (base and base > now) else now
        customer.agency_expires_at = start + timedelta(days=body.extend_days)

    synced_count = 0
    if body.sync_existing and body.agency_max_locations > 0 and has_active_agency_plan(customer):
        locs = db.query(GHLLocation).filter(GHLLocation.customer_id == customer.id).all()
        for loc in locs:
            apply_agency_plan_to_location(customer, loc)
            synced_count += 1

    db.commit()
    return {
        "customer_id": customer.id,
        "agency_plan_name": customer.agency_plan_name,
        "agency_max_locations": customer.agency_max_locations,
        "agency_numbers_per_location": customer.agency_numbers_per_location,
        "agency_expires_at": customer.agency_expires_at.isoformat() if customer.agency_expires_at else None,
        "synced_locations": synced_count,
    }


@router.delete("/ghl/{location_id}", dependencies=[Depends(require_admin)])
async def delete_ghl_location(location_id: str, db: Session = Depends(get_db)):
    return await cleanup_ghl_location(db, location_id)


@router.post("/instances/{instance_name}/sync-webhook", dependencies=[Depends(require_admin)])
async def sync_instance_webhook(instance_name: str):
    settings = get_settings()
    webhook_url = (
        f"{settings.normalized_base_url}/webhooks/evolution/{instance_name}"
        f"?secret={settings.webhook_secret}"
    )
    res = await EvolutionClient().set_webhook(instance_name, webhook_url)
    return {"status": "ok", "instance_name": instance_name, "webhook_url": webhook_url, "result": res}


@router.get("/errors", dependencies=[Depends(require_admin)])
def list_recent_errors():
    return {"errors": get_errors()}


@router.delete("/errors", dependencies=[Depends(require_admin)])
def clear_recent_errors():
    clear_errors()
    return {"status": "cleared"}


class PlatformSettingsRequest(BaseModel):
    paymob_enabled: bool = False
    paymob_api_key: str = ""
    paymob_integration_id: str = ""
    paymob_iframe_id: str = ""
    paymob_hmac_secret: str = ""
    paymob_currency: str = "EGP"
    kashier_enabled: bool = False
    kashier_merchant_id: str = ""
    kashier_api_key: str = ""
    kashier_mode: str = "test"
    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    wa_otp_enabled: bool = False
    trial_days: int = Field(default=7, ge=1, le=90)
    starter_price: int = Field(default=1000, ge=1)
    growth_price: int = Field(default=2000, ge=1)
    agency_price: int = Field(default=3000, ge=1)


@router.get("/settings", dependencies=[Depends(require_admin)])
def get_platform_settings(db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    return {
        "paymob_enabled": ps.paymob_enabled,
        "paymob_api_key": decrypt_secret(ps.paymob_api_key),
        "paymob_integration_id": ps.paymob_integration_id,
        "paymob_iframe_id": ps.paymob_iframe_id,
        "paymob_hmac_secret": decrypt_secret(ps.paymob_hmac_secret),
        "paymob_currency": ps.paymob_currency,
        "kashier_enabled": ps.kashier_enabled,
        "kashier_merchant_id": ps.kashier_merchant_id,
        "kashier_api_key": decrypt_secret(ps.kashier_api_key),
        "kashier_mode": ps.kashier_mode,
        "smtp_enabled": ps.smtp_enabled,
        "smtp_host": ps.smtp_host,
        "smtp_port": ps.smtp_port,
        "smtp_user": ps.smtp_user,
        "smtp_password": decrypt_secret(ps.smtp_password),
        "smtp_from_email": ps.smtp_from_email,
        "wa_otp_enabled": ps.wa_otp_enabled,
        "trial_days": ps.trial_days,
        "starter_price": ps.starter_price,
        "growth_price": ps.growth_price,
        "agency_price": ps.agency_price,
    }


@router.put("/settings", dependencies=[Depends(require_admin)])
def update_platform_settings(body: PlatformSettingsRequest, db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    ps.paymob_enabled = body.paymob_enabled
    ps.paymob_api_key = encrypt_secret(body.paymob_api_key.strip())
    ps.paymob_integration_id = body.paymob_integration_id.strip()
    ps.paymob_iframe_id = body.paymob_iframe_id.strip()
    ps.paymob_hmac_secret = encrypt_secret(body.paymob_hmac_secret.strip())
    ps.paymob_currency = (body.paymob_currency.strip() or "EGP").upper()
    ps.kashier_enabled = body.kashier_enabled
    ps.kashier_merchant_id = body.kashier_merchant_id.strip()
    ps.kashier_api_key = encrypt_secret(body.kashier_api_key.strip())
    ps.kashier_mode = body.kashier_mode.strip().lower() if body.kashier_mode.strip().lower() in ("test", "live") else "test"
    ps.smtp_enabled = body.smtp_enabled
    ps.smtp_host = body.smtp_host.strip()
    ps.smtp_port = body.smtp_port
    ps.smtp_user = body.smtp_user.strip()
    ps.smtp_password = encrypt_secret(body.smtp_password)
    ps.smtp_from_email = body.smtp_from_email.strip()
    ps.wa_otp_enabled = body.wa_otp_enabled
    ps.trial_days = body.trial_days
    ps.starter_price = body.starter_price
    ps.growth_price = body.growth_price
    ps.agency_price = body.agency_price
    db.commit()
    return {"status": "saved"}


def _admin_otp_instance_name() -> str:
    return f"{get_settings().instance_prefix}admin_otp"


@router.get("/otp-wa/status", dependencies=[Depends(require_admin)])
async def get_admin_otp_wa_status():
    instance_name = _admin_otp_instance_name()
    try:
        state_resp = await EvolutionClient().get_connection_state(instance_name)
        info = state_resp.get("instance") or state_resp
        return {
            "instance_name": instance_name,
            "state": str(info.get("state") or "close"),
            "phone": extract_owner_phone(state_resp),
        }
    except EvolutionAPIError:
        return {"instance_name": instance_name, "state": "close", "phone": None}


@router.post("/otp-wa/qr", dependencies=[Depends(require_admin)])
async def get_admin_otp_wa_qr():
    instance_name = _admin_otp_instance_name()
    evo = EvolutionClient()
    try:
        qr_data = await evo.connect_instance(instance_name)
    except EvolutionAPIError:
        await evo.create_instance(instance_name)
        qr_data = await evo.connect_instance(instance_name)
    return {"instance_name": instance_name, "base64": extract_qr_base64(qr_data)}


@router.post("/otp-wa/logout", dependencies=[Depends(require_admin)])
async def logout_admin_otp_wa():
    instance_name = _admin_otp_instance_name()
    await EvolutionClient().logout_instance(instance_name)
    return {"status": "logged_out"}
