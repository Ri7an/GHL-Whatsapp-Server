from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import time
from typing import Any
from urllib.parse import quote, urlencode
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
import httpx
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import GHLLocation
from app.services.error_log import record_error
from app.services.security import decrypt_secret
from app.services.subscription import get_or_create_platform_settings, get_plans_catalog

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Billing"])

PAYMOB_BASE = "https://accept.paymob.com/api"


class CheckoutRequest(BaseModel):
    location_id: str
    plan_key: str


@router.get("/api/billing/plans")
def list_billing_plans(db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    return {
        "paymob_enabled": bool(ps.paymob_enabled and ps.paymob_api_key and ps.paymob_integration_id and ps.paymob_iframe_id),
        "kashier_enabled": bool(ps.kashier_enabled and ps.kashier_merchant_id and ps.kashier_api_key),
        "trial_days": ps.trial_days,
        "currency": ps.paymob_currency,
        "plans": get_plans_catalog(ps),
    }


@router.post("/api/billing/checkout")
async def create_paymob_checkout(body: CheckoutRequest, db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    if not ps.paymob_enabled or not ps.paymob_api_key or not ps.paymob_integration_id or not ps.paymob_iframe_id:
        raise HTTPException(status_code=400, detail="Paymob payment gateway is not configured yet.")

    location = db.query(GHLLocation).filter(GHLLocation.location_id == body.location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="GHL Location not found.")

    plans = {p["key"]: p for p in get_plans_catalog(ps)}
    plan = plans.get(body.plan_key)
    if not plan:
        raise HTTPException(status_code=400, detail="Invalid plan selected.")

    amount_cents = int(plan["price"]) * 100
    currency = plan["currency"]
    merchant_order_id = f"{location.location_id}|{plan['key']}|{int(time.time())}"

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            auth_resp = await client.post(
                f"{PAYMOB_BASE}/auth/tokens",
                json={"api_key": decrypt_secret(ps.paymob_api_key)},
            )
            auth_resp.raise_for_status()
            auth_token = auth_resp.json().get("token")
            if not auth_token:
                raise HTTPException(status_code=502, detail="Paymob auth did not return a token.")

            order_resp = await client.post(
                f"{PAYMOB_BASE}/ecommerce/orders",
                json={
                    "auth_token": auth_token,
                    "delivery_needed": "false",
                    "amount_cents": str(amount_cents),
                    "currency": currency,
                    "merchant_order_id": merchant_order_id,
                    "items": [
                        {
                            "name": f"WhatsApp Bridge - {plan['name']}",
                            "amount_cents": str(amount_cents),
                            "description": f"{plan['max_numbers']} WhatsApp Numbers ({plan['days']} days)",
                            "quantity": "1",
                        }
                    ],
                },
            )
            order_resp.raise_for_status()
            order_id = order_resp.json().get("id")

            key_resp = await client.post(
                f"{PAYMOB_BASE}/acceptance/payment_keys",
                json={
                    "auth_token": auth_token,
                    "amount_cents": str(amount_cents),
                    "expiration": 3600,
                    "order_id": order_id,
                    "billing_data": {
                        "apartment": "NA",
                        "email": "billing@ghlwhatsapp.app",
                        "floor": "NA",
                        "first_name": "GHL",
                        "street": "NA",
                        "building": "NA",
                        "phone_number": location.phone_number or "+201000000000",
                        "shipping_method": "NA",
                        "postal_code": "NA",
                        "city": "Cairo",
                        "country": "EG",
                        "last_name": location.location_id[:20],
                        "state": "NA",
                    },
                    "currency": currency,
                    "integration_id": int(ps.paymob_integration_id),
                },
            )
            key_resp.raise_for_status()
            payment_token = key_resp.json().get("token")
    except httpx.HTTPError as exc:
        logger.error("Paymob checkout error: %s", exc)
        record_error("paymob", str(exc), instance_name=location.instance_name)
        raise HTTPException(status_code=502, detail="Failed to initialize Paymob checkout.") from exc

    checkout_url = f"https://accept.paymob.com/api/acceptance/iframes/{ps.paymob_iframe_id}?payment_token={payment_token}"
    return {"checkout_url": checkout_url, "order_id": order_id}


def _verify_paymob_hmac(obj: dict[str, Any], received_hmac: str, secret: str) -> bool:
    if not secret:
        return True
    if not received_hmac:
        return False

    order = obj.get("order") or {}
    source_data = obj.get("source_data") or {}
    fields = [
        obj.get("amount_cents"),
        obj.get("created_at"),
        obj.get("currency"),
        obj.get("error_occured"),
        obj.get("has_parent_transaction"),
        obj.get("id"),
        obj.get("integration_id"),
        obj.get("is_3d_secure"),
        obj.get("is_auth"),
        obj.get("is_capture"),
        obj.get("is_refunded"),
        obj.get("is_standalone_payment"),
        obj.get("is_voided"),
        order.get("id"),
        obj.get("owner"),
        obj.get("pending"),
        source_data.get("pan"),
        source_data.get("sub_type"),
        source_data.get("type"),
        obj.get("success"),
    ]
    concatenated = "".join(
        str(v).lower() if isinstance(v, bool) else ("" if v is None else str(v))
        for v in fields
    )
    computed = hmac.new(secret.encode("utf-8"), concatenated.encode("utf-8"), hashlib.sha512).hexdigest()
    return hmac.compare_digest(computed, received_hmac)


@router.post("/webhooks/paymob")
async def paymob_processed_webhook(
    request: Request,
    hmac_param: str = Query(default="", alias="hmac"),
    db: Session = Depends(get_db),
):
    payload: dict[str, Any] = await request.json()
    obj = payload.get("obj") if isinstance(payload.get("obj"), dict) else payload
    ps = get_or_create_platform_settings(db)

    if ps.paymob_hmac_secret and not _verify_paymob_hmac(obj, hmac_param, decrypt_secret(ps.paymob_hmac_secret)):
        raise HTTPException(status_code=403, detail="Invalid Paymob HMAC signature.")

    if not obj.get("success") or obj.get("is_voided") or obj.get("is_refunded"):
        return {"status": "ignored", "reason": "payment not successful"}

    order = obj.get("order") or {}
    merchant_order_id = str(order.get("merchant_order_id") or "")
    parts = merchant_order_id.split("|")
    if len(parts) < 2:
        return {"status": "ignored", "reason": "missing merchant_order_id"}

    location_id, plan_key = parts[0], parts[1]
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        return {"status": "ignored", "reason": "location not found"}

    plans = {p["key"]: p for p in get_plans_catalog(ps)}
    plan = plans.get(plan_key)
    if not plan:
        return {"status": "ignored", "reason": "unknown plan"}

    now = datetime.now(timezone.utc)
    base = location.subscription_expires_at
    if base and base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    start = base if (base and base > now) else now

    location.is_active = True
    location.plan_name = plan["name"]
    location.billing_cycle = "monthly"
    location.max_numbers = plan["max_numbers"]
    location.subscription_expires_at = start + timedelta(days=plan["days"])
    db.commit()

    logger.info("Paymob payment applied for %s -> %s (%s days)", location_id, plan["name"], plan["days"])
    return {"status": "activated", "location_id": location_id, "plan": plan["name"]}


@router.get("/billing/paymob/return", response_class=HTMLResponse)
async def paymob_return_page(
    success: str = Query(default="false"),
    merchant_order_id: str = Query(default=""),
):
    location_id = merchant_order_id.split("|")[0] if "|" in merchant_order_id else ""
    is_ok = success.lower() == "true"
    back_url = f"/connect?locationId={location_id}" if location_id else "/"
    title = "Payment Successful" if is_ok else "Payment Not Completed"
    msg = (
        "Your WhatsApp subscription has been activated! You can now return to GoHighLevel."
        if is_ok
        else "The payment was cancelled or declined. Please try again."
    )
    color = "#16a34a" if is_ok else "#dc2626"
    return HTMLResponse(
        f"""
        <!DOCTYPE html>
        <html><head><meta charset="UTF-8"><title>{title}</title>
        <style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;background:#f4f6f9;}}
        .box{{background:#fff;padding:32px;border-radius:14px;max-width:420px;text-align:center;box-shadow:0 6px 20px rgba(0,0,0,.08);}}
        a{{display:inline-block;margin-top:16px;padding:10px 18px;border-radius:8px;background:{color};color:#fff;text-decoration:none;font-weight:600;}}</style>
        </head><body><div class="box"><h2 style="color:{color};">{title}</h2><p>{msg}</p>
        <a href="{back_url}">Back to Dashboard</a></div></body></html>
        """
    )


def _apply_paid_plan(db: Session, location_id: str, plan_key: str, ps) -> dict[str, Any]:
    location = db.query(GHLLocation).filter(GHLLocation.location_id == location_id).first()
    if not location:
        return {"status": "ignored", "reason": "location not found"}

    plans = {p["key"]: p for p in get_plans_catalog(ps)}
    plan = plans.get(plan_key)
    if not plan:
        return {"status": "ignored", "reason": "unknown plan"}

    now = datetime.now(timezone.utc)
    base = location.subscription_expires_at
    if base and base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    start = base if (base and base > now) else now

    location.is_active = True
    location.plan_name = plan["name"]
    location.billing_cycle = "monthly"
    location.max_numbers = plan["max_numbers"]
    location.subscription_expires_at = start + timedelta(days=plan["days"])
    db.commit()
    return {"status": "activated", "location_id": location_id, "plan": plan["name"]}


@router.post("/api/billing/kashier/checkout")
async def create_kashier_checkout(body: CheckoutRequest, db: Session = Depends(get_db)):
    ps = get_or_create_platform_settings(db)
    if not ps.kashier_enabled or not ps.kashier_merchant_id or not ps.kashier_api_key:
        raise HTTPException(status_code=400, detail="Kashier payment gateway is not configured yet.")

    location = db.query(GHLLocation).filter(GHLLocation.location_id == body.location_id).first()
    if not location:
        raise HTTPException(status_code=404, detail="GHL Location not found.")

    plans = {p["key"]: p for p in get_plans_catalog(ps)}
    plan = plans.get(body.plan_key)
    if not plan:
        raise HTTPException(status_code=400, detail="Invalid plan selected.")

    amount = str(int(plan["price"]))
    currency = plan["currency"]
    order_id = f"{location.location_id}-{plan['key']}-{int(time.time())}"
    mid = ps.kashier_merchant_id.strip()
    path = f"/?payment={mid}.{order_id}.{amount}.{currency}"
    order_hash = hmac.new(
        decrypt_secret(ps.kashier_api_key).strip().encode("utf-8"),
        path.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    base_url = get_settings().normalized_base_url
    redirect_url = f"{base_url}/billing/kashier/return?locationId={quote(location.location_id)}"
    webhook_url = f"{base_url}/webhooks/kashier"

    params = urlencode(
        {
            "merchantId": mid,
            "orderId": order_id,
            "amount": amount,
            "currency": currency,
            "hash": order_hash,
            "mode": (ps.kashier_mode or "test").strip(),
            "merchantRedirect": redirect_url,
            "serverWebhook": webhook_url,
            "display": "en",
        }
    )
    return {"checkout_url": f"https://checkout.kashier.io/?{params}", "order_id": order_id}


def _verify_kashier_signature(data: dict[str, Any], signature: str, api_key: str) -> bool:
    if not api_key or not signature:
        return False
    sig_keys = data.get("signatureKeys") or []
    if not isinstance(sig_keys, list) or not sig_keys:
        return False
    query_str = "&".join(f"{k}={data.get(k, '')}" for k in sorted(sig_keys))
    computed = hmac.new(api_key.encode("utf-8"), query_str.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(computed, signature)


@router.post("/webhooks/kashier")
async def kashier_webhook(request: Request, db: Session = Depends(get_db)):
    payload: dict[str, Any] = await request.json()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    ps = get_or_create_platform_settings(db)

    sig = request.headers.get("x-kashier-signature") or ""
    if ps.kashier_api_key and not _verify_kashier_signature(data, sig, decrypt_secret(ps.kashier_api_key).strip()):
        raise HTTPException(status_code=403, detail="Invalid Kashier signature.")

    status = str(data.get("status") or data.get("paymentStatus") or "").upper()
    if status != "SUCCESS":
        return {"status": "ignored", "reason": f"payment status {status}"}

    merchant_order_id = str(data.get("merchantOrderId") or "")
    parts = merchant_order_id.rsplit("-", 2)
    if len(parts) < 3:
        return {"status": "ignored", "reason": "invalid merchantOrderId"}

    location_id, plan_key = parts[0], parts[1]
    res = _apply_paid_plan(db, location_id, plan_key, ps)
    logger.info("Kashier payment processed for %s -> %s", location_id, res)
    return res


@router.get("/billing/kashier/return", response_class=HTMLResponse)
async def kashier_return_page(
    locationId: str = Query(default=""),
    paymentStatus: str = Query(default=""),
):
    is_ok = paymentStatus.upper() == "SUCCESS"
    back_url = f"/connect?locationId={locationId}" if locationId else "/"
    title = "Payment Successful" if is_ok else "Payment Status"
    msg = (
        "Your WhatsApp subscription has been activated via Kashier!"
        if is_ok
        else "Please return to your dashboard to verify your subscription status."
    )
    color = "#16a34a" if is_ok else "#2563eb"
    return HTMLResponse(
        f"""
        <!DOCTYPE html>
        <html><head><meta charset="UTF-8"><title>{title}</title>
        <style>body{{font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;background:#f4f6f9;}}
        .box{{background:#fff;padding:32px;border-radius:14px;max-width:420px;text-align:center;box-shadow:0 6px 20px rgba(0,0,0,.08);}}
        a{{display:inline-block;margin-top:16px;padding:10px 18px;border-radius:8px;background:{color};color:#fff;text-decoration:none;font-weight:600;}}</style>
        </head><body><div class="box"><h2 style="color:{color};">{title}</h2><p>{msg}</p>
        <a href="{back_url}">Back to Dashboard</a></div></body></html>
        """
    )
