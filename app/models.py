from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class GHLLocation(Base):
    """Stores a GoHighLevel Sub-account, OAuth tokens, and subscription limits."""

    __tablename__ = "ghl_locations"

    id = Column(Integer, primary_key=True, index=True)
    location_id = Column(String(128), unique=True, index=True, nullable=False)
    company_id = Column(String(128), nullable=True)

    access_token = Column(Text, nullable=False)
    refresh_token = Column(Text, nullable=False)
    token_expires_at = Column(DateTime(timezone=True), nullable=False)

    instance_name = Column(String(160), unique=True, index=True, nullable=False)
    wa_status = Column(String(64), default="close", nullable=False)
    phone_number = Column(String(64), nullable=True)

    is_active = Column(Boolean, default=True, nullable=False)
    max_numbers = Column(Integer, default=1, nullable=False)
    plan_name = Column(String(64), default="Standard", nullable=False)
    billing_cycle = Column(String(32), default="monthly", nullable=False)
    subscription_expires_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class GHLNumber(Base):
    """Represents a WhatsApp number/instance attached to a GHL Location."""

    __tablename__ = "ghl_numbers"

    id = Column(Integer, primary_key=True, index=True)
    location_id = Column(String(128), index=True, nullable=False)
    instance_name = Column(String(160), unique=True, index=True, nullable=False)
    label = Column(String(64), default="Main", nullable=False)
    wa_status = Column(String(64), default="close", nullable=False)
    phone_number = Column(String(64), nullable=True)
    default_tags = Column(Text, default="", nullable=False)
    allow_groups = Column(Boolean, default=False, nullable=False)
    is_primary = Column(Boolean, default=False, nullable=False)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class LidMapping(Base):
    """Maps a @lid privacy user ID to its full WhatsApp @lid JID and GHL Contact ID."""

    __tablename__ = "lid_mappings"

    id = Column(Integer, primary_key=True, index=True)
    instance_name = Column(String(160), index=True, nullable=False)
    lid_digits = Column(String(64), index=True, nullable=False)
    lid_jid = Column(String(128), nullable=False)
    ghl_contact_id = Column(String(128), index=True, nullable=True)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


class ContactRoute(Base):
    """Remembers the last WhatsApp instance used for a GHL contact (multi-number routing)."""

    __tablename__ = "contact_routes"

    id = Column(Integer, primary_key=True, index=True)
    location_id = Column(String(128), index=True, nullable=False)
    ghl_contact_id = Column(String(128), index=True, nullable=False)
    instance_name = Column(String(160), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)
