import logging
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.routers import admin, auth, billing, customer, portal, webhooks

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    _run_safe_migrations()
    yield


def _run_safe_migrations() -> None:
    is_sqlite = str(engine.url).startswith("sqlite")
    with engine.begin() as conn:
        if is_sqlite:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(ghl_locations)")).fetchall()}
            if "is_active" not in cols:
                conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
            if "max_numbers" not in cols:
                conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN max_numbers INTEGER NOT NULL DEFAULT 1"))
            if "plan_name" not in cols:
                conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN plan_name VARCHAR(64) NOT NULL DEFAULT 'Standard'"))
            if "billing_cycle" not in cols:
                conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN billing_cycle VARCHAR(32) NOT NULL DEFAULT 'monthly'"))
            if "subscription_expires_at" not in cols:
                conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN subscription_expires_at DATETIME"))
            cust_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(customer_users)")).fetchall()}
            if "agency_plan_name" not in cust_cols:
                conn.execute(text("ALTER TABLE customer_users ADD COLUMN agency_plan_name VARCHAR(64) NOT NULL DEFAULT ''"))
            if "agency_max_locations" not in cust_cols:
                conn.execute(text("ALTER TABLE customer_users ADD COLUMN agency_max_locations INTEGER NOT NULL DEFAULT 0"))
            if "agency_numbers_per_location" not in cust_cols:
                conn.execute(text("ALTER TABLE customer_users ADD COLUMN agency_numbers_per_location INTEGER NOT NULL DEFAULT 3"))
            if "agency_expires_at" not in cust_cols:
                conn.execute(text("ALTER TABLE customer_users ADD COLUMN agency_expires_at DATETIME"))
            num_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(ghl_numbers)")).fetchall()}
            if "allowed_group_jids" not in num_cols:
                conn.execute(text("ALTER TABLE ghl_numbers ADD COLUMN allowed_group_jids TEXT NOT NULL DEFAULT ''"))
        else:
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"))
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS max_numbers INTEGER NOT NULL DEFAULT 1"))
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS plan_name VARCHAR(64) NOT NULL DEFAULT 'Standard'"))
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS billing_cycle VARCHAR(32) NOT NULL DEFAULT 'monthly'"))
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS subscription_expires_at TIMESTAMPTZ"))
            conn.execute(text("ALTER TABLE ghl_locations ADD COLUMN IF NOT EXISTS customer_id INTEGER"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS kashier_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS kashier_merchant_id VARCHAR(128) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS kashier_api_key VARCHAR(256) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS kashier_mode VARCHAR(16) NOT NULL DEFAULT 'test'"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_host VARCHAR(160) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_port INTEGER NOT NULL DEFAULT 587"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_user VARCHAR(160) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_password VARCHAR(256) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS smtp_from_email VARCHAR(160) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE platform_settings ADD COLUMN IF NOT EXISTS wa_otp_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE customer_users ADD COLUMN IF NOT EXISTS agency_plan_name VARCHAR(64) NOT NULL DEFAULT ''"))
            conn.execute(text("ALTER TABLE customer_users ADD COLUMN IF NOT EXISTS agency_max_locations INTEGER NOT NULL DEFAULT 0"))
            conn.execute(text("ALTER TABLE customer_users ADD COLUMN IF NOT EXISTS agency_numbers_per_location INTEGER NOT NULL DEFAULT 3"))
            conn.execute(text("ALTER TABLE customer_users ADD COLUMN IF NOT EXISTS agency_expires_at TIMESTAMPTZ"))
            conn.execute(text("ALTER TABLE ghl_numbers ADD COLUMN IF NOT EXISTS allowed_group_jids TEXT NOT NULL DEFAULT ''"))


settings = get_settings()
app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if not request.url.path.startswith("/connect"):
        response.headers["X-Frame-Options"] = "DENY"
    return response

app.include_router(auth.router)
app.include_router(webhooks.router)
app.include_router(portal.router)
app.include_router(admin.router)
app.include_router(billing.router)
app.include_router(customer.router)


@app.get("/health")
async def health():
    db_ok = False
    try:
        db = SessionLocal()
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    finally:
        db.close()

    evolution_ok = None
    if settings.normalized_evolution_url:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(settings.normalized_evolution_url)
                evolution_ok = resp.status_code < 500
        except Exception:
            evolution_ok = False

    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={
            "status": "ok" if db_ok else "degraded",
            "service": settings.app_name,
            "database": "ok" if db_ok else "error",
            "evolution_reachable": evolution_ok,
        },
    )
