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
    customer_id = Column(Integer, index=True, nullable=True)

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
    allowed_group_jids = Column(Text, default="", nullable=False)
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


class PlatformSettings(Base):
    """Singleton-style platform settings for Paymob billing & trial configuration."""

    __tablename__ = "platform_settings"

    id = Column(Integer, primary_key=True, index=True)
    paymob_enabled = Column(Boolean, default=False, nullable=False)
    paymob_api_key = Column(Text, default="", nullable=False)
    paymob_integration_id = Column(String(128), default="", nullable=False)
    paymob_iframe_id = Column(String(128), default="", nullable=False)
    paymob_hmac_secret = Column(String(256), default="", nullable=False)
    paymob_currency = Column(String(16), default="EGP", nullable=False)

    kashier_enabled = Column(Boolean, default=False, nullable=False)
    kashier_merchant_id = Column(String(128), default="", nullable=False)
    kashier_api_key = Column(String(256), default="", nullable=False)
    kashier_mode = Column(String(16), default="test", nullable=False)

    smtp_enabled = Column(Boolean, default=False, nullable=False)
    smtp_host = Column(String(160), default="", nullable=False)
    smtp_port = Column(Integer, default=587, nullable=False)
    smtp_user = Column(String(160), default="", nullable=False)
    smtp_password = Column(String(256), default="", nullable=False)
    smtp_from_email = Column(String(160), default="", nullable=False)
    wa_otp_enabled = Column(Boolean, default=False, nullable=False)

    trial_days = Column(Integer, default=7, nullable=False)
    starter_price = Column(Integer, default=1000, nullable=False)
    growth_price = Column(Integer, default=2000, nullable=False)
    agency_price = Column(Integer, default=3000, nullable=False)

    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class CustomerUser(Base):
    """Registered SaaS customer account (with email OTP verification)."""

    __tablename__ = "customer_users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), nullable=False)
    email = Column(String(180), unique=True, index=True, nullable=False)
    phone = Column(String(64), nullable=False)
    password_hash = Column(String(256), nullable=False)
    is_verified = Column(Boolean, default=False, nullable=False)
    otp_code = Column(String(16), nullable=True)
    otp_expires_at = Column(DateTime(timezone=True), nullable=True)
    agency_plan_name = Column(String(64), default="", nullable=False)
    agency_max_locations = Column(Integer, default=0, nullable=False)
    agency_numbers_per_location = Column(Integer, default=3, nullable=False)
    agency_expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
