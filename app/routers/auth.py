from datetime import datetime, timedelta, timezone
import logging
from typing import Optional
from urllib.parse import urlencode
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import CustomerUser, GHLLocation
from app.routers.customer import CUSTOMER_COOKIE, get_customer_id_from_cookie
from app.services.evolution import EvolutionAPIError, EvolutionClient
from app.services.ghl import GHLAPIError, GHLClient
from app.services.subscription import (
    apply_agency_plan_to_location,
    check_agency_quota_available,
    get_or_create_platform_settings,
    has_active_agency_plan,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["GHL OAuth"])

GHL_SCOPES = " ".join(
    [
        "conversations.readonly",
        "conversations.write",
        "conversations/message.readonly",
        "conversations/message.write",
        "contacts.readonly",
        "contacts.write",
        "locations.readonly",
        "medias.write",
    ]
)


@router.get("/install")
async def install_app(
    cust_cookie: Optional[str] = Cookie(default=None, alias=CUSTOMER_COOKIE),
    db: Session = Depends(get_db),
):
    """Redirect the agency/location admin to GoHighLevel OAuth consent screen (requires customer login)."""
    customer_id = get_customer_id_from_cookie(cust_cookie)
    if not customer_id:
        return RedirectResponse(url="/signup?next=/auth/install", status_code=302)

    customer = db.query(CustomerUser).filter(CustomerUser.id == customer_id).first()
    if customer and (customer.agency_max_locations or 0) > 0:
        allowed, used, max_locs = check_agency_quota_available(db, customer)
        if not allowed:
            return RedirectResponse(url=f"/app?agency_limit=1&used={used}&max={max_locs}", status_code=302)

    settings = get_settings()
    if not settings.ghl_client_id:
        raise HTTPException(status_code=500, detail="GHL_CLIENT_ID is not configured.")

    redirect_uri = f"{settings.normalized_base_url}/auth/callback"
    params = urlencode(
        {
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "client_id": settings.ghl_client_id,
            "scope": GHL_SCOPES,
        }
    )
    auth_url = f"https://marketplace.gohighlevel.com/oauth/chooselocation?{params}"
    return RedirectResponse(url=auth_url)


@router.get("/callback")
async def oauth_callback(
    code: str = Query(...),
    cust_cookie: Optional[str] = Cookie(default=None, alias=CUSTOMER_COOKIE),
    db: Session = Depends(get_db),
):
    """
    Handle GHL OAuth callback:
    1. Exchange code for tokens & save GHLLocation.
    2. Provision Evolution instance `ghl_{locationId}`.
    3. Configure per-instance webhook ONLY (never touches global webhook).
    4. Redirect to `/connect?locationId=...` for immediate QR scan.
    """
    settings = get_settings()
    redirect_uri = f"{settings.normalized_base_url}/auth/callback"
    ghl = GHLClient()

    try:
        token_data = await ghl.exchange_code_for_token(code=code, redirect_uri=redirect_uri)
    except GHLAPIError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    location_id = token_data.get("locationId")
    if not location_id:
        raise HTTPException(status_code=400, detail="OAuth response did not include locationId.")

    instance_name = f"{settings.instance_prefix}{location_id}"
    expires_in = int(token_data.get("expires_in", 86400))
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

    customer_id = get_customer_id_from_cookie(cust_cookie)
    customer = (
        db.query(CustomerUser).filter(CustomerUser.id == customer_id).first()
        if customer_id
        else None
    )
    if customer and (customer.agency_max_locations or 0) > 0:
        allowed, used, max_locs = check_agency_quota_available(db, customer, excluding_location_id=location_id)
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Agency sub-account limit reached ({used}/{max_locs}). Contact support to upgrade your quota.",
            )

    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if location:
        location.access_token = token_data["access_token"]
        location.refresh_token = token_data["refresh_token"]
        location.token_expires_at = expires_at
        location.company_id = token_data.get("companyId", location.company_id)
        location.instance_name = instance_name
        if customer_id and not location.customer_id:
            location.customer_id = customer_id
        if customer and has_active_agency_plan(customer):
            apply_agency_plan_to_location(customer, location)
    else:
        ps = get_or_create_platform_settings(db)
        trial_days = max(1, int(ps.trial_days or 7))
        location = GHLLocation(
            location_id=location_id,
            company_id=token_data.get("companyId"),
            customer_id=customer_id,
            access_token=token_data["access_token"],
            refresh_token=token_data["refresh_token"],
            token_expires_at=expires_at,
            instance_name=instance_name,
            wa_status="connecting",
            plan_name="Trial",
            billing_cycle="trial",
            max_numbers=1,
            subscription_expires_at=datetime.now(timezone.utc) + timedelta(days=trial_days),
        )
        if customer and has_active_agency_plan(customer):
            apply_agency_plan_to_location(customer, location)
        db.add(location)

    db.commit()
    db.refresh(location)

    # Provision Evolution instance & per-instance webhook
    evolution = EvolutionClient()
    try:
        await evolution.create_instance(instance_name)
    except EvolutionAPIError as exc:
        # Instance may already exist if the user is re-installing the app
        if "already" not in str(exc).lower() and "409" not in str(exc):
            logger.warning("Instance creation warning for %s: %s", instance_name, exc)

    webhook_url = (
        f"{settings.normalized_base_url}/webhooks/evolution/{instance_name}"
        f"?secret={settings.webhook_secret}"
    )
    try:
        await evolution.set_webhook(instance_name, webhook_url)
    except EvolutionAPIError as exc:
        logger.error("Failed to set per-instance webhook for %s: %s", instance_name, exc)

    return RedirectResponse(url=f"/connect?locationId={location_id}")
