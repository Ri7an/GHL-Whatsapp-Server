import logging
from typing import Any, Optional
import httpx

from app.config import get_settings
from app.services.error_log import record_error

logger = logging.getLogger(__name__)


class EvolutionAPIError(Exception):
    """Raised when Evolution API returns an unexpected error."""


class EvolutionClient:
    """Async client for the shared Evolution API server on Railway."""

    def __init__(self) -> None:
        settings = get_settings()
        self.base_url = settings.normalized_evolution_url
        self.api_key = settings.evolution_api_key
        self.headers = {
            "apikey": self.api_key,
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json: Optional[dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        if not self.base_url or not self.api_key:
            raise EvolutionAPIError("EVOLUTION_API_URL or EVOLUTION_API_KEY is not configured.")

        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.request(method, url, headers=self.headers, json=json)
        except httpx.RequestError as exc:
            logger.error("Evolution API request failed %s %s: %s", method, path, exc)
            record_error("evolution", f"{method} {path}: {exc.__class__.__name__}: {exc}", status_code=504)
            raise EvolutionAPIError(f"Evolution API unreachable/timeout: {exc.__class__.__name__}") from exc

        if response.status_code >= 400:
            logger.error("Evolution API error %s %s -> %s: %s", method, path, response.status_code, response.text)
            record_error("evolution", f"{method} {path}: {response.text}", status_code=response.status_code)
            raise EvolutionAPIError(f"Evolution API {response.status_code}: {response.text}")

        if not response.text:
            return {}
        return response.json()

    async def create_instance(self, instance_name: str) -> dict[str, Any]:
        """Create a WHATSAPP-BAILEYS instance with QR code enabled."""
        payload = {
            "instanceName": instance_name,
            "integration": "WHATSAPP-BAILEYS",
            "qrcode": True,
        }
        return await self._request("POST", "/instance/create", json=payload)

    async def connect_instance(self, instance_name: str) -> dict[str, Any]:
        """Fetch QR code / pairing info for an instance."""
        return await self._request("GET", f"/instance/connect/{instance_name}")

    async def get_connection_state(self, instance_name: str) -> dict[str, Any]:
        """Check current WhatsApp connection state for an instance."""
        return await self._request("GET", f"/instance/connectionState/{instance_name}")

    async def set_webhook(self, instance_name: str, webhook_url: str) -> dict[str, Any]:
        """
        Configure per-instance webhook ONLY (never touches global webhook).
        Supports both Evolution v2 nested payload and v1 flat payload.
        """
        events = ["MESSAGES_UPSERT", "MESSAGES_UPDATE", "CONNECTION_UPDATE"]
        v2_payload = {
            "webhook": {
                "enabled": True,
                "url": webhook_url,
                "webhookByEvents": False,
                "webhookBase64": False,
                "events": events,
            }
        }
        try:
            return await self._request("POST", f"/webhook/set/{instance_name}", json=v2_payload)
        except EvolutionAPIError as exc:
            # Fallback for Evolution v1 flat webhook schema
            if "400" in str(exc) or "422" in str(exc):
                v1_payload = {
                    "enabled": True,
                    "url": webhook_url,
                    "webhook_by_events": False,
                    "webhook_base64": False,
                    "events": events,
                }
                return await self._request("POST", f"/webhook/set/{instance_name}", json=v1_payload)
            raise

    async def logout_instance(self, instance_name: str) -> dict[str, Any]:
        """Log out / disconnect the WhatsApp session for an instance."""
        return await self._request("DELETE", f"/instance/logout/{instance_name}")

    async def resolve_lid_to_phone(self, instance_name: str, lid_jid: str) -> Optional[str]:
        """
        Best-effort lookup in Evolution API to resolve a @lid JID to a real phone number
        via /chat/findContacts or /chat/findChats (called only once per unknown @lid).
        """
        lid_digits = lid_jid.split("@")[0].split(":")[0]
        for path, body in (
            (f"/chat/findContacts/{instance_name}", {"where": {"id": lid_jid}}),
            (f"/chat/findChats/{instance_name}", {}),
        ):
            try:
                data = await self._request("POST", path, json=body, timeout=5.0)
            except EvolutionAPIError:
                continue

            items = data if isinstance(data, list) else data.get("contacts") or data.get("chats") or []
            if not isinstance(items, list):
                continue

            for item in items:
                if not isinstance(item, dict):
                    continue
                item_ids = {
                    str(item.get("id") or ""),
                    str(item.get("remoteJid") or ""),
                    str(item.get("lid") or ""),
                }
                if lid_jid not in item_ids and not any(x.startswith(f"{lid_digits}@") for x in item_ids):
                    continue

                for candidate in (
                    item.get("remoteJidAlt"),
                    item.get("phone"),
                    item.get("owner"),
                    item.get("remoteJid"),
                    item.get("id"),
                ):
                    if not candidate:
                        continue
                    cand_str = str(candidate)
                    if cand_str.endswith("@s.whatsapp.net") or cand_str.isdigit():
                        digits = "".join(ch for ch in cand_str.split("@")[0] if ch.isdigit())
                        if digits and digits != lid_digits:
                            return digits
        return None

    async def lookup_phone_lid(self, instance_name: str, phone: str) -> Optional[str]:
        """
        Best-effort lookup via Evolution /chat/whatsappNumbers to capture a contact's @lid
        at outbound send time so future @lid replies map to the same GHL contact.
        """
        clean_number = normalize_phone_for_whatsapp(phone)
        if not clean_number or "@" in clean_number:
            return None
        try:
            data = await self._request(
                "POST",
                f"/chat/whatsappNumbers/{instance_name}",
                json={"numbers": [clean_number]},
                timeout=5.0,
            )
        except EvolutionAPIError:
            return None

        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            for field in ("lid", "jid", "remoteJid"):
                val = str(item.get(field) or "")
                if val.endswith("@lid"):
                    return val
        return None

    async def delete_instance(self, instance_name: str) -> dict[str, Any]:
        """Permanently delete an instance from Evolution API."""
        return await self._request("DELETE", f"/instance/delete/{instance_name}")

    async def fetch_groups(self, instance_name: str) -> list[dict[str, Any]]:
        """Fetch participating WhatsApp groups for a connected instance."""
        data = await self._request("GET", f"/group/fetchAll/{instance_name}", timeout=15.0)
        return data if isinstance(data, list) else []

    async def send_text(self, instance_name: str, number: str, text: str) -> dict[str, Any]:
        """Send a plain text message via Evolution API (supports v2 & v1 schemas)."""
        clean_number = normalize_phone_for_whatsapp(number)
        v2_payload = {
            "number": clean_number,
            "text": text,
        }
        try:
            return await self._request("POST", f"/message/sendText/{instance_name}", json=v2_payload)
        except EvolutionAPIError as exc:
            if "textMessage" in str(exc):
                v1_payload = {
                    "number": clean_number,
                    "textMessage": {"text": text},
                }
                return await self._request("POST", f"/message/sendText/{instance_name}", json=v1_payload)
            raise

    async def send_media(
        self,
        instance_name: str,
        number: str,
        media_url: str,
        mediatype: str = "document",
        caption: str = "",
        file_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Send a media attachment (image, video, audio, document) via Evolution API."""
        clean_number = normalize_phone_for_whatsapp(number)
        payload: dict[str, Any] = {
            "number": clean_number,
            "mediatype": mediatype,
            "media": media_url,
            "caption": caption,
        }
        if file_name:
            payload["fileName"] = file_name
        return await self._request("POST", f"/message/sendMedia/{instance_name}", json=payload)

    async def download_engine_media(self, media_id: str) -> tuple[bytes, str, str]:
        """Fetch a temporarily cached inbound media buffer from wa-engine."""
        if not self.base_url or not self.api_key:
            raise EvolutionAPIError("EVOLUTION_API_URL or EVOLUTION_API_KEY is not configured.")
        url = f"{self.base_url}/media/{media_id}"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.get(url, headers={"apikey": self.api_key})
        except httpx.RequestError as exc:
            raise EvolutionAPIError(f"Media fetch failed: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise EvolutionAPIError(f"Media {resp.status_code}: {resp.text}")
        content_type = resp.headers.get("content-type", "application/octet-stream")
        disposition = resp.headers.get("content-disposition", "")
        return resp.content, content_type, disposition


def normalize_phone_for_whatsapp(phone: str) -> str:
    """Strip +, spaces, and dashes and normalize KSA/Egypt/international numbers. Preserves @lid/@s.whatsapp.net JIDs."""
    if phone.endswith("@lid") or phone.endswith("@s.whatsapp.net"):
        return phone
    if "@" in phone:
        return phone.split("@")[0]
    digits = "".join(ch for ch in phone if ch.isdigit())
    if digits.startswith("05") and len(digits) == 10:
        return "966" + digits[1:]
    if digits.startswith("5") and len(digits) == 9:
        return "966" + digits
    if digits.startswith("01") and len(digits) == 11:
        return "20" + digits[1:]
    if digits.startswith("00"):
        return digits[2:]
    return digits


def extract_qr_base64(data: dict[str, Any]) -> Optional[str]:
    """Extract QR base64 from either Evolution v2 /instance/connect or /instance/create."""
    if data.get("base64"):
        return str(data["base64"])
    qrcode = data.get("qrcode")
    if isinstance(qrcode, dict) and qrcode.get("base64"):
        return str(qrcode["base64"])
    return None


def extract_owner_phone(state_resp: dict[str, Any]) -> Optional[str]:
    """Extract connected WhatsApp phone number from connectionState response."""
    instance = state_resp.get("instance") or state_resp
    raw_owner = instance.get("phone") or instance.get("ownerJid") or ""
    if not raw_owner:
        return None
    return str(raw_owner).split(":")[0].split("@")[0]


def extract_lid_from_send_response(res: Any) -> Optional[str]:
    """Extract a @lid JID from an Evolution sendText/sendMedia response if present."""
    if not isinstance(res, dict):
        return None
    key = res.get("key") or {}
    for candidate in (key.get("remoteJid"), key.get("remoteJidAlt"), res.get("lid")):
        if isinstance(candidate, str) and candidate.endswith("@lid"):
            return candidate
    return None


def detect_mediatype(url: str) -> str:
    """Infer Evolution mediatype from attachment URL extension."""
    lower = url.lower().split("?")[0]
    if lower.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return "image"
    if lower.endswith((".mp4", ".mov", ".avi", ".mkv")):
        return "video"
    if lower.endswith((".mp3", ".ogg", ".wav", ".m4a", ".opus")):
        return "audio"
    return "document"
