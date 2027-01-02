from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import secrets
import time
from typing import Optional
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import CustomerUser, GHLLocation
from app.services.error_log import record_error
from app.services.evolution import EvolutionAPIError, EvolutionClient
from app.services.mailer import send_otp_email
from app.services.security import (
    check_rate_limit,
    clear_otp_failures,
    get_client_ip,
    record_otp_failure,
)
from app.services.subscription import (
    apply_agency_plan_to_location,
    check_agency_quota_available,
    get_or_create_platform_settings,
    has_active_agency_plan,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Customer"])
templates = Jinja2Templates(directory="app/templates")

CUSTOMER_COOKIE = "ghl_customer_session"
CUSTOMER_TTL = 86400 * 14


def _hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return f"{salt}${dk}"


def _verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(dk, expected)


def _sign_customer_token(customer_id: int) -> str:
    settings = get_settings()
    issued = str(int(time.time()))
    secret = (settings.admin_api_key + settings.webhook_secret + "cust").encode("utf-8")
    sig = hmac.new(secret, f"{customer_id}:{issued}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{customer_id}:{issued}:{sig}"


def get_customer_id_from_cookie(token: Optional[str]) -> Optional[int]:
    if not token or token.count(":") != 2:
        return None
    cid_str, issued_str, sig = token.split(":", 2)
    try:
        cid = int(cid_str)
        issued = int(issued_str)
    except ValueError:
        return None
    if time.time() - issued > CUSTOMER_TTL:
        return None
    settings = get_settings()
    secret = (settings.admin_api_key + settings.webhook_secret + "cust").encode("utf-8")
    expected = hmac.new(secret, f"{cid_str}:{issued_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    return cid if hmac.compare_digest(sig, expected) else None


def _set_customer_cookie(response: Response, customer_id: int) -> None:
    is_https = get_settings().normalized_base_url.startswith("https://")
    response.set_cookie(
        key=CUSTOMER_COOKIE,
        value=_sign_customer_token(customer_id),
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=CUSTOMER_TTL,
    )


@router.get("/signup", response_class=HTMLResponse)
async def signup_page(request: Request, db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    return templates.TemplateResponse(
        request=request,
        name="signup.html",
        context={
            "app_name": get_settings().app_name,
            "trial_days": ps.trial_days,
            "smtp_enabled": bool(ps.smtp_enabled and ps.smtp_host),
        },
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"app_name": get_settings().app_name},
    )


@router.get("/guide", response_class=HTMLResponse)
async def guide_page(request: Request):
    settings = get_settings()
    return templates.TemplateResponse(
        request=request,
        name="guide.html",
        context={
            "app_name": settings.app_name,
            "base_url": settings.normalized_base_url,
        },
    )


@router.get("/verify-email", response_class=HTMLResponse)
async def verify_email_page(request: Request, email: str = Query(default="")):
    return templates.TemplateResponse(
        request=request,
        name="verify_email.html",
        context={"app_name": get_settings().app_name, "email": email},
    )


@router.get("/app", response_class=HTMLResponse)
async def customer_portal_page(
    request: Request,
    cust_cookie: Optional[str] = Cookie(default=None, alias=CUSTOMER_COOKIE),
    db: Session = Depends(get_db),
):
    cid = get_customer_id_from_cookie(cust_cookie)
    if not cid:
        return RedirectResponse(url="/login", status_code=302)

    customer = db.query(CustomerUser).filter(CustomerUser.id == cid).first()
    if not customer:
        return RedirectResponse(url="/login", status_code=302)

    locations = (
        db.query(GHLLocation)
        .filter(GHLLocation.customer_id == cid)
        .order_by(GHLLocation.id.desc())
        .all()
    )
    ps = get_or_create_platform_settings(db)
    _, agency_used, agency_max = check_agency_quota_available(db, customer)
    return templates.TemplateResponse(
        request=request,
        name="customer_app.html",
        context={
            "app_name": get_settings().app_name,
            "customer": customer,
            "locations": locations,
            "trial_days": ps.trial_days,
            "agency_used": len(locations),
            "agency_max": agency_max,
            "agency_active": has_active_agency_plan(customer),
            "agency_limit_hit": request.query_params.get("agency_limit") == "1",
        },
    )


def _link_location_if_needed(db: Session, customer_id: int, location_id: Optional[str]) -> None:
    if not location_id:
        return
    loc = db.query(GHLLocation).filter(GHLLocation.location_id == location_id.strip()).first()
    if loc and not loc.customer_id:
        customer = db.query(CustomerUser).filter(CustomerUser.id == customer_id).first()
        if customer and (customer.agency_max_locations or 0) > 0:
            allowed, _, _ = check_agency_quota_available(db, customer, excluding_location_id=loc.location_id)
            if not allowed:
                return
        loc.customer_id = customer_id
        if customer and has_active_agency_plan(customer):
            apply_agency_plan_to_location(customer, loc)
        db.commit()


class SignupRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=5, max_length=180)
    phone: str = Field(..., min_length=6, max_length=64)
    password: str = Field(..., min_length=6, max_length=128)
    location_id: Optional[str] = None


@router.post("/api/customer/signup")
async def customer_signup(body: SignupRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    check_rate_limit("cust_signup", get_client_ip(request), max_attempts=6, window_seconds=60)
    clean_email = body.email.strip().lower()
    if "@" not in clean_email or "." not in clean_email:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    existing = db.query(CustomerUser).filter(CustomerUser.email == clean_email).first()
    if existing and existing.is_verified:
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in.")

    ps = get_or_create_platform_settings(db)
    email_otp_on = bool(ps.smtp_enabled and ps.smtp_host)
    wa_otp_on = bool(ps.wa_otp_enabled)
    require_otp = email_otp_on or wa_otp_on
    otp_code = f"{secrets.randbelow(900000) + 100000}" if require_otp else None
    otp_exp = (datetime.now(timezone.utc) + timedelta(minutes=15)) if require_otp else None

    if existing:
        existing.name = body.name.strip()
        existing.phone = body.phone.strip()
        existing.password_hash = _hash_password(body.password)
        existing.otp_code = otp_code
        existing.otp_expires_at = otp_exp
        existing.is_verified = not require_otp
        customer = existing
    else:
        customer = CustomerUser(
            name=body.name.strip(),
            email=clean_email,
            phone=body.phone.strip(),
            password_hash=_hash_password(body.password),
            is_verified=not require_otp,
            otp_code=otp_code,
            otp_expires_at=otp_exp,
        )
        db.add(customer)
    db.commit()
    db.refresh(customer)

    if require_otp and otp_code:
        delivered = await _deliver_otp(ps, customer, otp_code)
        if not delivered:
            raise HTTPException(status_code=502, detail="Could not send verification code. Please check OTP channel settings.")
        return {"status": "otp_required", "email": clean_email}

    _link_location_if_needed(db, customer.id, body.location_id)
    _set_customer_cookie(response, customer.id)
    return {"status": "verified", "redirect": "/app"}


async def _deliver_otp(ps, customer: CustomerUser, otp_code: str) -> bool:
    app_name = get_settings().app_name
    any_sent = False

    if ps.smtp_enabled and ps.smtp_host:
        try:
            await send_otp_email(ps, customer.email, customer.name, otp_code, app_name)
            any_sent = True
        except Exception as exc:
            logger.error("Failed to send OTP email to %s: %s", customer.email, exc)
            record_error("smtp", str(exc), instance_name=customer.email)

    if ps.wa_otp_enabled:
        wa_instance = f"{get_settings().instance_prefix}admin_otp"
        text = (
            f"*{app_name}*\n"
            f"Hi {customer.name}, your verification code is: *{otp_code}*\n"
            "Valid for 15 minutes."
        )
        try:
            await EvolutionClient().send_text(wa_instance, customer.phone, text)
            any_sent = True
        except EvolutionAPIError as exc:
            logger.error("Failed to send WhatsApp OTP to %s: %s", customer.phone, exc)
            record_error("wa_otp", str(exc), instance_name=wa_instance)

    return any_sent


class VerifyOTPRequest(BaseModel):
    email: str
    otp_code: str
    location_id: Optional[str] = None


@router.post("/api/customer/verify-otp")
def verify_otp(body: VerifyOTPRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    check_rate_limit("cust_otp", get_client_ip(request), max_attempts=15, window_seconds=60)
    clean_email = body.email.strip().lower()
    customer = db.query(CustomerUser).filter(CustomerUser.email == clean_email).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Account not found.")
    if customer.is_verified:
        _link_location_if_needed(db, customer.id, body.location_id)
        _set_customer_cookie(response, customer.id)
        return {"status": "verified", "redirect": "/app"}

    if not customer.otp_code or not hmac.compare_digest(body.otp_code.strip(), customer.otp_code):
        if record_otp_failure(clean_email):
            customer.otp_code = None
            customer.otp_expires_at = None
            db.commit()
            raise HTTPException(status_code=429, detail="Too many wrong codes. Please request a new code.")
        raise HTTPException(status_code=400, detail="Invalid verification code.")

    exp = customer.otp_expires_at
    if exp:
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            raise HTTPException(status_code=400, detail="Verification code expired. Please request a new code.")

    clear_otp_failures(clean_email)
    customer.is_verified = True
    customer.otp_code = None
    customer.otp_expires_at = None
    db.commit()

    _link_location_if_needed(db, customer.id, body.location_id)
    _set_customer_cookie(response, customer.id)
    return {"status": "verified", "redirect": "/app"}


class ResendOTPRequest(BaseModel):
    email: str


@router.post("/api/customer/resend-otp")
async def resend_otp(body: ResendOTPRequest, request: Request, db: Session = Depends(get_db)):
    check_rate_limit("cust_resend", get_client_ip(request), max_attempts=5, window_seconds=60)
    clean_email = body.email.strip().lower()
    customer = db.query(CustomerUser).filter(CustomerUser.email == clean_email).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Account not found.")
    if customer.is_verified:
        return {"status": "already_verified"}

    ps = get_or_create_platform_settings(db)
    if not (ps.smtp_enabled and ps.smtp_host) and not ps.wa_otp_enabled:
        raise HTTPException(status_code=400, detail="OTP verification is not enabled.")

    otp_code = f"{secrets.randbelow(900000) + 100000}"
    customer.otp_code = otp_code
    customer.otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
    db.commit()

    delivered = await _deliver_otp(ps, customer, otp_code)
    if not delivered:
        raise HTTPException(status_code=502, detail="Could not resend verification code.")
    return {"status": "sent"}


class LoginRequest(BaseModel):
    email: str
    password: str
    location_id: Optional[str] = None


@router.post("/api/customer/login")
def customer_login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    check_rate_limit("cust_login", get_client_ip(request), max_attempts=10, window_seconds=60)
    clean_email = body.email.strip().lower()
    customer = db.query(CustomerUser).filter(CustomerUser.email == clean_email).first()
    if not customer or not _verify_password(body.password, customer.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if not customer.is_verified:
        return {"status": "otp_required", "email": clean_email}

    _link_location_if_needed(db, customer.id, body.location_id)
    _set_customer_cookie(response, customer.id)
    return {"status": "ok", "redirect": "/app"}


@router.post("/api/customer/logout")
def customer_logout(response: Response):
    response.delete_cookie(key=CUSTOMER_COOKIE)
    return {"status": "logged_out"}
