import hashlib
import hmac
import logging
import secrets
import time
from typing import Any, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import ContactRoute, GHLLocation, GHLNumber, LidMapping
from app.services.evolution import (
    EvolutionAPIError,
    EvolutionClient,
    detect_mediatype,
    extract_lid_from_send_response,
    normalize_phone_for_whatsapp,
)
from app.services.ghl import GHLAPIError, GHLClient
from app.services.redis_lid import (
    lookup_lid_by_phone_in_redis,
    lookup_phone_by_lid_in_redis,
)
from app.services.subscription import cleanup_ghl_location, get_plan_capabilities, is_subscription_valid

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["Webhooks"])

# Dedup caches to prevent infinite loops when logging Custom Action messages into GHL Conversations
_RECENT_LOGGED_MSG_IDS: dict[str, float] = {}
_RECENT_LOGGED_FINGERPRINTS: dict[tuple[str, str, str], float] = {}

# Short-lived in-memory cache for outbound voice notes recorded via GHL Custom JS
_OUTBOUND_VOICE_CACHE: dict[str, tuple[bytes, str, float]] = {}
_VOICE_CACHE_TTL_SECONDS = 180
_MAX_VOICE_BYTES = 10 * 1024 * 1024


def _prune_dedup_caches(now: float) -> None:
    expired_ids = [k for k, ts in _RECENT_LOGGED_MSG_IDS.items() if now - ts > 120]
    for k in expired_ids:
        _RECENT_LOGGED_MSG_IDS.pop(k, None)
    expired_fps = [k for k, ts in _RECENT_LOGGED_FINGERPRINTS.items() if now - ts > 20]
    for k in expired_fps:
        _RECENT_LOGGED_FINGERPRINTS.pop(k, None)


@router.post("/ghl/outbound")
async def ghl_outbound_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    secret: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """
    Receive outbound message webhook from GoHighLevel Custom Conversation Provider
    or GHL Workflow Custom Action (`data` / `extras`) and send via Evolution API.
    """
    settings = get_settings()
    provided_secret = secret or request.headers.get("x-webhook-secret")
    if settings.webhook_secret:
        if provided_secret is not None and provided_secret != settings.webhook_secret:
            raise HTTPException(status_code=403, detail="Invalid webhook secret.")
        if settings.require_ghl_webhook_secret and provided_secret != settings.webhook_secret:
            raise HTTPException(status_code=403, detail="Missing webhook secret.")

    payload: dict[str, Any] = await request.json()
    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    extras_obj = payload.get("extras") if isinstance(payload.get("extras"), dict) else {}

    location_id = (
        payload.get("locationId")
        or extras_obj.get("locationId")
        or data_obj.get("locationId")
        or request.query_params.get("locationId")
        or request.headers.get("locationid")
        or request.headers.get("x-ghl-location-id")
    )
    contact_id = payload.get("contactId") or extras_obj.get("contactId") or data_obj.get("contactId")
    ghl_message_id = payload.get("messageId") or data_obj.get("messageId")
    phone = payload.get("phone") or data_obj.get("phone") or extras_obj.get("phone")
    from_number = (
        payload.get("from_number")
        or data_obj.get("from_number")
        or extras_obj.get("from_number")
        or payload.get("fromNumber")
        or data_obj.get("fromNumber")
        or extras_obj.get("fromNumber")
    )
    message_text = str(
        payload.get("message")
        or payload.get("body")
        or data_obj.get("message")
        or data_obj.get("body")
        or ""
    ).strip()
    raw_attachments = payload.get("attachments") or data_obj.get("attachments") or []
    attachments: list[str] = [raw_attachments] if isinstance(raw_attachments, str) else list(raw_attachments)

    if not location_id:
        raise HTTPException(status_code=400, detail="Missing locationId in GHL payload.")

    now = time.monotonic()
    _prune_dedup_caches(now)
    if ghl_message_id and ghl_message_id in _RECENT_LOGGED_MSG_IDS:
        return {"status": "ignored", "reason": "already_sent_via_custom_action"}
    if ghl_message_id and contact_id and (location_id, contact_id, message_text) in _RECENT_LOGGED_FINGERPRINTS:
        _RECENT_LOGGED_FINGERPRINTS.pop((location_id, contact_id, message_text), None)
        _RECENT_LOGGED_MSG_IDS[str(ghl_message_id)] = now
        return {"status": "ignored", "reason": "already_sent_via_custom_action"}

    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail=f"Location {location_id} is not registered.")
    if not is_subscription_valid(location):
        raise HTTPException(status_code=403, detail="This sub-account trial/subscription has expired or is suspended.")

    ghl = GHLClient()
    if not phone and contact_id:
        try:
            contact = await ghl.get_contact(db, location, contact_id)
            phone = contact.get("phone")
        except GHLAPIError as exc:
            raise HTTPException(status_code=502, detail=f"Failed to fetch contact phone: {exc}") from exc

    if not phone:
        raise HTTPException(status_code=400, detail="Could not resolve recipient phone number.")

    target_instance = _resolve_outbound_instance(db, location, from_number=from_number, contact_id=contact_id)

    target_recipient = _resolve_lid_recipient(db, target_instance, phone, contact_id)
    evolution = EvolutionClient()
    results = []

    try:
        if attachments:
            for idx, media_url in enumerate(attachments):
                caption = message_text if idx == 0 else ""
                res = await evolution.send_media(
                    instance_name=target_instance,
                    number=target_recipient,
                    media_url=media_url,
                    mediatype=detect_mediatype(media_url),
                    caption=caption,
                )
                results.append(res)
        elif message_text:
            res = await evolution.send_text(
                instance_name=target_instance,
                number=target_recipient,
                text=message_text,
            )
            results.append(res)
        else:
            return {"status": "ignored", "reason": "empty message and attachments"}
    except EvolutionAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Evolution send failed: {exc}") from exc

    if contact_id and results and not str(target_recipient).endswith("@lid"):
        lid_jid = extract_lid_from_send_response(results[0])
        if lid_jid:
            lid_digits = lid_jid.split("@")[0].split(":")[0]
            if lid_digits:
                _save_lid_mapping(db, target_instance, lid_digits, lid_jid, contact_id)
        else:
            background_tasks.add_task(_cache_outbound_lid_bg, target_instance, phone, contact_id)

    # If triggered from a Workflow Custom Action (no GHL messageId), log it into GHL Conversations
    if not ghl_message_id and (message_text or attachments):
        try:
            resolved_contact_id = contact_id
            if not resolved_contact_id:
                resolved_contact_id = await ghl.upsert_contact(
                    db, location, phone=normalize_phone_for_whatsapp(phone)
                )
            if resolved_contact_id:
                if from_number:
                    _save_contact_route(db, location_id, resolved_contact_id, target_instance)
                _RECENT_LOGGED_FINGERPRINTS[(location_id, resolved_contact_id, message_text)] = time.monotonic()
                logged = await ghl.log_outbound_message(
                    db,
                    location,
                    contact_id=resolved_contact_id,
                    message=message_text or "[Attachment]",
                    attachments=attachments or None,
                )
                logged_id = logged.get("messageId") or (logged.get("message") or {}).get("id")
                if logged_id:
                    _RECENT_LOGGED_MSG_IDS[str(logged_id)] = time.monotonic()
        except GHLAPIError as exc:
            logger.warning("Failed to log Custom Action message to GHL Conversations: %s", exc)

    return {"status": "sent", "instance": target_instance, "results": results}


@router.post("/ghl/app")
async def ghl_app_lifecycle_webhook(
    request: Request,
    secret: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """
    Handle GoHighLevel Marketplace App lifecycle webhooks (e.g. UNINSTALL).
    Deletes all linked WhatsApp instances and DB records for that locationId.
    """
    settings = get_settings()
    provided_secret = secret or request.headers.get("x-webhook-secret")
    if settings.webhook_secret:
        if provided_secret is not None and provided_secret != settings.webhook_secret:
            raise HTTPException(status_code=403, detail="Invalid webhook secret.")
        if settings.require_ghl_webhook_secret and provided_secret != settings.webhook_secret:
            raise HTTPException(status_code=403, detail="Missing webhook secret.")

    payload: dict[str, Any] = await request.json()
    event_type = str(payload.get("type") or payload.get("event") or "").upper()
    location_id = payload.get("locationId") or (payload.get("data") or {}).get("locationId")

    if event_type in ("UNINSTALL", "APP_UNINSTALL") and location_id:
        res = await cleanup_ghl_location(db, str(location_id))
        logger.info("Processed GHL UNINSTALL for %s: %s", location_id, res)
        return res

    return {"status": "ignored", "event": event_type}


async def _cache_outbound_lid_bg(instance_name: str, phone: str, contact_id: str) -> None:
    from app.database import SessionLocal

    phone_digits = normalize_phone_for_whatsapp(phone)
    lid_digits = lookup_lid_by_phone_in_redis(instance_name, phone_digits)
    lid_jid = f"{lid_digits}@lid" if lid_digits else await EvolutionClient().lookup_phone_lid(instance_name, phone)
    if not lid_jid:
        return
    digits = lid_jid.split("@")[0].split(":")[0]
    if not digits:
        return
    db = SessionLocal()
    try:
        _save_lid_mapping(db, instance_name, digits, lid_jid, contact_id)
    finally:
        db.close()


@router.post("/evolution/{instance_name}")
async def evolution_instance_webhook(
    instance_name: str,
    request: Request,
    secret: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Per-instance webhook endpoint for GHL WhatsApp instances."""
    settings = get_settings()
    if settings.webhook_secret and secret != settings.webhook_secret:
        raise HTTPException(status_code=403, detail="Invalid webhook secret.")

    ghl_number = db.query(GHLNumber).filter(GHLNumber.instance_name == instance_name).first()
    ghl_location = (
        db.query(GHLLocation).filter(GHLLocation.location_id == ghl_number.location_id).first()
        if ghl_number
        else db.query(GHLLocation).filter(GHLLocation.instance_name == instance_name).first()
    )

    if not ghl_location:
        return {"status": "ignored", "reason": "unknown GHL instance"}

    payload: dict[str, Any] = await request.json()
    raw_event = str(payload.get("event", ""))
    event = raw_event.upper().replace(".", "_")
    data = payload.get("data")

    if event == "CONNECTION_UPDATE" and isinstance(data, dict):
        state = data.get("state")
        if state:
            if ghl_number:
                ghl_number.wa_status = str(state)
            if not ghl_number or ghl_number.is_primary:
                ghl_location.wa_status = str(state)
            db.commit()
        return {"status": "ok", "event": event, "state": state}

    if event == "MESSAGES_UPSERT":
        if not is_subscription_valid(ghl_location):
            return {"status": "ignored", "reason": "subscription expired or suspended"}

        caps = get_plan_capabilities(ghl_location)
        messages = data if isinstance(data, list) else [data]
        ghl = GHLClient()
        allow_groups = bool(ghl_number.allow_groups) if (ghl_number and caps["allow_groups"]) else False
        allowed_groups_set: Optional[set[str]] = None
        if allow_groups and ghl_number and (ghl_number.allowed_group_jids or "").strip():
            import json
            try:
                parsed_groups = json.loads(ghl_number.allowed_group_jids)
                if isinstance(parsed_groups, list):
                    allowed_groups_set = {str(g) for g in parsed_groups}
            except Exception:
                allowed_groups_set = None
        custom_tags = (
            [t.strip() for t in (ghl_number.default_tags if ghl_number else "").split(",") if t.strip()]
            if caps["allow_auto_tags"]
            else []
        )
        processed = 0

        for msg in messages:
            if not isinstance(msg, dict):
                continue

            key = msg.get("key") or {}
            is_from_me = bool(key.get("fromMe"))

            remote_jid = str(key.get("remoteJid") or "")
            if not remote_jid or remote_jid == "status@broadcast":
                continue

            is_group = remote_jid.endswith("@g.us")
            if is_group and (not allow_groups or (allowed_groups_set is not None and remote_jid not in allowed_groups_set)):
                continue

            phone, is_lid_only = _extract_sender_info(key, msg)
            if not phone:
                continue
            push_name = msg.get("pushName")
            text = _extract_message_text(msg.get("message") or {})
            if not text:
                continue
            if is_group:
                text = f"[Group] {push_name or phone}: {text}"

            inbound_attachments: Optional[list[str]] = None
            media_id = msg.get("mediaId")
            if isinstance(media_id, str) and media_id:
                permanent_url = None
                try:
                    raw_bytes, mime_type, _ = await EvolutionClient().download_engine_media(media_id)
                    filename = str(msg.get("mediaFilename") or "whatsapp-media")
                    permanent_url = await ghl.upload_media_file(
                        db,
                        ghl_location,
                        filename=filename,
                        content_bytes=raw_bytes,
                        content_type=str(msg.get("mediaMime") or mime_type or "application/octet-stream"),
                    )
                except Exception as media_exc:
                    logger.warning("Could not upload inbound media %s to GHL: %s", media_id, media_exc)
                inbound_attachments = [permanent_url or _build_signed_media_url(media_id)]
            elif msg.get("mediaTooLarge"):
                text = f"{text} (file > 15MB)"

            try:
                contact_id = None
                used_cached_map = False
                resolved_real_phone = None
                if is_lid_only and not is_group:
                    existing_map = (
                        db.query(LidMapping)
                        .filter(LidMapping.instance_name == instance_name, LidMapping.lid_digits == phone)
                        .first()
                    )
                    if existing_map and existing_map.ghl_contact_id:
                        contact_id = existing_map.ghl_contact_id
                        used_cached_map = True
                    else:
                        resolved_real_phone = lookup_phone_by_lid_in_redis(instance_name, phone)
                        if resolved_real_phone:
                            phone = resolved_real_phone
                        elif push_name and not is_from_me:
                            contact_id = await ghl.find_unique_contact_by_name(db, ghl_location, push_name)

                if not contact_id:
                    contact_id = await ghl.upsert_contact(
                        db,
                        ghl_location,
                        phone=phone,
                        name=None if is_from_me else push_name,
                    )

                tags_to_apply = list(custom_tags)
                if is_lid_only and not resolved_real_phone and not is_group:
                    tags_to_apply.append("whatsapp-lid")

                async def _deliver_to_ghl(cid: str) -> None:
                    if is_from_me:
                        logged_text = f"{text}\n\n— Sent from other device"
                        now_mono = time.monotonic()
                        _RECENT_LOGGED_FINGERPRINTS[(ghl_location.location_id, cid, logged_text)] = now_mono
                        try:
                            logged = await ghl.log_outbound_message(
                                db,
                                ghl_location,
                                contact_id=cid,
                                message=logged_text,
                                attachments=inbound_attachments,
                            )
                        except GHLAPIError as att_exc:
                            if inbound_attachments and ("400" in str(att_exc) or "422" in str(att_exc)):
                                fallback_text = f"{text} ({inbound_attachments[0]})\n\n— Sent from other device"
                                _RECENT_LOGGED_FINGERPRINTS[(ghl_location.location_id, cid, fallback_text)] = now_mono
                                logged = await ghl.log_outbound_message(
                                    db,
                                    ghl_location,
                                    contact_id=cid,
                                    message=fallback_text,
                                )
                            else:
                                raise
                        msg_id = logged.get("messageId") or logged.get("id") or (logged.get("message") or {}).get("id")
                        if msg_id:
                            _RECENT_LOGGED_MSG_IDS[str(msg_id)] = now_mono
                    else:
                        try:
                            await ghl.send_inbound_message(
                                db,
                                ghl_location,
                                contact_id=cid,
                                message=text,
                                attachments=inbound_attachments,
                            )
                        except GHLAPIError as att_exc:
                            if inbound_attachments and ("400" in str(att_exc) or "422" in str(att_exc)):
                                await ghl.send_inbound_message(
                                    db,
                                    ghl_location,
                                    contact_id=cid,
                                    message=f"{text} ({inbound_attachments[0]})",
                                )
                            else:
                                raise

                try:
                    if tags_to_apply and not is_from_me:
                        await ghl.add_contact_tags(db, ghl_location, contact_id, tags_to_apply)
                    await _deliver_to_ghl(contact_id)
                except GHLAPIError as inner_exc:
                    if used_cached_map and ("Contact not found" in str(inner_exc) or "404" in str(inner_exc)):
                        contact_id = await ghl.upsert_contact(
                            db,
                            ghl_location,
                            phone=phone,
                            name=None if is_from_me else push_name,
                        )
                        if tags_to_apply and not is_from_me:
                            await ghl.add_contact_tags(db, ghl_location, contact_id, tags_to_apply)
                        await _deliver_to_ghl(contact_id)
                    else:
                        raise

                if is_lid_only and not is_group:
                    _save_lid_mapping(db, instance_name, remote_jid.split("@")[0], remote_jid, contact_id)
                if not is_group and contact_id and caps["allow_smart_routing"]:
                    _save_contact_route(db, ghl_location.location_id, contact_id, instance_name)
                processed += 1
            except GHLAPIError as exc:
                logger.error("Failed to forward inbound message to GHL for %s: %s", instance_name, exc)

        return {"status": "ok", "event": event, "processed": processed}

    return {"status": "ignored", "event": event}


def _sign_media_token(media_id: str, exp: int) -> str:
    secret = (get_settings().webhook_secret or "dev-secret").encode("utf-8")
    return hmac.new(secret, f"{media_id}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()


def _build_signed_media_url(media_id: str, ttl_seconds: int = 300) -> str:
    settings = get_settings()
    exp = int(time.time()) + ttl_seconds
    sig = _sign_media_token(media_id, exp)
    return f"{settings.normalized_base_url}/webhooks/media/{media_id}?exp={exp}&sig={sig}"


@router.get("/media/{media_id}")
async def proxy_inbound_media(
    media_id: str,
    exp: int = Query(...),
    sig: str = Query(...),
):
    """Stream short-lived signed inbound WhatsApp media to GoHighLevel."""
    if exp < int(time.time()):
        raise HTTPException(status_code=410, detail="Media link expired.")
    expected = _sign_media_token(media_id, exp)
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403, detail="Invalid media signature.")

    try:
        content, content_type, disposition = await EvolutionClient().download_engine_media(media_id)
    except EvolutionAPIError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    headers = {}
    if disposition:
        headers["Content-Disposition"] = disposition
    return Response(content=content, media_type=content_type, headers=headers)


def _prune_voice_cache() -> None:
    now = time.time()
    expired = [k for k, (_, _, exp) in _OUTBOUND_VOICE_CACHE.items() if exp <= now]
    for k in expired:
        _OUTBOUND_VOICE_CACHE.pop(k, None)
    while len(_OUTBOUND_VOICE_CACHE) > 30:
        oldest = next(iter(_OUTBOUND_VOICE_CACHE))
        _OUTBOUND_VOICE_CACHE.pop(oldest, None)


def _voice_cors_headers(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin") or "*"
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
    }


@router.options("/voice-note")
async def voice_note_preflight(request: Request):
    return Response(status_code=204, headers=_voice_cors_headers(request))


@router.post("/voice-note")
async def send_voice_note_from_ghl(
    request: Request,
    locationId: str = Form(...),
    contactId: Optional[str] = Form(default=None),
    conversationId: Optional[str] = Form(default=None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Receive a browser-recorded voice note from GHL Custom JS and send as WhatsApp PTT."""
    cors = _voice_cors_headers(request)
    location = db.query(GHLLocation).filter(GHLLocation.location_id == locationId.strip()).first()
    if not location:
        return JSONResponse(status_code=404, content={"detail": "Location not registered."}, headers=cors)
    if not is_subscription_valid(location):
        return JSONResponse(status_code=403, content={"detail": "Subscription expired or suspended."}, headers=cors)

    raw_bytes = await file.read()
    if not raw_bytes or len(raw_bytes) > _MAX_VOICE_BYTES:
        return JSONResponse(status_code=400, content={"detail": "Empty or >10MB voice note."}, headers=cors)

    ghl = GHLClient()
    resolved_contact_id = (contactId or "").strip() or None
    if not resolved_contact_id and conversationId:
        try:
            conv = await ghl.get_conversation(db, location, conversationId.strip())
            resolved_contact_id = conv.get("contactId")
        except GHLAPIError as exc:
            return JSONResponse(status_code=502, content={"detail": f"Failed to resolve conversation: {exc}"}, headers=cors)

    if not resolved_contact_id:
        return JSONResponse(status_code=400, content={"detail": "Could not resolve contactId."}, headers=cors)

    try:
        contact = await ghl.get_contact(db, location, resolved_contact_id)
        phone = contact.get("phone")
    except GHLAPIError as exc:
        return JSONResponse(status_code=502, content={"detail": f"Failed to fetch contact phone: {exc}"}, headers=cors)

    if not phone:
        return JSONResponse(status_code=400, content={"detail": "Contact has no phone number."}, headers=cors)

    _prune_voice_cache()
    voice_id = secrets.token_hex(16)
    content_type = (file.content_type or "audio/ogg").split(";")[0].strip()
    exp = int(time.time()) + _VOICE_CACHE_TTL_SECONDS
    _OUTBOUND_VOICE_CACHE[voice_id] = (raw_bytes, content_type, float(exp))

    sig = _sign_media_token(f"voice:{voice_id}", exp)
    voice_url = f"{get_settings().normalized_base_url}/webhooks/voice/{voice_id}?exp={exp}&sig={sig}"

    target_instance = _resolve_outbound_instance(db, location, contact_id=resolved_contact_id)
    target_recipient = _resolve_lid_recipient(db, target_instance, phone, resolved_contact_id)

    try:
        await EvolutionClient().send_media(
            instance_name=target_instance,
            number=target_recipient,
            media_url=voice_url,
            mediatype="audio",
        )
    except EvolutionAPIError as exc:
        return JSONResponse(status_code=502, content={"detail": f"WhatsApp send failed: {exc}"}, headers=cors)

    try:
        perm_voice_url = await ghl.upload_media_file(
            db,
            location,
            filename=file.filename or "voice-note.ogg",
            content_bytes=raw_bytes,
            content_type=content_type,
        )
        logged = await ghl.log_outbound_message(
            db,
            location,
            contact_id=resolved_contact_id,
            message="[Voice Note]",
            attachments=[perm_voice_url or voice_url],
        )
        msg_id = logged.get("messageId") or logged.get("id") or (logged.get("message") or {}).get("id")
        now_mono = time.monotonic()
        if msg_id:
            _RECENT_LOGGED_MSG_IDS[str(msg_id)] = now_mono
        _RECENT_LOGGED_FINGERPRINTS[(location.location_id, resolved_contact_id, "[Voice Note]")] = now_mono
    except GHLAPIError as exc:
        logger.warning("Voice note sent to WhatsApp but failed to log in GHL: %s", exc)

    return JSONResponse(status_code=200, content={"status": "sent"}, headers=cors)


@router.get("/voice/{voice_id}")
async def serve_outbound_voice_note(
    voice_id: str,
    exp: int = Query(...),
    sig: str = Query(...),
):
    """Serve short-lived signed outbound voice note to wa-engine and GHL."""
    if exp < int(time.time()):
        raise HTTPException(status_code=410, detail="Voice note expired.")
    expected = _sign_media_token(f"voice:{voice_id}", exp)
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403, detail="Invalid signature.")
    _prune_voice_cache()
    item = _OUTBOUND_VOICE_CACHE.get(voice_id)
    if not item:
        raise HTTPException(status_code=404, detail="Voice note not found.")
    raw_bytes, content_type, _ = item
    return Response(content=raw_bytes, media_type=content_type)


def _save_contact_route(
    db: Session,
    location_id: str,
    ghl_contact_id: str,
    instance_name: str,
) -> None:
    existing = (
        db.query(ContactRoute)
        .filter(ContactRoute.location_id == location_id, ContactRoute.ghl_contact_id == ghl_contact_id)
        .first()
    )
    if existing:
        if existing.instance_name != instance_name:
            existing.instance_name = instance_name
            db.commit()
    else:
        db.add(
            ContactRoute(
                location_id=location_id,
                ghl_contact_id=ghl_contact_id,
                instance_name=instance_name,
            )
        )
        db.commit()


def _resolve_outbound_instance(
    db: Session,
    location: GHLLocation,
    from_number: Optional[str] = None,
    contact_id: Optional[str] = None,
) -> str:
    location_id = location.location_id
    numbers = db.query(GHLNumber).filter(GHLNumber.location_id == location_id).all()

    if from_number and str(from_number).strip():
        raw_from = str(from_number).strip()
        from_digits = normalize_phone_for_whatsapp(raw_from)
        matched = None
        for num in numbers:
            num_digits = normalize_phone_for_whatsapp(num.phone_number or "") if num.phone_number else ""
            if (
                num.instance_name == raw_from
                or (num.label and num.label.strip().lower() == raw_from.lower())
                or (from_digits and num_digits and (num_digits == from_digits or num_digits.endswith(from_digits)))
            ):
                matched = num
                break
        if not matched:
            raise HTTPException(status_code=400, detail=f"Sender number '{raw_from}' not found for this location.")
        if matched.wa_status != "open":
            raise HTTPException(status_code=400, detail=f"Sender number '{raw_from}' is not connected ({matched.wa_status}).")
        return matched.instance_name

    if contact_id and get_plan_capabilities(location)["allow_smart_routing"]:
        route = (
            db.query(ContactRoute)
            .filter(ContactRoute.location_id == location_id, ContactRoute.ghl_contact_id == contact_id)
            .first()
        )
        if route:
            routed_num = next(
                (n for n in numbers if n.instance_name == route.instance_name and n.wa_status == "open"),
                None,
            )
            if routed_num:
                return routed_num.instance_name

    active_num = (
        db.query(GHLNumber)
        .filter(GHLNumber.location_id == location_id, GHLNumber.wa_status == "open")
        .order_by(GHLNumber.is_primary.desc(), GHLNumber.id.asc())
        .first()
    )
    return active_num.instance_name if active_num else location.instance_name


def _save_lid_mapping(
    db: Session,
    instance_name: str,
    lid_digits: str,
    lid_jid: str,
    ghl_contact_id: Optional[str] = None,
) -> None:
    existing = (
        db.query(LidMapping)
        .filter(LidMapping.instance_name == instance_name, LidMapping.lid_digits == lid_digits)
        .first()
    )
    if existing:
        existing.lid_jid = lid_jid
        if ghl_contact_id:
            existing.ghl_contact_id = ghl_contact_id
    else:
        db.add(
            LidMapping(
                instance_name=instance_name,
                lid_digits=lid_digits,
                lid_jid=lid_jid,
                ghl_contact_id=ghl_contact_id,
            )
        )
    db.commit()


def _resolve_lid_recipient(
    db: Session,
    instance_name: str,
    phone: str,
    contact_id: Optional[str] = None,
) -> str:
    digits = normalize_phone_for_whatsapp(phone)
    mapping = (
        db.query(LidMapping)
        .filter(LidMapping.instance_name == instance_name, LidMapping.lid_digits == digits)
        .first()
    )
    if not mapping and contact_id:
        mapping = (
            db.query(LidMapping)
            .filter(LidMapping.instance_name == instance_name, LidMapping.ghl_contact_id == contact_id)
            .first()
        )
    return mapping.lid_jid if mapping else phone


def _extract_sender_info(key: dict[str, Any], msg: dict[str, Any]) -> tuple[str, bool]:
    remote_jid = str(key.get("remoteJid") or "")
    candidates: list[str] = []

    if remote_jid.endswith("@lid"):
        for val in (
            key.get("remoteJidAlt"),
            key.get("participantAlt"),
            key.get("senderPn"),
            msg.get("senderPn"),
            key.get("participant"),
        ):
            if val:
                candidates.append(str(val))
    candidates.append(remote_jid)

    for candidate in candidates:
        if candidate.endswith("@lid"):
            continue
        raw = candidate.split("@")[0].split(":")[0]
        digits = "".join(ch for ch in raw if ch.isdigit())
        if digits:
            return digits, False

    raw = remote_jid.split("@")[0].split(":")[0]
    digits = "".join(ch for ch in raw if ch.isdigit())
    return digits, bool(digits and remote_jid.endswith("@lid"))


def _extract_message_text(message_obj: dict[str, Any]) -> str:
    if not message_obj:
        return ""
    if isinstance(message_obj.get("conversation"), str):
        return message_obj["conversation"]
    extended = message_obj.get("extendedTextMessage")
    if isinstance(extended, dict) and extended.get("text"):
        return str(extended["text"])
    for media_key, label in (
        ("imageMessage", "[Image]"),
        ("videoMessage", "[Video]"),
        ("documentMessage", "[Document]"),
        ("audioMessage", "[Audio]"),
    ):
        media = message_obj.get(media_key)
        if isinstance(media, dict):
            caption = media.get("caption")
            return f"{label} {caption}".strip() if caption else label
    return ""
