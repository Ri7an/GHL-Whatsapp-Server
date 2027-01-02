from datetime import datetime, timezone
import logging
from sqlalchemy.orm import Session

from app.models import ContactRoute, CustomerUser, GHLLocation, GHLNumber, LidMapping, PlatformSettings
from app.services.evolution import EvolutionAPIError, EvolutionClient

logger = logging.getLogger(__name__)


def get_or_create_platform_settings(db: Session) -> PlatformSettings:
    """Return the singleton PlatformSettings row, creating defaults if missing."""
    ps = db.query(PlatformSettings).first()
    if not ps:
        ps = PlatformSettings()
        db.add(ps)
        db.commit()
        db.refresh(ps)
    return ps


def is_subscription_valid(location: GHLLocation) -> bool:
    """Return True if the sub-account is active and within its trial/paid expiry."""
    if not location.is_active:
        return False
    exp = location.subscription_expires_at
    if exp is None:
        return True
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp > datetime.now(timezone.utc)


def has_active_agency_plan(customer: CustomerUser) -> bool:
    """Return True if the customer has an active flexible Agency sub-account quota."""
    if not customer or (customer.agency_max_locations or 0) <= 0:
        return False
    exp = customer.agency_expires_at
    if exp is None:
        return True
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp > datetime.now(timezone.utc)


def check_agency_quota_available(
    db: Session,
    customer: CustomerUser,
    excluding_location_id: str | None = None,
) -> tuple[bool, int, int]:
    """
    Check if a customer with an Agency quota can connect another GHL sub-account.
    Returns (allowed, used_count, max_locations).
    """
    max_locs = int(customer.agency_max_locations or 0)
    if max_locs <= 0:
        return True, 0, 0

    query = db.query(GHLLocation).filter(GHLLocation.customer_id == customer.id)
    if excluding_location_id:
        query = query.filter(GHLLocation.location_id != excluding_location_id)
    used = query.count()
    return used < max_locs, used, max_locs


def apply_agency_plan_to_location(customer: CustomerUser, location: GHLLocation) -> None:
    """Sync the customer's negotiated Agency plan limits and expiry onto a GHLLocation."""
    if not has_active_agency_plan(customer):
        return
    location.plan_name = (customer.agency_plan_name or "Agency").strip() or "Agency"
    location.billing_cycle = "agency"
    location.max_numbers = max(1, int(customer.agency_numbers_per_location or 3))
    location.subscription_expires_at = customer.agency_expires_at
    location.is_active = True


def get_plan_capabilities(location: GHLLocation) -> dict[str, bool]:
    """
    Determine feature gating per plan:
    - Starter (1 number): 1-on-1 GHL Conversations & Workflows only.
    - Trial / Growth (3 numbers) / Agency (10 numbers): Auto-Tags, Groups, Smart Multi-Number Routing.
    """
    plan = (location.plan_name or "Standard").strip().lower()
    is_starter = plan == "starter" and (location.max_numbers or 1) <= 1
    return {
        "allow_auto_tags": not is_starter,
        "allow_groups": not is_starter,
        "allow_smart_routing": not is_starter,
    }


def get_plans_catalog(ps: PlatformSettings) -> list[dict]:
    """Return the available paid plans configured in PlatformSettings."""
    currency = (ps.paymob_currency or "EGP").upper()
    return [
        {
            "key": "starter",
            "name": "Starter",
            "price": ps.starter_price,
            "currency": currency,
            "max_numbers": 1,
            "days": 30,
            "features": [
                "1 WhatsApp Number (Instant QR)",
                "No Templates or Meta Approval Needed",
                "Unlimited Two-Way GHL Conversations",
                "Send Automated Messages via GHL Workflows",
            ],
        },
        {
            "key": "growth",
            "name": "Growth",
            "price": ps.growth_price,
            "currency": currency,
            "max_numbers": 3,
            "days": 30,
            "features": [
                "Up to 3 WhatsApp Numbers",
                "Per-Number Auto-Tags (Sales, Support, VIP)",
                "WhatsApp Group Messaging Sync",
                "Smart Multi-Number Reply Routing",
                "No Templates or Meta Approval Needed",
            ],
        },
        {
            "key": "agency",
            "name": "Agency",
            "price": ps.agency_price,
            "currency": currency,
            "max_numbers": 10,
            "days": 30,
            "features": [
                "Up to 10 WhatsApp Numbers",
                "Everything in Growth + Groups & Auto-Tags",
                "Multi-Department Team Routing",
                "No Templates or Meta Approval Needed",
                "Priority Support & High-Scale Setup",
            ],
        },
    ]


async def cleanup_ghl_location(db: Session, location_id: str) -> dict:
    """Disconnect & delete all WhatsApp instances and DB records for a GHL location."""
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    numbers = db.query(GHLNumber).filter(GHLNumber.location_id == location_id).all()

    instance_names = {n.instance_name for n in numbers if n.instance_name}
    if location and location.instance_name:
        instance_names.add(location.instance_name)

    evo = EvolutionClient()
    deleted_instances: list[str] = []
    for inst in instance_names:
        try:
            await evo.delete_instance(inst)
            deleted_instances.append(inst)
        except EvolutionAPIError as exc:
            logger.warning("Failed deleting wa-engine instance %s during cleanup: %s", inst, exc)

    if instance_names:
        db.query(LidMapping).filter(LidMapping.instance_name.in_(instance_names)).delete(synchronize_session=False)
    db.query(ContactRoute).filter(ContactRoute.location_id == location_id).delete(synchronize_session=False)
    db.query(GHLNumber).filter(GHLNumber.location_id == location_id).delete(synchronize_session=False)
    if location:
        db.delete(location)
    db.commit()

    return {"status": "cleaned", "location_id": location_id, "deleted_instances": deleted_instances}
