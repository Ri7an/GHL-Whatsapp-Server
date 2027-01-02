import logging
from typing import Optional
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import GHLLocation, GHLNumber
from app.routers.customer import CUSTOMER_COOKIE, get_customer_id_from_cookie
from app.services.evolution import (
    EvolutionAPIError,
    EvolutionClient,
    extract_owner_phone,
    extract_qr_base64,
)
from app.services.subscription import (
    get_or_create_platform_settings,
    get_plan_capabilities,
    get_plans_catalog,
    is_subscription_valid,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Portal"])
templates = Jinja2Templates(directory="app/templates")


def _ensure_primary_number(db: Session, location: GHLLocation) -> list[GHLNumber]:
    """Ensure the location's primary instance exists in ghl_numbers."""
    numbers = (
        db.query(GHLNumber)
        .filter(GHLNumber.location_id == location.location_id)
        .order_by(GHLNumber.is_primary.desc(), GHLNumber.id.asc())
        .all()
    )
    if not numbers:
        primary = GHLNumber(
            location_id=location.location_id,
            instance_name=location.instance_name,
            label="Main Number",
            wa_status=location.wa_status,
            phone_number=location.phone_number,
            default_tags="",
            allow_groups=False,
            is_primary=True,
        )
        db.add(primary)
        db.commit()
        db.refresh(primary)
        numbers = [primary]
    return numbers


@router.get("/", response_class=HTMLResponse)
async def landing_page(request: Request, db: Session = Depends(get_db)):
    """Public SaaS Landing & Pricing Page with 7-day free trial CTA."""
    ps = get_or_create_platform_settings(db)
    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={
            "trial_days": ps.trial_days,
            "plans": get_plans_catalog(ps),
            "app_name": get_settings().app_name,
        },
    )


@router.get("/admin", response_class=HTMLResponse)
async def admin_dashboard_page(request: Request):
    """Admin & WhatsApp Management Dashboard."""
    return templates.TemplateResponse(request=request, name="dashboard.html", context={})


@router.get("/connect", response_class=HTMLResponse)
async def connect_page(
    request: Request,
    locationId: str = Query(default=""),
    cust_cookie: Optional[str] = Cookie(default=None, alias=CUSTOMER_COOKIE),
    db: Session = Depends(get_db),
):
    """
    Client-facing WhatsApp Connect & Options page (embeddable in GHL Custom Menu Link
    as `https://your-domain/connect?locationId={{location.id}}`).
    """
    location = None
    needs_account = False
    if locationId:
        location = db.query(GHLLocation).filter(GHLLocation.location_id == locationId).first()
        if location and not location.customer_id:
            cid = get_customer_id_from_cookie(cust_cookie)
            if cid:
                location.customer_id = cid
                db.commit()
            else:
                needs_account = True

    return templates.TemplateResponse(
        request=request,
        name="connect.html",
        context={
            "location_id": locationId,
            "is_installed": location is not None,
            "needs_account": needs_account,
            "instance_name": location.instance_name if location else "",
        },
    )


# ---------- New Multi-Number & Options Portal API ----------

class AddNumberRequest(BaseModel):
    label: str = "Secondary"


class UpdateNumberSettingsRequest(BaseModel):
    label: Optional[str] = None
    default_tags: Optional[str] = None
    allow_groups: Optional[bool] = None
    group_filter_all: Optional[bool] = None
    allowed_group_jids: Optional[list[str]] = None


@router.get("/api/portal/{location_id}")
async def get_portal_state(location_id: str, db: Session = Depends(get_db)):
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="Location not installed.")

    numbers = _ensure_primary_number(db, location)
    evolution = EvolutionClient()

    for num in numbers:
        try:
            state_resp = await evolution.get_connection_state(num.instance_name)
            instance_info = state_resp.get("instance") or state_resp
            state = str(instance_info.get("state") or "close")
            owner_phone = extract_owner_phone(state_resp)
            num.wa_status = state
            if owner_phone:
                num.phone_number = owner_phone
            if num.is_primary:
                location.wa_status = state
                if owner_phone:
                    location.phone_number = owner_phone
        except EvolutionAPIError:
            pass
    db.commit()

    from datetime import datetime, timezone

    days_remaining = None
    is_expired = False
    if location.subscription_expires_at:
        exp = location.subscription_expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        delta = exp - datetime.now(timezone.utc)
        days_remaining = max(0, delta.days + (1 if delta.seconds > 0 and delta.days >= 0 else 0))
        if delta.total_seconds() <= 0:
            days_remaining = 0
            is_expired = True

    return {
        "location_id": location.location_id,
        "is_active": location.is_active,
        "max_numbers": location.max_numbers,
        "plan_name": location.plan_name,
        "billing_cycle": location.billing_cycle,
        "subscription_expires_at": location.subscription_expires_at.isoformat() if location.subscription_expires_at else None,
        "days_remaining": days_remaining,
        "is_expired": is_expired,
        "capabilities": get_plan_capabilities(location),
        "numbers": [
            {
                "id": n.id,
                "instance_name": n.instance_name,
                "label": n.label,
                "wa_status": n.wa_status,
                "phone_number": n.phone_number,
                "default_tags": n.default_tags,
                "allow_groups": n.allow_groups,
                "allowed_group_jids": _parse_group_jids(n.allowed_group_jids),
                "is_primary": n.is_primary,
            }
            for n in numbers
        ],
    }


@router.post("/api/portal/{location_id}/numbers")
async def add_portal_number(
    location_id: str,
    body: AddNumberRequest,
    db: Session = Depends(get_db),
):
    settings = get_settings()
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="Location not installed.")
    if not location.is_active:
        raise HTTPException(status_code=403, detail="This account is currently suspended.")

    numbers = _ensure_primary_number(db, location)
    if len(numbers) >= location.max_numbers:
        raise HTTPException(
            status_code=403,
            detail=f"Plan limit reached ({len(numbers)}/{location.max_numbers}). Upgrade to add more numbers.",
        )

    suffix = len(numbers) + 1
    instance_name = f"{location.instance_name}_{suffix}"
    while db.query(GHLNumber).filter(GHLNumber.instance_name == instance_name).first():
        suffix += 1
        instance_name = f"{location.instance_name}_{suffix}"

    evolution = EvolutionClient()
    try:
        await evolution.create_instance(instance_name)
    except EvolutionAPIError as exc:
        if "already" not in str(exc).lower() and "409" not in str(exc):
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    webhook_url = (
        f"{settings.normalized_base_url}/webhooks/evolution/{instance_name}"
        f"?secret={settings.webhook_secret}"
    )
    try:
        await evolution.set_webhook(instance_name, webhook_url)
    except EvolutionAPIError as exc:
        logger.warning("Failed setting webhook for %s: %s", instance_name, exc)

    new_num = GHLNumber(
        location_id=location.location_id,
        instance_name=instance_name,
        label=(body.label or f"Number {suffix}").strip()[:64],
        wa_status="connecting",
        default_tags="",
        allow_groups=False,
        is_primary=False,
    )
    db.add(new_num)
    db.commit()
    db.refresh(new_num)
    return {"id": new_num.id, "instance_name": new_num.instance_name, "label": new_num.label}


@router.patch("/api/portal/{location_id}/numbers/{number_id}")
def update_portal_number(
    location_id: str,
    number_id: int,
    body: UpdateNumberSettingsRequest,
    db: Session = Depends(get_db),
):
    num = (
        db.query(GHLNumber)
        .filter(GHLNumber.id == number_id, GHLNumber.location_id == location_id)
        .first()
    )
    if not num:
        raise HTTPException(status_code=404, detail="Number not found.")

    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    caps = get_plan_capabilities(location) if location else {"allow_auto_tags": True, "allow_groups": True}

    if body.label is not None:
        num.label = body.label.strip()[:64] or num.label
    if body.default_tags is not None:
        if body.default_tags.strip() and not caps["allow_auto_tags"]:
            raise HTTPException(status_code=403, detail="Auto-Tags require the Growth or Agency plan.")
        num.default_tags = body.default_tags.strip()
    if body.allow_groups is not None:
        if body.allow_groups and not caps["allow_groups"]:
            raise HTTPException(status_code=403, detail="WhatsApp Group sync requires the Growth or Agency plan.")
        num.allow_groups = body.allow_groups
    if body.group_filter_all is True:
        num.allowed_group_jids = ""
    elif body.allowed_group_jids is not None:
        import json
        cleaned = [str(j).strip() for j in body.allowed_group_jids if str(j).strip().endswith("@g.us")]
        num.allowed_group_jids = json.dumps(cleaned)
    db.commit()
    return {
        "status": "saved",
        "id": num.id,
        "default_tags": num.default_tags,
        "allow_groups": num.allow_groups,
        "allowed_group_jids": _parse_group_jids(num.allowed_group_jids),
    }


def _parse_group_jids(raw: Optional[str]) -> Optional[list[str]]:
    if not raw or not raw.strip():
        return None
    import json
    try:
        parsed = json.loads(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else None
    except Exception:
        return None


@router.get("/api/portal/{location_id}/numbers/{number_id}/groups")
async def list_portal_number_groups(location_id: str, number_id: int, db: Session = Depends(get_db)):
    num = (
        db.query(GHLNumber)
        .filter(GHLNumber.id == number_id, GHLNumber.location_id == location_id)
        .first()
    )
    if not num:
        raise HTTPException(status_code=404, detail="Number not found.")
    if num.wa_status != "open":
        raise HTTPException(status_code=400, detail="WhatsApp number must be connected first.")
    try:
        groups = await EvolutionClient().fetch_groups(num.instance_name)
    except EvolutionAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch WhatsApp groups: {exc}") from exc
    return {"groups": groups}


@router.get("/api/portal/{location_id}/numbers/{number_id}/qr")
async def get_portal_number_qr(location_id: str, number_id: int, db: Session = Depends(get_db)):
    settings = get_settings()
    num = (
        db.query(GHLNumber)
        .filter(GHLNumber.id == number_id, GHLNumber.location_id == location_id)
        .first()
    )
    if not num:
        raise HTTPException(status_code=404, detail="Number not found.")

    evolution = EvolutionClient()
    try:
        qr_data = await evolution.connect_instance(num.instance_name)
    except EvolutionAPIError as exc:
        if "404" in str(exc):
            await evolution.create_instance(num.instance_name)
            webhook_url = (
                f"{settings.normalized_base_url}/webhooks/evolution/{num.instance_name}"
                f"?secret={settings.webhook_secret}"
            )
            await evolution.set_webhook(num.instance_name, webhook_url)
            qr_data = await evolution.connect_instance(num.instance_name)
        else:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "instance_name": num.instance_name,
        "base64": extract_qr_base64(qr_data),
        "pairingCode": qr_data.get("pairingCode"),
    }


@router.post("/api/portal/{location_id}/numbers/{number_id}/logout")
async def logout_portal_number(location_id: str, number_id: int, db: Session = Depends(get_db)):
    num = (
        db.query(GHLNumber)
        .filter(GHLNumber.id == number_id, GHLNumber.location_id == location_id)
        .first()
    )
    if not num:
        raise HTTPException(status_code=404, detail="Number not found.")

    evolution = EvolutionClient()
    await evolution.logout_instance(num.instance_name)
    num.wa_status = "close"
    if num.is_primary:
        loc = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
        if loc:
            loc.wa_status = "close"
    db.commit()
    return {"status": "logged_out", "instance_name": num.instance_name}


# ---------- Backward-compatible Single-Number Endpoints ----------

@router.get("/api/status/{location_id}")
async def get_status(location_id: str, db: Session = Depends(get_db)):
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="Location not installed.")

    evolution = EvolutionClient()
    try:
        state_resp = await evolution.get_connection_state(location.instance_name)
        instance_info = state_resp.get("instance") or state_resp
        state = instance_info.get("state") or "close"
        location.wa_status = str(state)
        owner_phone = extract_owner_phone(state_resp)
        if owner_phone:
            location.phone_number = owner_phone
        db.commit()
    except EvolutionAPIError as exc:
        logger.warning("Could not fetch connectionState for %s: %s", location.instance_name, exc)
        state = location.wa_status

    return {
        "location_id": location.location_id,
        "instance_name": location.instance_name,
        "state": state,
        "phone_number": location.phone_number,
    }


@router.get("/api/qr/{location_id}")
async def get_qr(location_id: str, db: Session = Depends(get_db)):
    settings = get_settings()
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="Location not installed.")

    evolution = EvolutionClient()
    try:
        qr_data = await evolution.connect_instance(location.instance_name)
    except EvolutionAPIError as exc:
        if "404" in str(exc):
            await evolution.create_instance(location.instance_name)
            webhook_url = (
                f"{settings.normalized_base_url}/webhooks/evolution/{location.instance_name}"
                f"?secret={settings.webhook_secret}"
            )
            await evolution.set_webhook(location.instance_name, webhook_url)
            qr_data = await evolution.connect_instance(location.instance_name)
        else:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "instance_name": location.instance_name,
        "base64": extract_qr_base64(qr_data),
        "code": qr_data.get("code"),
        "pairingCode": qr_data.get("pairingCode"),
    }


@router.post("/api/logout/{location_id}")
async def logout_whatsapp(location_id: str, db: Session = Depends(get_db)):
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="Location not installed.")

    evolution = EvolutionClient()
    try:
        await evolution.logout_instance(location.instance_name)
    except EvolutionAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    location.wa_status = "close"
    db.commit()
    return {"status": "logged_out", "instance_name": location.instance_name}
