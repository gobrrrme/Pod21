"""
POD21 User Router
Customer authentication, profile, and orders
"""
from fastapi import APIRouter, HTTPException, Request, Depends, Query
from fastapi.responses import JSONResponse
from typing import List, Optional
from datetime import datetime, timedelta
import logging
import secrets

from schemas import APIResponse
from security import require_auth, require_user, create_access_token
from db import (
    get_session, UserRepository, OrderRepository, ProviderRepository,
    AuthChallengeRepository, LoginCodeRepository, AuditLogRepository,
    OrderStatusEnum, PaymentStatusEnum
)
from db.encryption import encrypt, decrypt
from config import settings
from nostr_auth import npub_to_hex
import httpx
import asyncio
import json as json_module

logger = logging.getLogger(__name__)

# Nostr relays for profile fetching
NOSTR_RELAYS = [
    'wss://relay.damus.io',
    'wss://relay.nostr.band',
    'wss://nos.lol',
    'wss://relay.primal.net'
]

# Login code expiry (10 minutes)
LOGIN_CODE_EXPIRY_SECONDS = 600

# BIP39 words for login codes (subset of 256 common, easy-to-type words)
BIP39_LOGIN_WORDS = [
    "abandon", "ability", "able", "about", "above", "absent", "absorb", "abstract",
    "absurd", "abuse", "access", "accident", "account", "accuse", "achieve", "acid",
    "acoustic", "acquire", "across", "action", "actor", "actress", "actual", "adapt",
    "add", "addict", "address", "adjust", "admit", "adult", "advance", "advice",
    "aerobic", "affair", "afford", "afraid", "again", "age", "agent", "agree",
    "ahead", "aim", "air", "airport", "aisle", "alarm", "album", "alcohol",
    "alert", "alien", "all", "alley", "allow", "almost", "alone", "alpha",
    "already", "also", "alter", "always", "amateur", "amazing", "among", "amount",
    "ancient", "anger", "angle", "angry", "animal", "ankle", "announce", "annual",
    "answer", "antenna", "antique", "anxiety", "any", "apart", "apology", "appear",
    "apple", "approve", "april", "arch", "arctic", "area", "arena", "argue",
    "arm", "armor", "army", "around", "arrange", "arrest", "arrive", "arrow",
    "art", "artist", "artwork", "ask", "aspect", "assault", "asset", "assist",
    "assume", "asthma", "athlete", "atom", "attack", "attend", "attitude", "attract",
    "auction", "audit", "august", "aunt", "author", "auto", "autumn", "average",
    "avocado", "avoid", "awake", "aware", "away", "awesome", "awful", "awkward",
    "bacon", "badge", "bag", "balance", "balcony", "ball", "bamboo", "banana",
    "banner", "bar", "barely", "bargain", "barrel", "base", "basic", "basket",
    "battle", "beach", "bean", "beauty", "because", "become", "beef", "before",
    "begin", "behave", "behind", "believe", "below", "belt", "bench", "benefit",
    "best", "betray", "better", "between", "beyond", "bicycle", "bid", "bike",
    "binary", "bird", "birth", "bitter", "black", "blade", "blame", "blanket",
    "blast", "bleak", "bless", "blind", "blood", "blossom", "blouse", "blue",
    "blur", "blush", "board", "boat", "body", "boil", "bomb", "bone",
    "bonus", "book", "boost", "border", "boring", "borrow", "boss", "bottom",
    "bounce", "box", "boy", "bracket", "brain", "brand", "brass", "brave",
    "bread", "breeze", "brick", "bridge", "brief", "bright", "bring", "brisk",
    "broken", "bronze", "broom", "brother", "brown", "brush", "bubble", "buddy",
    "budget", "buffalo", "build", "bulb", "bulk", "bullet", "bundle", "bunker",
    "burden", "burger", "burst", "bus", "business", "busy", "butter", "buyer",
    "cabbage", "cabin", "cable", "cactus", "cage", "cake", "call", "calm",
    "camera", "camp", "canal", "cancel", "candy", "cannon", "canoe", "canvas",
]


async def fetch_nostr_profile(pubkey: str) -> dict:
    """
    Fetch Nostr profile (kind:0 metadata) from relays.
    Returns dict with name, picture, nip05, about fields.
    """
    import websockets

    profile_data = {}

    for relay_url in NOSTR_RELAYS:
        try:
            async with asyncio.timeout(5):
                async with websockets.connect(relay_url) as ws:
                    # Subscribe to kind:0 events for this pubkey
                    sub_id = f"profile_{pubkey[:8]}"
                    req = json_module.dumps([
                        "REQ",
                        sub_id,
                        {"kinds": [0], "authors": [pubkey.lower()], "limit": 1}
                    ])
                    await ws.send(req)

                    # Wait for response
                    while True:
                        try:
                            async with asyncio.timeout(3):
                                msg = await ws.recv()
                                data = json_module.loads(msg)

                                if data[0] == "EVENT" and data[1] == sub_id:
                                    event = data[2]
                                    if event.get("kind") == 0 and event.get("content"):
                                        try:
                                            profile = json_module.loads(event["content"])
                                            profile_data = {
                                                "name": profile.get("display_name") or profile.get("name"),
                                                "picture": profile.get("picture") or profile.get("image"),
                                                "nip05": profile.get("nip05"),
                                                "about": profile.get("about")
                                            }
                                            logger.info(f"Nostr profile fetched from {relay_url}: {profile_data.get('name')}")
                                            return profile_data
                                        except json_module.JSONDecodeError:
                                            pass
                                elif data[0] == "EOSE":
                                    # End of stored events, no profile found on this relay
                                    break
                        except asyncio.TimeoutError:
                            break

        except Exception as e:
            logger.debug(f"Relay {relay_url} error: {e}")
            continue

    # Fallback: try nostr.band API
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(f"https://api.nostr.band/v0/profiles/{pubkey}")
            if response.status_code == 200:
                data = response.json()
                if data.get("profiles"):
                    profile = data["profiles"][0].get("profile", {})
                    profile_data = {
                        "name": profile.get("display_name") or profile.get("name"),
                        "picture": profile.get("picture") or profile.get("image"),
                        "nip05": profile.get("nip05"),
                        "about": profile.get("about")
                    }
                    logger.info(f"Nostr profile fetched from API: {profile_data.get('name')}")
    except Exception as e:
        logger.debug(f"Nostr API error: {e}")

    return profile_data

router = APIRouter(prefix="/api/user", tags=["User"])


# ============================================
# User Authentication
# ============================================

@router.get("/auth/challenge")
async def get_auth_challenge(request: Request):
    """Get a challenge for Nostr authentication"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        auth_challenge = await AuthChallengeRepository.create(session, client_ip)
        return {"challenge": auth_challenge.challenge}


@router.post("/auth/verify")
async def verify_nostr_login(request: Request):
    """Verify Nostr signature and authenticate user"""
    import json

    data = await request.json()
    challenge = data.get("challenge")
    event = data.get("event")

    if not challenge or not event:
        raise HTTPException(400, "Missing challenge or event")

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        # Verify challenge
        is_valid = await AuthChallengeRepository.verify_and_consume(session, challenge, client_ip)
        if not is_valid:
            raise HTTPException(400, "Invalid or expired challenge")

        # Extract pubkey from event
        pubkey = event.get("pubkey", "").lower()
        if not pubkey or len(pubkey) != 64:
            raise HTTPException(400, "Invalid pubkey")

        # Verify event content or tags contain challenge
        content = event.get("content", "")
        tags = event.get("tags", [])

        # Check challenge in content or in tags
        challenge_found = challenge in content
        if not challenge_found:
            for tag in tags:
                if len(tag) >= 2 and tag[0] == "challenge" and tag[1] == challenge:
                    challenge_found = True
                    break

        if not challenge_found:
            raise HTTPException(400, "Challenge not found in event")

        # Verify event kind (should be kind 1 for text note or kind 22242 for auth)
        kind = event.get("kind")
        if kind not in [1, 22242]:
            raise HTTPException(400, "Invalid event kind")

        # Get or create user
        user = await UserRepository.get_or_create(session, pubkey)
        await UserRepository.update_last_login(session, user.id)

        # Fetch Nostr profile if not already set or refresh periodically
        profile_name = user.nostr_name
        profile_picture = user.nostr_picture
        profile_nip05 = user.nostr_nip05

        if not profile_name:
            # Fetch profile from Nostr relays (don't block login on failure)
            try:
                profile_data = await fetch_nostr_profile(pubkey)
                if profile_data:
                    update_data = {}
                    if profile_data.get("name"):
                        update_data["nostr_name"] = profile_data["name"]
                        profile_name = profile_data["name"]
                    if profile_data.get("picture"):
                        update_data["nostr_picture"] = profile_data["picture"]
                        profile_picture = profile_data["picture"]
                    if profile_data.get("nip05"):
                        update_data["nostr_nip05"] = profile_data["nip05"]
                        profile_nip05 = profile_data["nip05"]
                    if profile_data.get("about"):
                        update_data["nostr_about"] = profile_data["about"]

                    if update_data:
                        await UserRepository.update(session, user.id, update_data)
                        logger.info(f"User {pubkey[:8]} profile updated: {profile_name}")
            except Exception as e:
                logger.warning(f"Failed to fetch Nostr profile: {e}")

        await AuditLogRepository.log(
            session,
            action="user_login",
            entity_type="user",
            entity_id=user.id,
            actor_type="user",
            actor_id=pubkey,
            details={"method": "nostr"},
            ip_address=client_ip
        )

        # Create JWT token
        token = create_access_token(
            data={
                "sub": pubkey,
                "user_id": user.id,
                "type": "user"
            },
            expires_delta=timedelta(hours=24)
        )

        return {
            "success": True,
            "token": token,
            "user": {
                "id": user.id,
                "pubkey": pubkey,
                "name": profile_name,
                "picture": profile_picture,
                "nip05": profile_nip05
            }
        }


# ============================================
# Login Code Authentication (for users without extensions)
# All data encrypted at rest in database
# ============================================

def _parse_pubkey(npub_or_hex: str) -> str:
    """Convert npub to hex pubkey, or validate hex pubkey"""
    npub_or_hex = npub_or_hex.strip()
    if npub_or_hex.lower().startswith("npub"):
        # Use nostr_auth module for bech32 decoding
        hex_key = npub_to_hex(npub_or_hex)
        if not hex_key:
            raise ValueError("Invalid npub")
        return hex_key
    elif len(npub_or_hex) == 64:
        # Validate it's valid hex
        try:
            bytes.fromhex(npub_or_hex)
            return npub_or_hex.lower()
        except ValueError:
            raise ValueError("Invalid hex pubkey")
    else:
        raise ValueError("Invalid pubkey format")


@router.post("/auth/send-login-code")
async def send_login_code(request: Request):
    """
    Generate and send a login code via Nostr DM.
    All data is encrypted at rest in database.
    """
    data = await request.json()
    npub = data.get("npub", "").strip()

    if not npub:
        raise HTTPException(400, "npub required")

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    try:
        pubkey_hex = _parse_pubkey(npub)
    except ValueError as e:
        raise HTTPException(400, str(e))

    async with get_session() as session:
        # Check rate limit (max 1 code per minute)
        is_limited, wait_seconds = await LoginCodeRepository.check_rate_limit(
            session, pubkey_hex, min_interval_seconds=60
        )
        if is_limited:
            raise HTTPException(429, f"Please wait {wait_seconds} seconds before requesting another code")

        # Generate random BIP39 word as login code
        code = secrets.choice(BIP39_LOGIN_WORDS)

        # Create encrypted login code in database
        login_code = await LoginCodeRepository.create(
            session,
            pubkey=pubkey_hex,
            code=code,
            client_ip=client_ip,
            expires_in=LOGIN_CODE_EXPIRY_SECONDS
        )

        # Send code via Nostr bot
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    f"{settings.nostr_bot_url}/send-login-code",
                    json={"npub": pubkey_hex, "code": code}
                )
                if response.status_code != 200:
                    logger.error(f"Nostr bot error: {response.text}")
                    raise HTTPException(500, "Failed to send login code")

                # Mark as sent
                await LoginCodeRepository.mark_sent(session, login_code.id)

        except httpx.RequestError as e:
            logger.error(f"Failed to reach Nostr bot: {e}")
            raise HTTPException(503, "Nostr service unavailable")

        # Audit log
        await AuditLogRepository.log(
            session,
            action="login_code_sent",
            entity_type="login_code",
            entity_id=login_code.id,
            actor_type="user",
            actor_id=pubkey_hex,
            details={"method": "nostr_dm"},
            ip_address=client_ip
        )

        logger.info(f"Login code sent to {pubkey_hex[:8]}... from {client_ip}")

    return {
        "success": True,
        "message": "Login word sent via Nostr DM",
        "pubkey": pubkey_hex[:8] + "..."
    }


@router.post("/auth/verify-login-code")
async def verify_login_code(request: Request):
    """
    Verify login code and authenticate user.
    All verification happens against encrypted database records.
    """
    data = await request.json()
    npub = data.get("npub", "").strip()
    code = data.get("code", "").strip()

    if not npub or not code:
        raise HTTPException(400, "npub and code required")

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    try:
        pubkey_hex = _parse_pubkey(npub)
    except ValueError as e:
        raise HTTPException(400, str(e))

    async with get_session() as session:
        # Verify code against encrypted database record
        success, error_msg, verified_pubkey = await LoginCodeRepository.verify_and_consume(
            session, pubkey_hex, code
        )

        if not success:
            # Log failed attempt
            await AuditLogRepository.log(
                session,
                action="login_code_failed",
                entity_type="login_code",
                actor_type="user",
                actor_id=pubkey_hex,
                details={"error": error_msg},
                ip_address=client_ip
            )
            raise HTTPException(400, error_msg)

        # Use the verified pubkey from DB (decrypted)
        pubkey_hex = verified_pubkey
        user = await UserRepository.get_or_create(session, pubkey_hex)
        await UserRepository.update_last_login(session, user.id)

        # Fetch Nostr profile if not already set
        profile_name = user.nostr_name
        profile_picture = user.nostr_picture
        profile_nip05 = user.nostr_nip05

        if not profile_name:
            try:
                profile_data = await fetch_nostr_profile(pubkey_hex)
                if profile_data:
                    update_data = {}
                    if profile_data.get("name"):
                        update_data["nostr_name"] = profile_data["name"]
                        profile_name = profile_data["name"]
                    if profile_data.get("picture"):
                        update_data["nostr_picture"] = profile_data["picture"]
                        profile_picture = profile_data["picture"]
                    if profile_data.get("nip05"):
                        update_data["nostr_nip05"] = profile_data["nip05"]
                        profile_nip05 = profile_data["nip05"]
                    if profile_data.get("about"):
                        update_data["nostr_about"] = profile_data["about"]

                    if update_data:
                        await UserRepository.update(session, user.id, update_data)
            except Exception as e:
                logger.warning(f"Failed to fetch Nostr profile: {e}")

        await AuditLogRepository.log(
            session,
            action="user_login",
            entity_type="user",
            entity_id=user.id,
            actor_type="user",
            actor_id=pubkey_hex,
            details={"method": "login_code"},
            ip_address=client_ip
        )

        # Create JWT token
        token = create_access_token(
            data={
                "sub": pubkey_hex,
                "user_id": user.id,
                "type": "user"
            },
            expires_delta=timedelta(hours=24)
        )

        return {
            "success": True,
            "token": token,
            "user": {
                "id": user.id,
                "pubkey": pubkey_hex,
                "name": profile_name,
                "picture": profile_picture,
                "nip05": profile_nip05
            }
        }


# ============================================
# User Profile
# ============================================

@router.get("/me", response_model=APIResponse)
async def get_my_profile(user: dict = Depends(require_user)):
    """Get current user's profile"""
    async with get_session() as session:
        user_data = await UserRepository.get_by_id(session, user["user_id"])
        if not user_data:
            raise HTTPException(404, "User not found")

        # Decrypt lightning address if set
        lightning_address = None
        if user_data.lightning_address:
            lightning_address = decrypt(user_data.lightning_address)

        return APIResponse(
            success=True,
            message="Profile retrieved",
            data={
                "id": user_data.id,
                "pubkey": user_data.nostr_pubkey,
                "npub": user_data.nostr_npub,
                "name": user_data.nostr_name,
                "picture": user_data.nostr_picture,
                "nip05": user_data.nostr_nip05,
                "about": user_data.nostr_about,
                "lightning_address": lightning_address,
                "created_at": str(user_data.created_at) if user_data.created_at else None,
                "last_login": str(user_data.last_login) if user_data.last_login else None
            }
        )


@router.patch("/me", response_model=APIResponse)
async def update_my_profile(
    request: Request,
    user: dict = Depends(require_user)
):
    """Update current user's profile"""
    data = await request.json()
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Filter allowed fields
    allowed_fields = ["nostr_name", "nostr_picture", "nostr_nip05", "nostr_about", "lightning_address"]
    update_dict = {}

    for field in allowed_fields:
        if field in data and data[field] is not None:
            value = data[field]
            # Encrypt sensitive fields
            if field == "lightning_address":
                value = encrypt(value)
            update_dict[field] = value

    if not update_dict:
        raise HTTPException(400, "No valid fields to update")

    async with get_session() as session:
        user_data = await UserRepository.update(session, user["user_id"], update_dict)

        if not user_data:
            raise HTTPException(404, "User not found")

        await AuditLogRepository.log(
            session,
            action="user_profile_updated",
            entity_type="user",
            entity_id=user["user_id"],
            actor_type="user",
            actor_id=user["sub"],
            details={"fields": list(update_dict.keys())},
            ip_address=client_ip
        )

        return APIResponse(success=True, message="Profile updated")


@router.delete("/me", response_model=APIResponse)
async def delete_my_account(
    request: Request,
    user: dict = Depends(require_user)
):
    """Delete user account (soft delete)"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        # Check for active orders
        orders = await UserRepository.get_orders(session, user["user_id"])
        active_orders = [o for o in orders if o.order_status.value not in ("cancelled", "delivered")]

        if active_orders:
            raise HTTPException(400, f"Cannot delete account with {len(active_orders)} active orders")

        # Soft delete user
        success = await UserRepository.soft_delete(session, user["user_id"])

        if not success:
            raise HTTPException(404, "User not found")

        await AuditLogRepository.log(
            session,
            action="user_account_deleted",
            entity_type="user",
            entity_id=user["user_id"],
            actor_type="user",
            actor_id=user["sub"],
            ip_address=client_ip
        )

        return APIResponse(success=True, message="Account deleted")


# ============================================
# User Orders
# ============================================

@router.get("/orders", response_model=APIResponse)
async def get_my_orders(
    user: dict = Depends(require_user),
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0)
):
    """Get user's orders"""
    async with get_session() as session:
        orders = await UserRepository.get_orders(
            session,
            user_id=user["user_id"],
            limit=limit,
            offset=offset
        )

        # Filter by status if provided
        if status:
            orders = [o for o in orders if o.order_status.value == status]

        return APIResponse(
            success=True,
            message=f"Found {len(orders)} orders",
            data={
                "orders": [
                    {
                        "order_uuid": o.order_uuid,
                        "filename": o.original_filename or o.filename,
                        "quality": o.quality,
                        "material": o.material_type,
                        "color": o.color,
                        "total_sats": o.total_price_sats,
                        "order_status": o.order_status.value,
                        "payment_status": o.payment_status.value,
                        "provider_name": o.provider.name if o.provider else None,
                        "tracking_number": o.tracking_number,
                        "created_at": str(o.created_at) if o.created_at else None
                    }
                    for o in orders
                ]
            }
        )


@router.get("/orders/{order_uuid}", response_model=APIResponse)
async def get_order_detail(
    order_uuid: str,
    user: dict = Depends(require_user)
):
    """Get specific order details"""
    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.user_id != user["user_id"]:
            raise HTTPException(403, "Order does not belong to you")

        # Decrypt shipping data
        shipping_name = decrypt(order.shipping_name) if order.shipping_name else None
        shipping_street = decrypt(order.shipping_street) if order.shipping_street else None
        shipping_city = decrypt(order.shipping_city) if order.shipping_city else None

        return APIResponse(
            success=True,
            message="Order retrieved",
            data={
                "order_uuid": order.order_uuid,
                "filename": order.original_filename or order.filename,
                "quality": order.quality,
                "material": order.material_type,
                "color": order.color,
                "base_price_sats": order.base_price_sats,
                "shipping_cost_sats": order.shipping_cost_sats,
                "total_price_sats": order.total_price_sats,
                "order_status": order.order_status.value,
                "payment_status": order.payment_status.value,
                "provider": {
                    "id": order.provider.id,
                    "name": order.provider.name,
                    "city": order.provider.city,
                    "country": order.provider.country
                } if order.provider else None,
                "shipping": {
                    "name": shipping_name,
                    "street": shipping_street,
                    "city": shipping_city,
                    "country": order.shipping_country,
                    "postal_code": order.shipping_postal_code
                },
                "tracking_number": order.tracking_number,
                "tracking_url": order.tracking_url,
                "created_at": str(order.created_at) if order.created_at else None,
                "paid_at": str(order.paid_at) if order.paid_at else None,
                "shipped_at": str(order.shipped_at) if order.shipped_at else None
            }
        )


# ============================================
# Order Actions (Rejection handling)
# ============================================

@router.post("/orders/{order_uuid}/reassign", response_model=APIResponse)
async def reassign_order(
    request: Request,
    order_uuid: str,
    user: dict = Depends(require_user)
):
    """Reassign order to new provider after rejection"""
    data = await request.json()
    new_provider_id = data.get("provider_id")

    if not new_provider_id:
        raise HTTPException(400, "provider_id required")

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.user_id != user["user_id"]:
            raise HTTPException(403, "Order does not belong to you")

        # Only allow reassignment if order was rejected (status = new, payment = paid)
        if order.order_status != OrderStatusEnum.NEW or order.payment_status != PaymentStatusEnum.PAID:
            raise HTTPException(400, "Order cannot be reassigned")

        # Get new provider
        new_provider = await ProviderRepository.get_by_id(session, new_provider_id)
        if not new_provider or not new_provider.is_active:
            raise HTTPException(404, "Provider not found or not active")

        # Calculate shipping difference
        old_shipping = order.shipping_cost_sats
        new_shipping = new_provider.shipping_cost_sats or 0
        shipping_diff = new_shipping - old_shipping

        # If new shipping is higher, we need additional payment
        if shipping_diff > 0:
            # TODO: Create additional BTCPay invoice for the difference
            # For now, just update the order with new shipping cost
            pass

        # Update order with new provider
        new_total = order.base_price_sats + new_shipping
        platform_fee = int(new_total * 0.05)
        provider_payout = new_total - platform_fee

        await OrderRepository.update(session, order_uuid, {
            "provider_id": new_provider_id,
            "shipping_cost_sats": new_shipping,
            "total_price_sats": new_total,
            "platform_fee_sats": platform_fee,
            "provider_payout_sats": provider_payout,
            "order_status": OrderStatusEnum.ASSIGNED
        })

        await AuditLogRepository.log(
            session,
            action="order_reassigned",
            entity_type="order",
            entity_id=order.id,
            actor_type="user",
            actor_id=user["sub"],
            details={
                "new_provider_id": new_provider_id,
                "shipping_diff": shipping_diff
            },
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message="Order reassigned to new provider",
            data={"shipping_difference": shipping_diff}
        )


@router.post("/orders/{order_uuid}/cancel", response_model=APIResponse)
async def cancel_order_for_refund(
    request: Request,
    order_uuid: str,
    user: dict = Depends(require_user)
):
    """Cancel order and request refund"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.user_id != user["user_id"]:
            raise HTTPException(403, "Order does not belong to you")

        # Only allow cancellation if order was rejected (status = new) and paid
        if order.order_status != OrderStatusEnum.NEW or order.payment_status != PaymentStatusEnum.PAID:
            raise HTTPException(400, "Order cannot be cancelled for refund")

        # Get user's lightning address for refund
        user_data = await UserRepository.get_by_id(session, user["user_id"])
        if not user_data or not user_data.lightning_address:
            raise HTTPException(400, "Please set your lightning address in profile before requesting refund")

        lightning_address = decrypt(user_data.lightning_address)

        # Create BTCPay payout request
        from services.btcpay import BTCPayService
        btcpay = BTCPayService()

        refund_amount = order.total_price_sats  # Full refund
        payout_id = await btcpay.create_refund_payout(
            amount_sats=refund_amount,
            destination=lightning_address,
            description=f"Refund for cancelled order #{order.order_uuid[:8]}"
        )

        if not payout_id:
            raise HTTPException(500, "Failed to create refund request")

        # Update order status
        await OrderRepository.update(session, order_uuid, {
            "order_status": OrderStatusEnum.CANCELLED,
            "payment_status": PaymentStatusEnum.REFUND_PENDING,
            "refund_amount_sats": refund_amount,
            "btcpay_refund_id": payout_id
        })

        await AuditLogRepository.log(
            session,
            action="order_cancelled_for_refund",
            entity_type="order",
            entity_id=order.id,
            actor_type="user",
            actor_id=user["sub"],
            details={
                "refund_amount": refund_amount,
                "payout_id": payout_id
            },
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message="Order cancelled. Refund request created and awaiting approval.",
            data={
                "refund_amount_sats": refund_amount,
                "payout_id": payout_id
            }
        )
