from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.models import GHLLocation, PlatformSettings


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
                "Unlimited Two-Way Messaging",
                "Auto-Apply Contact Tags",
                "GHL Conversations & Workflows Sync",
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
                "No Templates or Meta Approval Needed",
                "WhatsApp Group Messaging Sync",
                "Smart Multi-Number Reply Routing",
                "Per-Number Custom Auto-Tags",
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
                "Everything in Growth + Groups",
                "Custom Sender Selection in Workflows",
                "No Templates or Meta Approval Needed",
                "Priority Support & High Volume",
            ],
        },
    ]
