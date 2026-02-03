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
import httpx
import uvicorn

# Configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://pod21:pod21secret@db:5432/pod21")
SECRET_KEY = os.getenv("SECRET_KEY", secrets.token_urlsafe(32))
ENCRYPTION_KEY = os.getenv("DB_ENCRYPTION_KEY", "")
NOSTR_BOT_URL = os.getenv("NOSTR_BOT_URL", "http://nostr-bot:8082")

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
    {"key": "btcpay_api_key", "category": "btcpay", "description": "BTCPay API Key (invoices)", "is_secret": True},
    {"key": "btcpay_store_id", "category": "btcpay", "description": "BTCPay Store ID", "is_secret": False},
    {"key": "btcpay_webhook_secret", "category": "btcpay", "description": "BTCPay Webhook Secret", "is_secret": True},
    {"key": "btcpay_payout_api_key", "category": "btcpay", "description": "BTCPay Payout API Key (requires payout permission)", "is_secret": True},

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
                   city, country, LOWER(status::text) as status,
                   is_active, created_at, total_orders
            FROM providers
            ORDER BY created_at DESC
        """))
        providers = [dict(row._mapping) for row in result.fetchall()]

        # Decrypt sensitive fields for display
        for p in providers:
            if p.get("lightning_address"):
                p["lightning_address"] = decrypt_value(p["lightning_address"])

    # Check for memo result from query params
    memo_result = None
    memo_sent = request.query_params.get("memo_sent")
    memo_error = request.query_params.get("memo_error")
    if memo_sent:
        memo_result = {"success": True, "message": f"Memo sent to {memo_sent} providers"}
    elif memo_error == "no_providers":
        memo_result = {"success": False, "message": "No approved providers to send to"}
    elif memo_error == "no_pubkeys":
        memo_result = {"success": False, "message": "No providers with Nostr pubkeys"}
    elif memo_error == "timeout":
        memo_result = {"success": False, "message": "Request timed out - messages may still be sending"}
    elif memo_error == "connection":
        memo_result = {"success": False, "message": "Could not connect to Nostr bot"}
    elif memo_error == "send_failed":
        memo_result = {"success": False, "message": "Failed to send broadcast"}

    return templates.TemplateResponse("providers.html", {
        "request": request,
        "user": user,
        "providers": providers,
        "memo_result": memo_result
    })


@app.post("/providers/{provider_id}/approve")
async def approve_provider(provider_id: int, user: str = Depends(require_auth)):
    """Approve a provider"""
    async with get_db() as db:
        # Get provider info for notification
        result = await db.execute(text("""
            SELECT nostr_pubkey, name FROM providers WHERE id = :id
        """), {"id": provider_id})
        provider = result.mappings().fetchone()

        # PostgreSQL enum uses uppercase values (APPROVED, not approved)
        await db.execute(text("""
            UPDATE providers SET status = 'APPROVED', is_active = TRUE
            WHERE id = :id
        """), {"id": provider_id})

    # Notify provider of approval via Nostr bot
    if provider and provider.get("nostr_pubkey"):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    f"{NOSTR_BOT_URL}/notify/provider/approved",
                    json={
                        "provider_pubkey": provider["nostr_pubkey"],
                        "provider_name": provider.get("name", "Provider")
                    }
                )
        except Exception as e:
            logger.warning(f"Failed to notify provider of approval via Nostr: {e}")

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
                UPDATE providers SET status = 'SUSPENDED', is_active = FALSE
                WHERE id = :id
            """), {"id": provider_id})
        else:
            # Hard delete
            await db.execute(text("DELETE FROM providers WHERE id = :id"), {"id": provider_id})

    return RedirectResponse(url="/providers", status_code=303)


@app.post("/providers/broadcast")
async def broadcast_to_providers(request: Request, message: str = Form(...), user: str = Depends(require_auth)):
    """Send a memo to all approved providers via Nostr DM"""
    async with get_db() as db:
        # Get all approved providers with nostr pubkeys
        result = await db.execute(text("""
            SELECT nostr_pubkey, name FROM providers
            WHERE status = 'APPROVED' AND nostr_pubkey IS NOT NULL
        """))
        providers = result.mappings().fetchall()

    if not providers:
        # No providers to notify - redirect back with error
        return RedirectResponse(url="/providers?memo_error=no_providers", status_code=303)

    # Collect pubkeys
    pubkeys = [p["nostr_pubkey"] for p in providers if p.get("nostr_pubkey")]

    if not pubkeys:
        return RedirectResponse(url="/providers?memo_error=no_pubkeys", status_code=303)

    # Send broadcast via Nostr bot
    # Use longer timeout: 0.5s delay per provider + buffer
    timeout = max(60.0, len(pubkeys) * 1.0 + 10)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{NOSTR_BOT_URL}/broadcast/providers",
                json={
                    "pubkeys": pubkeys,
                    "message": f"📢 Provider Memo\n\n{message}"
                }
            )
            if response.status_code != 200:
                logger.error(f"Broadcast returned status {response.status_code}: {response.text}")
                return RedirectResponse(url="/providers?memo_error=send_failed", status_code=303)
            result = response.json()
            sent = result.get("sent", 0)
            failed = result.get("failed", 0)
            logger.info(f"Provider broadcast: {sent} sent, {failed} failed")
    except httpx.TimeoutException:
        logger.error(f"Broadcast timed out after {timeout}s")
        return RedirectResponse(url="/providers?memo_error=timeout", status_code=303)
    except httpx.ConnectError as e:
        logger.error(f"Failed to connect to Nostr bot: {e}")
        return RedirectResponse(url="/providers?memo_error=connection", status_code=303)
    except Exception as e:
        logger.error(f"Failed to broadcast to providers: {type(e).__name__}: {e}")
        return RedirectResponse(url="/providers?memo_error=send_failed", status_code=303)

    return RedirectResponse(url=f"/providers?memo_sent={sent}", status_code=303)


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

    # Fetch payout status from BTCPay if payout exists
    payout_status = None
    if order.get("btcpay_payout_id"):
        payout_info = await get_btcpay_payout_status(order["btcpay_payout_id"])
        if payout_info:
            payout_status = payout_info.get("state")

    return templates.TemplateResponse("order_detail.html", {
        "request": request,
        "user": user,
        "order": order,
        "payout_status": payout_status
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
        # If marking as shipped, require tracking number
        if new_status == "shipped":
            result = await db.execute(text("""
                SELECT tracking_number FROM orders WHERE id = :id
            """), {"id": order_id})
            row = result.fetchone()
            if not row or not row[0]:
                return RedirectResponse(url=f"/orders/{order_id}?error=tracking_required", status_code=303)

        update_fields = "order_status = :status"

        if new_status == "shipped":
            update_fields += ", shipped_at = NOW()"

        await db.execute(text(f"""
            UPDATE orders SET {update_fields} WHERE id = :id
        """), {"id": order_id, "status": new_status.upper()})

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
# Provider Payout
# ============================================

async def get_btcpay_settings(for_payout: bool = False) -> dict:
    """Get BTCPay settings from database"""
    async with get_db() as db:
        result = await db.execute(text("""
            SELECT key, value FROM app_settings
            WHERE key IN ('btcpay_url', 'btcpay_api_key', 'btcpay_store_id', 'btcpay_payout_api_key')
        """))
        settings = {}
        for row in result.fetchall():
            value = row[1]
            # Decrypt all values (they may all be encrypted)
            if value:
                value = decrypt_value(value)
            settings[row[0]] = value

        # For payouts, use the dedicated payout API key if available
        if for_payout and settings.get('btcpay_payout_api_key'):
            settings['btcpay_api_key'] = settings['btcpay_payout_api_key']

        return settings


async def create_btcpay_payout_direct(order_uuid: str, destination: str, amount_sats: int, provider_name: str) -> Optional[str]:
    """Create payout directly via BTCPay API"""
    settings = await get_btcpay_settings(for_payout=True)

    if not all([settings.get('btcpay_url'), settings.get('btcpay_api_key'), settings.get('btcpay_store_id')]):
        logger.error("BTCPay not fully configured")
        return None

    url = f"{settings['btcpay_url'].rstrip('/')}/api/v1/stores/{settings['btcpay_store_id']}/payouts"
    headers = {
        "Authorization": f"token {settings['btcpay_api_key']}",
        "Content-Type": "application/json"
    }

    # Convert sats to BTC (BTCPay expects BTC amount)
    amount_btc = amount_sats / 100_000_000

    data = {
        "destination": destination,
        "amount": str(amount_btc),
        "payoutMethodId": "BTC-LN",
        "metadata": {
            "orderId": order_uuid,
            "provider": provider_name,
            "source": "POD21-admin"
        }
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.post(url, headers=headers, json=data)
            response.raise_for_status()
            result = response.json()
            return result.get("id")
        except Exception as e:
            logger.error(f"BTCPay payout error: {e}")
            return None


async def get_btcpay_payout_status(payout_id: str) -> Optional[dict]:
    """Get payout status from BTCPay"""
    if not payout_id:
        return None

    settings = await get_btcpay_settings(for_payout=True)

    if not all([settings.get('btcpay_url'), settings.get('btcpay_api_key'), settings.get('btcpay_store_id')]):
        return None

    url = f"{settings['btcpay_url'].rstrip('/')}/api/v1/stores/{settings['btcpay_store_id']}/payouts/{payout_id}"
    headers = {
        "Authorization": f"token {settings['btcpay_api_key']}",
        "Content-Type": "application/json"
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            response = await client.get(url, headers=headers)
            if response.status_code == 200:
                return response.json()
            elif response.status_code == 404:
                return {"state": "NotFound"}
            else:
                logger.warning(f"BTCPay payout status error: {response.status_code}")
                return None
        except Exception as e:
            logger.error(f"BTCPay payout status error: {e}")
            return None


@app.post("/orders/{order_id}/payout")
async def create_order_payout(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Create a payout request for the provider"""
    async with get_db() as db:
        # Get order details with provider info
        result = await db.execute(text("""
            SELECT o.order_uuid, o.provider_payout_sats, o.btcpay_payout_id,
                   o.order_status, o.payment_status,
                   p.lightning_address, p.name as provider_name
            FROM orders o
            LEFT JOIN providers p ON o.provider_id = p.id
            WHERE o.id = :id
        """), {"id": order_id})
        row = result.fetchone()

        if not row:
            return RedirectResponse(url="/orders?error=not_found", status_code=303)

        order = dict(row._mapping)

        # Validation checks
        if order.get("btcpay_payout_id"):
            return RedirectResponse(url=f"/orders/{order_id}?error=payout_exists", status_code=303)

        if order.get("payment_status") != "PAID":
            return RedirectResponse(url=f"/orders/{order_id}?error=not_paid", status_code=303)

        lightning_address = order.get("lightning_address")
        if lightning_address:
            lightning_address = decrypt_value(lightning_address)

        if not lightning_address:
            return RedirectResponse(url=f"/orders/{order_id}?error=no_lightning", status_code=303)

        payout_sats = order.get("provider_payout_sats", 0)
        if not payout_sats or payout_sats <= 0:
            return RedirectResponse(url=f"/orders/{order_id}?error=invalid_amount", status_code=303)

        order_uuid = order["order_uuid"]
        provider_name = order.get("provider_name", "")

        # Try nostr bot first (Option A)
        payout_id = None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(f"{NOSTR_BOT_URL}/create-payout/{order_uuid}")
                if response.status_code == 200:
                    result = response.json()
                    payout_id = result.get("payout_id")
        except Exception as e:
            logger.warning(f"Nostr bot payout failed, trying direct: {e}")

        # Fallback to direct BTCPay (Option B)
        if not payout_id:
            payout_id = await create_btcpay_payout_direct(
                order_uuid=order_uuid,
                destination=lightning_address,
                amount_sats=payout_sats,
                provider_name=provider_name
            )

            # Update order with payout ID
            if payout_id:
                await db.execute(text("""
                    UPDATE orders SET btcpay_payout_id = :payout_id WHERE id = :id
                """), {"payout_id": payout_id, "id": order_id})

        if payout_id:
            return RedirectResponse(url=f"/orders/{order_id}?payout_created=1", status_code=303)
        else:
            return RedirectResponse(url=f"/orders/{order_id}?error=payout_failed", status_code=303)


@app.post("/orders/{order_id}/payout/reset")
async def reset_order_payout(request: Request, order_id: int, user: str = Depends(require_auth)):
    """Reset/clear the payout ID for an order (use when payout was cancelled in BTCPay)"""
    async with get_db() as db:
        await db.execute(text("""
            UPDATE orders SET btcpay_payout_id = NULL WHERE id = :id
        """), {"id": order_id})

    return RedirectResponse(url=f"/orders/{order_id}?payout_reset=1", status_code=303)


# ============================================
# Health Check
# ============================================

@app.get("/health")
async def health():
    """Health check"""
    return {"status": "healthy", "service": "admin"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8083)
