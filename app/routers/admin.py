from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import GHLLocation, GHLNumber
from app.services.error_log import clear_errors, get_errors
from app.services.evolution import EvolutionClient

router = APIRouter(prefix="/v1/admin", tags=["GHL Admin"])


def require_admin(x_admin_key: str = Header(..., alias="X-Admin-Key")):
    settings = get_settings()
    if not settings.admin_api_key or x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=403, detail="Invalid X-Admin-Key.")


@router.get("/overview", dependencies=[Depends(require_admin)])
def admin_overview(db: Session = Depends(get_db)):
    ghl_locations = db.query(GHLLocation).order_by(GHLLocation.id.desc()).all()
    ghl_numbers = db.query(GHLNumber).all()
    open_ghl_nums = sum(1 for n in ghl_numbers if n.wa_status == "open")

    return {
        "stats": {
            "ghl_locations_count": len(ghl_locations),
            "connected_numbers": open_ghl_nums,
        },
        "ghl_locations": [
            {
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
            for g in ghl_locations
        ],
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
