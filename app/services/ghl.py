import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import GHLLocation
from app.services.error_log import record_error

logger = logging.getLogger(__name__)


class GHLAPIError(Exception):
    """Raised when GoHighLevel API returns an error."""


class GHLClient:
    """Async client for GoHighLevel API v2 (OAuth, Contacts, Conversations)."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.base_url = self.settings.ghl_api_base_url.rstrip("/")

    async def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict[str, Any]:
        """Exchange OAuth authorization code for access & refresh tokens."""
        data = {
            "client_id": self.settings.ghl_client_id,
            "client_secret": self.settings.ghl_client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "user_type": "Location",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self.base_url}/oauth/token",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code >= 400:
            raise GHLAPIError(f"OAuth token exchange failed ({resp.status_code}): {resp.text}")
        return resp.json()

    async def get_valid_access_token(
        self,
        db: Session,
        location: GHLLocation,
        force_refresh: bool = False,
    ) -> str:
        """Return a valid access token, refreshing it automatically if expired/expiring or forced."""
        now = datetime.now(timezone.utc)
        expires_at = location.token_expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if not force_refresh and expires_at > now + timedelta(minutes=5):
            return location.access_token

        logger.info("Refreshing GHL OAuth token for location %s (force=%s)", location.location_id, force_refresh)
        data = {
            "client_id": self.settings.ghl_client_id,
            "client_secret": self.settings.ghl_client_secret,
            "grant_type": "refresh_token",
            "refresh_token": location.refresh_token,
            "user_type": "Location",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self.base_url}/oauth/token",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code >= 400:
            record_error(
                "ghl_oauth",
                f"Token refresh failed: {resp.text}",
                instance_name=location.instance_name,
                status_code=resp.status_code,
            )
            raise GHLAPIError(f"OAuth refresh failed ({resp.status_code}): {resp.text}")

        token_data = resp.json()
        location.access_token = token_data["access_token"]
        location.refresh_token = token_data.get("refresh_token", location.refresh_token)
        expires_in = int(token_data.get("expires_in", 86400))
        location.token_expires_at = now + timedelta(seconds=expires_in)
        db.commit()
        db.refresh(location)
        return location.access_token

    async def _authed_request(
        self,
        db: Session,
        location: GHLLocation,
        method: str,
        path: str,
        json: Optional[dict[str, Any]] = None,
        suppress_error_log: bool = False,
    ) -> dict[str, Any]:
        token = await self.get_valid_access_token(db, location)
        headers = {
            "Authorization": f"Bearer {token}",
            "Version": self.settings.ghl_api_version,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.request(method, f"{self.base_url}{path}", headers=headers, json=json)

        # If GHL returned 401 (e.g. Invalid JWT / revoked early), force refresh once and retry
        if resp.status_code == 401:
            logger.warning("GHL returned 401 on %s %s; forcing token refresh and retrying once.", method, path)
            token = await self.get_valid_access_token(db, location, force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.request(method, f"{self.base_url}{path}", headers=headers, json=json)

        if resp.status_code >= 400:
            if not suppress_error_log:
                logger.error("GHL API error %s %s -> %s: %s", method, path, resp.status_code, resp.text)
                record_error(
                    "ghl",
                    f"{method} {path}: {resp.text}",
                    instance_name=location.instance_name,
                    status_code=resp.status_code,
                )
            raise GHLAPIError(f"GHL API {resp.status_code}: {resp.text}")
        return resp.json() if resp.text else {}

    async def upload_media_file(
        self,
        db: Session,
        location: GHLLocation,
        filename: str,
        content_bytes: bytes,
        content_type: str = "application/octet-stream",
    ) -> Optional[str]:
        """Upload a file directly to GHL Media Storage and return its permanent URL."""
        token = await self.get_valid_access_token(db, location)
        headers = {
            "Authorization": f"Bearer {token}",
            "Version": self.settings.ghl_api_version,
        }
        files = {"file": (filename, content_bytes, content_type)}
        data = {"name": filename}
        url = f"{self.base_url}/medias/upload-file"

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, files=files, data=data)

        if resp.status_code == 401:
            token = await self.get_valid_access_token(db, location, force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, headers=headers, files=files, data=data)

        if resp.status_code >= 400:
            logger.warning("GHL /medias/upload-file failed -> %s: %s", resp.status_code, resp.text)
            record_error(
                "ghl",
                f"POST /medias/upload-file: {resp.text}",
                instance_name=location.instance_name,
                status_code=resp.status_code,
            )
            return None

        payload = resp.json() if resp.text else {}
        return payload.get("url") or (payload.get("file") or {}).get("url")

    async def upsert_contact(
        self,
        db: Session,
        location: GHLLocation,
        phone: str,
        name: Optional[str] = None,
    ) -> str:
        """Find or create a contact in GHL by phone number and return contactId."""
        formatted_phone = phone if phone.startswith("+") else f"+{phone}"
        payload: dict[str, Any] = {
            "locationId": location.location_id,
            "phone": formatted_phone,
        }
        if name:
            payload["name"] = name

        result = await self._authed_request(db, location, "POST", "/contacts/upsert", json=payload)
        contact = result.get("contact") or result
        contact_id = contact.get("id")
        if not contact_id:
            raise GHLAPIError(f"GHL upsert contact did not return an id: {result}")
        return contact_id

    async def get_contact(self, db: Session, location: GHLLocation, contact_id: str) -> dict[str, Any]:
        """Fetch a contact record from GHL (used if outbound webhook omits phone)."""
        result = await self._authed_request(db, location, "GET", f"/contacts/{contact_id}")
        return result.get("contact") or result

    async def get_conversation(self, db: Session, location: GHLLocation, conversation_id: str) -> dict[str, Any]:
        """Fetch a conversation record from GHL to resolve contactId."""
        result = await self._authed_request(db, location, "GET", f"/conversations/{conversation_id}")
        return result.get("conversation") or result

    async def find_unique_contact_by_name(
        self,
        db: Session,
        location: GHLLocation,
        name: str,
    ) -> Optional[str]:
        """
        Search GHL contacts by name and return contactId ONLY if there is
        a single unambiguous exact name match (prevents @lid duplicate contacts).
        """
        clean_name = " ".join(name.strip().split())
        if len(clean_name) < 2:
            return None

        from urllib.parse import quote
        result = await self._authed_request(
            db,
            location,
            "GET",
            f"/contacts/?locationId={quote(location.location_id)}&query={quote(clean_name)}&limit=10",
        )
        contacts = result.get("contacts") or []
        target_lower = clean_name.lower()

        exact_matches = []
        for c in contacts:
            full = " ".join(
                part for part in [c.get("firstName") or "", c.get("lastName") or ""] if part
            ).strip()
            cname = (c.get("contactName") or c.get("name") or full or "").strip()
            if cname.lower() == target_lower and c.get("id"):
                exact_matches.append(c["id"])

        return exact_matches[0] if len(exact_matches) == 1 else None

    async def add_contact_tags(
        self,
        db: Session,
        location: GHLLocation,
        contact_id: str,
        tags: list[str],
    ) -> dict[str, Any]:
        """Append tags to a GHL contact without overwriting existing tags."""
        return await self._authed_request(
            db,
            location,
            "POST",
            f"/contacts/{contact_id}/tags",
            json={"tags": tags},
        )

    async def send_inbound_message(
        self,
        db: Session,
        location: GHLLocation,
        contact_id: str,
        message: str,
        attachments: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Push an incoming WhatsApp message into GHL Conversations as SMS/Custom Provider."""
        primary_type = (self.settings.ghl_conversation_provider_type or "SMS").strip() or "SMS"
        fallback_type = "Custom" if primary_type == "SMS" else "SMS"

        payload: dict[str, Any] = {
            "type": primary_type,
            "direction": "inbound",
            "contactId": contact_id,
            "conversationProviderId": self.settings.ghl_conversation_provider_id,
            "message": message,
        }
        if attachments:
            payload["attachments"] = attachments

        try:
            return await self._authed_request(
                db,
                location,
                "POST",
                "/conversations/messages/inbound",
                json=payload,
                suppress_error_log=True,
            )
        except GHLAPIError as exc:
            if "400" in str(exc) or "422" in str(exc):
                payload["type"] = fallback_type
                return await self._authed_request(
                    db,
                    location,
                    "POST",
                    "/conversations/messages/inbound",
                    json=payload,
                )
            record_error(
                "ghl",
                f"POST /conversations/messages/inbound: {exc}",
                instance_name=location.instance_name,
            )
            raise

    async def log_outbound_message(
        self,
        db: Session,
        location: GHLLocation,
        contact_id: str,
        message: str,
        attachments: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Log an outbound workflow/custom-action message into GHL Conversations."""
        primary_type = (self.settings.ghl_conversation_provider_type or "SMS").strip() or "SMS"
        fallback_type = "Custom" if primary_type == "SMS" else "SMS"

        payload: dict[str, Any] = {
            "type": primary_type,
            "contactId": contact_id,
            "conversationProviderId": self.settings.ghl_conversation_provider_id,
            "message": message,
        }
        if attachments:
            payload["attachments"] = attachments

        try:
            return await self._authed_request(
                db,
                location,
                "POST",
                "/conversations/messages",
                json=payload,
                suppress_error_log=True,
            )
        except GHLAPIError as exc:
            if "400" in str(exc) or "422" in str(exc):
                payload["type"] = fallback_type
                return await self._authed_request(
                    db,
                    location,
                    "POST",
                    "/conversations/messages",
                    json=payload,
                )
            record_error(
                "ghl",
                f"POST /conversations/messages: {exc}",
                instance_name=location.instance_name,
            )
            raise
