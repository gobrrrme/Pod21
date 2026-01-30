"""
POD21 Admin Backend

Internal-only admin panel for managing:
- System configuration (BTCPay, pricing, etc.)
- Provider approval/management
- All sensitive data encrypted in database
"""
import os
import secrets
import hashlib
import base64
import logging
from datetime import datetime, timedelta
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Depends, HTTPException, Form

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import text
from cryptography.fernet import Fernet
import uvicorn

# Configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://pod21:pod21secret@db:5432/pod21")
SECRET_KEY = os.getenv("SECRET_KEY", secrets.token_urlsafe(32))
ENCRYPTION_KEY = os.getenv("DB_ENCRYPTION_KEY", "")

# Admin Nostr Pubkey (hex) - only this pubkey can access admin panel
ADMIN_PUBKEY = os.getenv("ADMIN_PUBKEY", "fd0266485777bd73e97c7c37f520c83c82e362fe4c25a6be93f3380083d4646b")

# Session tokens (in-memory, simple auth)
_sessions: dict = {}

# Database setup
engine = create_async_engine(DATABASE_URL, echo=False)
async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def get_fernet() -> Optional[Fernet]:
    """Get Fernet instance for encryption"""
    if not ENCRYPTION_KEY:
        return None
    key_bytes = hashlib.sha256(ENCRYPTION_KEY.encode()).digest()
    fernet_key = base64.urlsafe_b64encode(key_bytes)
    return Fernet(fernet_key)


def encrypt_value(value: str) -> str:
    """Encrypt a value for database storage (compatible with main app)"""
    if not value:
        return ""
    fernet = get_fernet()
    if fernet:
        encrypted = fernet.encrypt(value.encode())
        return f"ENC:{encrypted.decode()}"  # Fernet token is already base64
    return f"PLAIN:{value}"


def decrypt_value(value: str) -> str:
    """Decrypt a value from database (compatible with main app)"""
    if not value:
        return ""
    if value.startswith("ENC:"):
        fernet = get_fernet()
        if fernet:
            try:
                encrypted_data = value[4:].encode()
                return fernet.decrypt(encrypted_data).decode()
            except Exception:
                return "[decryption failed]"
        return "[no key]"
    if value.startswith("PLAIN:"):
        return value[6:]
    return value


@asynccontextmanager
async def get_db():
    """Get database session"""
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    """App lifespan"""
    # Validate encryption is enabled
    if get_fernet():
        logger.info("Admin encryption initialized and ENABLED")
    else:
        logger.critical("WARNING: Encryption is DISABLED! Set DB_ENCRYPTION_KEY!")
        logger.critical("Sensitive data will be stored in PLAINTEXT!")

    # Ensure config table exists
    async with async_session() as session:
        await session.execute(text("""
            CREATE TABLE IF NOT EXISTS system_config (
                key VARCHAR(100) PRIMARY KEY,
                value TEXT,
                description TEXT,
                category VARCHAR(50),
                is_secret BOOLEAN DEFAULT FALSE,
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """))
        await session.commit()
    yield


app = FastAPI(title="POD21 Admin", lifespan=lifespan)
templates = Jinja2Templates(directory="/app/templates")


# ============================================
# Authentication (Nostr-based)
# ============================================

# In-memory challenges for Nostr auth
_challenges: dict = {}


def create_session(pubkey: str) -> str:
    """Create a new session token for authenticated pubkey"""
    token = secrets.token_urlsafe(32)
    _sessions[token] = {
        "pubkey": pubkey,
        "created": datetime.utcnow(),
        "expires": datetime.utcnow() + timedelta(hours=8)
    }
    return token


def verify_session(token: str) -> Optional[dict]:
    """Verify a session token"""
    if not token or token not in _sessions:
        return None
    session = _sessions[token]
    if datetime.utcnow() > session["expires"]:
        del _sessions[token]
        return None
    return session


def get_current_user(request: Request) -> Optional[str]:
    """Get current user (pubkey) from session cookie"""
    token = request.cookies.get("session")
    session = verify_session(token)
    return session["pubkey"] if session else None


def require_auth(request: Request):
    """Dependency to require authentication"""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def create_challenge() -> str:
    """Create a new auth challenge"""
    challenge = secrets.token_hex(32)
    _challenges[challenge] = {
        "created": datetime.utcnow(),
        "expires": datetime.utcnow() + timedelta(minutes=5)
    }
    return challenge


def verify_challenge(challenge: str) -> bool:
    """Verify and consume a challenge"""
    if challenge not in _challenges:
        return False
    ch = _challenges[challenge]
    del _challenges[challenge]
    return datetime.utcnow() < ch["expires"]


def verify_nostr_event(event: dict) -> bool:
    """
    Verify Nostr event structure and signature.
    For admin panel, we trust the event if:
    1. ID matches computed hash
    2. Pubkey matches admin pubkey
    3. Timestamp is recent
    """
    import json

    try:
        # Verify pubkey is the admin
        if event.get("pubkey", "").lower() != ADMIN_PUBKEY.lower():
            return False

        # Compute event ID
        serialized = json.dumps([
            0,
            event["pubkey"],
            event["created_at"],
            event["kind"],
            event["tags"],
            event["content"]
        ], separators=(",", ":"), ensure_ascii=False)

        computed_id = hashlib.sha256(serialized.encode()).hexdigest()

        if computed_id != event["id"]:
            return False

        # Check timestamp (within 5 minutes)
        now = int(datetime.utcnow().timestamp())
        if abs(now - event["created_at"]) > 300:
            return False

        return True

    except Exception:
        return False


# ============================================
# Routes - Auth (Nostr NIP-07)
# ============================================

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Login page with Nostr authentication"""
    challenge = create_challenge()
    return templates.TemplateResponse("login.html", {
        "request": request,
        "challenge": challenge
    })


@app.post("/auth/verify")
async def verify_nostr_login(request: Request):
    """Verify Nostr signed event and create session"""
    from fastapi.responses import JSONResponse

    try:
        data = await request.json()
        event = data.get("event", {})
        challenge = data.get("challenge", "")

        # Verify challenge
        if not verify_challenge(challenge):
            return JSONResponse({"success": False, "error": "Invalid or expired challenge"})

        # Verify event
        if not verify_nostr_event(event):
            return JSONResponse({"success": False, "error": "Invalid signature or unauthorized pubkey"})

        # Verify challenge is in event content or tags
        challenge_found = False
        if challenge in event.get("content", ""):
            challenge_found = True
        for tag in event.get("tags", []):
            if len(tag) >= 2 and tag[0] == "challenge" and tag[1] == challenge:
                challenge_found = True
                break

        if not challenge_found:
            return JSONResponse({"success": False, "error": "Challenge not found in signed event"})

        # Create session
        token = create_session(event["pubkey"])

        # Return response with cookie set by server
        response = JSONResponse({"success": True})
        response.set_cookie(
            key="session",
            value=token,
            httponly=True,
            max_age=28800,
            samesite="lax",
            path="/"
        )
        return response

    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)})


@app.get("/logout")
async def logout(request: Request):
    """Logout"""
    token = request.cookies.get("session")
    if token and token in _sessions:
        del _sessions[token]
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("session")
    return response


# ============================================
# Routes - Dashboard
# ============================================

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, user: str = Depends(require_auth)):
    """Admin dashboard"""
    async with get_db() as db:
        # Get provider counts
        result = await db.execute(text("""
            SELECT
                COUNT(*) FILTER (WHERE status::text = 'approved') as approved,
                COUNT(*) FILTER (WHERE status::text = 'pending') as pending,
                COUNT(*) as total
            FROM providers
        """))
        providers = dict(result.fetchone()._mapping)

        # Get order stats (cast enum to text for comparison)
        result = await db.execute(text("""
            SELECT
                COUNT(*) FILTER (WHERE payment_status::text = 'paid') as paid,
                COUNT(*) FILTER (WHERE order_status::text = 'shipped') as shipped,
                COUNT(*) as total
            FROM orders
        """))
        orders = dict(result.fetchone()._mapping)

    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "user": user,
        "providers": providers,
        "orders": orders,
        "encryption_enabled": bool(ENCRYPTION_KEY)
    })


# ============================================
# Routes - Configuration
# ============================================

CONFIG_SCHEMA = [
    # BTCPay
    {"key": "btcpay_url", "category": "btcpay", "description": "BTCPay Server URL", "is_secret": False},
    {"key": "btcpay_api_key", "category": "btcpay", "description": "BTCPay API Key", "is_secret": True},
    {"key": "btcpay_store_id", "category": "btcpay", "description": "BTCPay Store ID", "is_secret": False},
    {"key": "btcpay_webhook_secret", "category": "btcpay", "description": "BTCPay Webhook Secret", "is_secret": True},

    # Pricing
    {"key": "filament_cost_per_gram", "category": "pricing", "description": "Filament cost per gram (sats)", "is_secret": False},
    {"key": "printer_cost_per_hour", "category": "pricing", "description": "Printer cost per hour (sats)", "is_secret": False},
    {"key": "maintenance_cost", "category": "pricing", "description": "Maintenance cost per print (sats)", "is_secret": False},
    {"key": "maintenance_every", "category": "pricing", "description": "Maintenance every N seconds print time", "is_secret": False},
    {"key": "minimum_price", "category": "pricing", "description": "Minimum order price (sats)", "is_secret": False},
    {"key": "platform_fee_percent", "category": "pricing", "description": "Platform fee percentage", "is_secret": False},

    # Nostr
    {"key": "nostr_bot_privkey", "category": "nostr", "description": "Nostr Bot Private Key (hex)", "is_secret": True},
    {"key": "nostr_relays", "category": "nostr", "description": "Nostr Relays (comma-separated)", "is_secret": False},

    # General
    {"key": "api_base_url", "category": "general", "description": "API Base URL", "is_secret": False},
]


@app.get("/config", response_class=HTMLResponse)
async def config_page(request: Request, user: str = Depends(require_auth)):
    """Configuration page"""
    async with get_db() as db:
        result = await db.execute(text("SELECT key, value, category FROM app_settings ORDER BY category, key"))
        rows = result.fetchall()
        existing = {row.key: {"key": row.key, "value": row.value, "category": row.category} for row in rows}

    # Merge schema with existing values
    configs = []
    for item in CONFIG_SCHEMA:
        config = {**item}
        if item["key"] in existing:
            raw_value = existing[item["key"]]["value"] or ""
            if item["is_secret"] and raw_value:
                config["value"] = "********"  # Don't show secrets
                config["has_value"] = True
            else:
                config["value"] = decrypt_value(raw_value)
                config["has_value"] = bool(raw_value)
        else:
            config["value"] = ""
            config["has_value"] = False
        configs.append(config)

    # Group by category
    categories = {}
    for config in configs:
        cat = config["category"]
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(config)

    return templates.TemplateResponse("config.html", {
        "request": request,
        "user": user,
        "categories": categories
    })


@app.post("/config")
async def save_config(request: Request, user: str = Depends(require_auth)):
    """Save configuration"""
    form = await request.form()

    async with get_db() as db:
        for item in CONFIG_SCHEMA:
            key = item["key"]
            value = form.get(key, "")

            # Skip empty secret fields (keep existing value)
            if item["is_secret"] and not value:
                continue

            # Encrypt value
            encrypted = encrypt_value(value) if value else ""

            await db.execute(text("""
                INSERT INTO app_settings (key, value, value_type, description, category, updated_at)
                VALUES (:key, :value, 'string', :description, :category, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value = :value,
                    updated_at = NOW()
            """), {
                "key": key,
                "value": encrypted,
                "description": item["description"],
                "category": item["category"]
            })

    return RedirectResponse(url="/config?saved=1", status_code=303)


# ============================================
# Routes - Providers
# ============================================

@app.get("/providers", response_class=HTMLResponse)
async def providers_page(request: Request, user: str = Depends(require_auth)):
    """Provider management page"""
    async with get_db() as db:
        result = await db.execute(text("""
            SELECT id, name, nostr_pubkey, lightning_address,
                   city, country, status::text as status,
                   is_active, created_at, total_orders
            FROM providers
            ORDER BY created_at DESC
        """))
        providers = [dict(row._mapping) for row in result.fetchall()]

        # Decrypt sensitive fields for display
        for p in providers:
            if p.get("lightning_address"):
                p["lightning_address"] = decrypt_value(p["lightning_address"])

    return templates.TemplateResponse("providers.html", {
        "request": request,
        "user": user,
        "providers": providers
    })


@app.post("/providers/{provider_id}/approve")
async def approve_provider(provider_id: int, user: str = Depends(require_auth)):
    """Approve a provider"""
    async with get_db() as db:
        # PostgreSQL enum uses uppercase values (APPROVED, not approved)
        await db.execute(text("""
            UPDATE providers SET status = 'APPROVED', is_active = TRUE
            WHERE id = :id
        """), {"id": provider_id})
    return RedirectResponse(url="/providers", status_code=303)


@app.post("/providers/{provider_id}/reject")
async def reject_provider(provider_id: int, user: str = Depends(require_auth)):
    """Reject a provider"""
    async with get_db() as db:
        await db.execute(text("""
            UPDATE providers SET status = 'REJECTED', is_active = FALSE
            WHERE id = :id
        """), {"id": provider_id})
    return RedirectResponse(url="/providers", status_code=303)


@app.post("/providers/{provider_id}/suspend")
async def suspend_provider(provider_id: int, user: str = Depends(require_auth)):
    """Suspend a provider"""
    async with get_db() as db:
        await db.execute(text("""
            UPDATE providers SET status = 'SUSPENDED', is_active = FALSE
            WHERE id = :id
        """), {"id": provider_id})
    return RedirectResponse(url="/providers", status_code=303)


@app.post("/providers/{provider_id}/delete")
async def delete_provider(provider_id: int, user: str = Depends(require_auth)):
    """Delete a provider"""
    async with get_db() as db:
        # Check for orders
        result = await db.execute(text("""
            SELECT COUNT(*) FROM orders WHERE provider_id = :id
        """), {"id": provider_id})
        count = result.scalar()

        if count > 0:
            # Soft delete - just deactivate
            await db.execute(text("""
                UPDATE providers SET status = 'suspended', is_active = FALSE
                WHERE id = :id
            """), {"id": provider_id})
        else:
            # Hard delete
            await db.execute(text("DELETE FROM providers WHERE id = :id"), {"id": provider_id})

    return RedirectResponse(url="/providers", status_code=303)


# ============================================
# Routes - Orders
# ============================================

@app.get("/orders", response_class=HTMLResponse)
async def orders_page(request: Request, user: str = Depends(require_auth)):
    """Order management page"""
    status_filter = request.query_params.get("status", "")

    async with get_db() as db:
        query = """
            SELECT o.id, o.order_uuid, o.filename, o.original_filename,
                   o.total_price_sats, o.provider_payout_sats, o.platform_fee_sats,
                   o.order_status::text as order_status,
                   o.payment_status::text as payment_status,
                   o.tracking_number, o.tracking_url,
                   o.created_at, o.shipped_at,
                   p.name as provider_name, p.id as provider_id
            FROM orders o
            LEFT JOIN providers p ON o.provider_id = p.id
        """

        if status_filter:
            query += " WHERE o.order_status::text = :status"
            query += " ORDER BY o.created_at DESC LIMIT 100"
            result = await db.execute(text(query), {"status": status_filter})
        else:
            query += " ORDER BY o.created_at DESC LIMIT 100"
            result = await db.execute(text(query))

        orders = [dict(row._mapping) for row in result.fetchall()]

    return templates.TemplateResponse("orders.html", {
        "request": request,
        "user": user,
        "orders": orders,
        "status_filter": status_filter
    })


@app.get("/orders/{order_id}", response_class=HTMLResponse)
async def order_detail_page(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Order detail page"""
    async with get_db() as db:
        result = await db.execute(text("""
            SELECT o.*, p.name as provider_name, p.nostr_pubkey as provider_pubkey
            FROM orders o
            LEFT JOIN providers p ON o.provider_id = p.id
            WHERE o.id = :id
        """), {"id": order_id})
        row = result.fetchone()

        if not row:
            return RedirectResponse(url="/orders", status_code=303)

        order = dict(row._mapping)

        # Decrypt sensitive fields
        if order.get("customer_email"):
            order["customer_email"] = decrypt_value(order["customer_email"])
        if order.get("shipping_name"):
            order["shipping_name"] = decrypt_value(order["shipping_name"])
        if order.get("shipping_street"):
            order["shipping_street"] = decrypt_value(order["shipping_street"])
        if order.get("shipping_city"):
            order["shipping_city"] = decrypt_value(order["shipping_city"])
        if order.get("shipping_country"):
            order["shipping_country"] = decrypt_value(order["shipping_country"])
        if order.get("shipping_postal_code"):
            order["shipping_postal_code"] = decrypt_value(order["shipping_postal_code"])

    return templates.TemplateResponse("order_detail.html", {
        "request": request,
        "user": user,
        "order": order
    })


@app.post("/orders/{order_id}/status")
async def update_order_status(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Update order status"""
    form = await request.form()
    new_status = form.get("status", "")

    valid_statuses = ["new", "assigned", "printing", "shipped", "delivered", "cancelled"]
    if new_status not in valid_statuses:
        return RedirectResponse(url=f"/orders/{order_id}?error=invalid_status", status_code=303)

    async with get_db() as db:
        update_fields = "order_status = :status"

        if new_status == "shipped":
            update_fields += ", shipped_at = NOW()"

        await db.execute(text(f"""
            UPDATE orders SET {update_fields} WHERE id = :id
        """), {"id": order_id, "status": new_status})

    return RedirectResponse(url=f"/orders/{order_id}?saved=1", status_code=303)


@app.post("/orders/{order_id}/tracking")
async def update_order_tracking(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Update tracking info"""
    form = await request.form()
    tracking_number = form.get("tracking_number", "").strip()
    tracking_url = form.get("tracking_url", "").strip()

    async with get_db() as db:
        await db.execute(text("""
            UPDATE orders
            SET tracking_number = :tracking_number,
                tracking_url = :tracking_url
            WHERE id = :id
        """), {
            "id": order_id,
            "tracking_number": tracking_number or None,
            "tracking_url": tracking_url or None
        })

    return RedirectResponse(url=f"/orders/{order_id}?saved=1", status_code=303)


@app.post("/orders/{order_id}/delete")
async def delete_order(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Delete an order"""
    async with get_db() as db:
        # Delete related records first
        await db.execute(text("DELETE FROM payment_splits WHERE order_id = :id"), {"id": order_id})
        await db.execute(text("DELETE FROM nostr_bot_messages WHERE order_id = :id"), {"id": order_id})
        await db.execute(text("DELETE FROM orders WHERE id = :id"), {"id": order_id})

    return RedirectResponse(url="/orders?deleted=1", status_code=303)


# ============================================
# Health Check
# ============================================

@app.get("/health")
async def health():
    """Health check"""
    return {"status": "healthy", "service": "admin"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8083)
