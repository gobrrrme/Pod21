"""
POD21 Payment Router
BTCPay Server integration and Lightning payments
"""
from fastapi import APIRouter, HTTPException, Request, Depends, Header, Body
from fastapi.responses import JSONResponse, RedirectResponse
from typing import Optional
from datetime import datetime
import logging
import json
import httpx

from schemas import (
    PaymentCreate, InvoiceResponse, PaymentWebhook,
    APIResponse, OrderResponse
)
from security import verify_btcpay_signature, get_current_user
from db import (
    get_session, OrderRepository, ProviderRepository,
    AuditLogRepository, PaymentStatusEnum, OrderStatusEnum
)
from db.encryption import encrypt, decrypt
from services.btcpay import BTCPayService, get_btcpay_settings
from config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/payment", tags=["Payment"])

# Initialize BTCPay service
btcpay = BTCPayService()

# Nostr bot URL (internal Docker network)
NOSTR_BOT_URL = "http://nostr-bot:8082"


# ============================================
# Create Payment
# ============================================

@router.post("/create", response_model=InvoiceResponse)
async def create_payment(
    request: Request,
    payment: PaymentCreate
):
    """Create BTCPay invoice for an order"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        # Get order
        order = await OrderRepository.get_by_uuid(session, payment.order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.payment_status != PaymentStatusEnum.PENDING:
            raise HTTPException(400, f"Order already {order.payment_status.value}")

        # Save shipping data (encrypted) if provided
        shipping_update = {}
        if payment.shipping_name:
            shipping_update["shipping_name"] = encrypt(payment.shipping_name)
        if payment.shipping_street:
            shipping_update["shipping_street"] = encrypt(payment.shipping_street)
        if payment.shipping_postal_code:
            shipping_update["shipping_postal_code"] = encrypt(payment.shipping_postal_code)
        if payment.shipping_city:
            shipping_update["shipping_city"] = encrypt(payment.shipping_city)
        if payment.shipping_country:
            shipping_update["shipping_country"] = encrypt(payment.shipping_country)
        if payment.customer_email:
            shipping_update["customer_email"] = encrypt(payment.customer_email)

        if shipping_update:
            await OrderRepository.update(session, payment.order_uuid, shipping_update)
            # Refresh order to get the email for BTCPay
            order = await OrderRepository.get_by_uuid(session, payment.order_uuid)

        # Create BTCPay invoice
        # Use plain email for BTCPay (not encrypted value from DB)
        buyer_email = payment.customer_email or None
        try:
            invoice = await btcpay.create_invoice(
                amount_sats=order.total_price_sats,
                order_id=order.order_uuid,
                buyer_email=buyer_email,
                metadata={
                    "order_uuid": order.order_uuid,
                    "provider_id": order.provider_id,
                    "filename": order.filename
                }
            )
        except Exception as e:
            logger.error(f"BTCPay invoice creation failed: {e}")
            raise HTTPException(500, "Payment service unavailable")

        # Update order with invoice ID
        await OrderRepository.update(
            session,
            order.order_uuid,
            {
                "btcpay_invoice_id": invoice["id"],
                "payment_status": PaymentStatusEnum.PROCESSING
            }
        )

        await AuditLogRepository.log(
            session,
            action="payment_created",
            entity_type="order",
            entity_id=order.id,
            details={
                "invoice_id": invoice["id"],
                "amount_sats": order.total_price_sats
            },
            ip_address=client_ip
        )

        # Handle expirationTime as either Unix timestamp (int) or ISO string
        exp_time = invoice.get("expirationTime")
        if isinstance(exp_time, int):
            expires_at = datetime.utcfromtimestamp(exp_time)
        elif isinstance(exp_time, str):
            expires_at = datetime.fromisoformat(exp_time.replace("Z", "+00:00"))
        else:
            expires_at = datetime.utcnow()

        return InvoiceResponse(
            invoice_id=invoice["id"],
            checkout_url=invoice["checkoutLink"],
            amount_sats=order.total_price_sats,
            status=invoice["status"],
            expires_at=expires_at
        )


# ============================================
# Link Order to User
# ============================================

@router.post("/link-order/{order_uuid}", response_model=APIResponse)
async def link_order_to_user(
    request: Request,
    order_uuid: str
):
    """Link an order to the currently logged in user"""
    from db import UserRepository
    from security import decode_access_token

    # Get user from token
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(401, "Authentication required")

    token = auth_header[7:]
    try:
        payload = decode_access_token(token)
        if not payload or payload.get("type") != "user":
            raise HTTPException(401, "Invalid token")
        pubkey = payload.get("sub", "")
    except Exception as e:
        logger.error(f"Token decode error: {e}")
        raise HTTPException(401, "Invalid token")

    async with get_session() as session:
        # Get user
        user = await UserRepository.get_by_pubkey(session, pubkey)
        if not user:
            raise HTTPException(404, "User not found")

        # Get order
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")

        # Link order to user (only if not already linked)
        if not order.user_id:
            await OrderRepository.update(session, order_uuid, {"user_id": user.id})
            logger.info(f"Order {order_uuid[:8]} linked to user {user.id}")

        return APIResponse(
            success=True,
            message="Order linked to user",
            data={"order_uuid": order_uuid, "user_id": user.id}
        )


# ============================================
# Payment Status
# ============================================

@router.get("/status/{order_uuid}", response_model=APIResponse)
async def get_payment_status(order_uuid: str):
    """Get payment status for an order"""
    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        # Get latest status from BTCPay if we have an invoice
        btcpay_status = None
        if order.btcpay_invoice_id:
            try:
                invoice = await btcpay.get_invoice(order.btcpay_invoice_id)
                btcpay_status = invoice.get("status")
            except Exception as e:
                logger.warning(f"Could not fetch BTCPay status: {e}")

        return APIResponse(
            success=True,
            message="Payment status",
            data={
                "order_uuid": order.order_uuid,
                "payment_status": order.payment_status.value,
                "order_status": order.order_status.value,
                "btcpay_status": btcpay_status,
                "total_sats": order.total_price_sats,
                "invoice_id": order.btcpay_invoice_id
            }
        )


# ============================================
# Checkout Redirect
# ============================================

@router.get("/checkout/{order_uuid}")
async def redirect_to_checkout(order_uuid: str):
    """Redirect to BTCPay checkout page"""
    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if not order.btcpay_invoice_id:
            raise HTTPException(400, "No invoice created yet")

        try:
            invoice = await btcpay.get_invoice(order.btcpay_invoice_id)
            return RedirectResponse(invoice["checkoutLink"])
        except Exception as e:
            logger.error(f"Could not get checkout URL: {e}")
            raise HTTPException(500, "Payment service unavailable")


# ============================================
# BTCPay Webhook
# ============================================

@router.post("/webhook/btcpay")
async def btcpay_webhook(
    request: Request,
    btcpay_sig: Optional[str] = Header(None, alias="BTCPay-Sig")
):
    """
    Handle BTCPay Server webhooks.
    Processes payment confirmations and triggers provider payouts.
    """
    body = await request.body()
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Get webhook secret from database
    btcpay_settings = await get_btcpay_settings()
    webhook_secret = btcpay_settings.get("webhook_secret", "")

    # Verify webhook signature
    if webhook_secret and btcpay_sig:
        if not verify_btcpay_signature(body, btcpay_sig, webhook_secret):
            logger.warning(f"Invalid webhook signature from {client_ip}")
            raise HTTPException(401, "Invalid signature")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(400, "Invalid JSON")

    event_type = payload.get("type")
    invoice_id = payload.get("invoiceId")

    logger.info(f"BTCPay webhook: {event_type} for invoice {invoice_id}")

    if not invoice_id:
        return JSONResponse({"status": "ignored", "reason": "no invoice_id"})

    async with get_session() as session:
        # Find order by invoice ID
        order = await OrderRepository.get_by_invoice_id(session, invoice_id)

        if not order:
            logger.warning(f"Order not found for invoice {invoice_id}")
            return JSONResponse({"status": "ignored", "reason": "order_not_found"})

        # Handle different event types
        if event_type == "InvoiceSettled":
            # Payment confirmed!
            await handle_payment_confirmed(session, order, payload, client_ip)

        elif event_type == "InvoiceProcessing":
            # Payment received, waiting for confirmations
            await OrderRepository.update(
                session,
                order.order_uuid,
                {"payment_status": PaymentStatusEnum.PROCESSING}
            )

        elif event_type == "InvoiceExpired":
            await OrderRepository.update(
                session,
                order.order_uuid,
                {"payment_status": PaymentStatusEnum.EXPIRED}
            )

        elif event_type == "InvoiceInvalid":
            await OrderRepository.update(
                session,
                order.order_uuid,
                {"payment_status": PaymentStatusEnum.FAILED}
            )

        await AuditLogRepository.log(
            session,
            action=f"btcpay_webhook_{event_type.lower()}",
            entity_type="order",
            entity_id=order.id,
            details={"invoice_id": invoice_id, "event": event_type},
            ip_address=client_ip
        )

    return JSONResponse({"status": "ok"})


async def handle_payment_confirmed(session, order, payload, client_ip):
    """Handle confirmed payment - update order, pay provider, notify via Nostr"""

    # Update order status
    await OrderRepository.update(
        session,
        order.order_uuid,
        {
            "payment_status": PaymentStatusEnum.PAID,
            "order_status": OrderStatusEnum.ASSIGNED,
            "paid_at": datetime.utcnow()
        }
    )

    # Increment provider's order count
    if order.provider_id:
        await ProviderRepository.increment_orders(session, order.provider_id)

    # Get provider for payout
    provider = None
    if order.provider_id:
        provider = await ProviderRepository.get_by_id(session, order.provider_id)

    # Process provider payout via Lightning
    if provider and provider.lightning_address:
        # Decrypt the lightning address for payout
        decrypted_lightning_address = decrypt(provider.lightning_address)

        try:
            payout_result = await btcpay.send_lightning_payment(
                lightning_address=decrypted_lightning_address,
                amount_sats=order.provider_payout_sats,
                memo=f"POD21 Order {order.order_uuid[:8]}"
            )

            logger.info(
                f"Provider payout sent: {order.provider_payout_sats} sats"
            )

            # Record payment split
            from db.models import PaymentSplit
            split = PaymentSplit(
                order_id=order.id,
                btcpay_invoice_id=order.btcpay_invoice_id,
                total_received_sats=order.total_price_sats,
                platform_fee_sats=order.platform_fee_sats,
                provider_payout_sats=order.provider_payout_sats,
                provider_paid=True,
                provider_payment_hash=payout_result.get("payment_hash"),
                provider_paid_at=datetime.utcnow()
            )
            session.add(split)

            await AuditLogRepository.log(
                session,
                action="provider_payout_sent",
                entity_type="order",
                entity_id=order.id,
                details={
                    "amount_sats": order.provider_payout_sats,
                    "provider_id": provider.id,
                    "payment_hash": payout_result.get("payment_hash")
                },
                ip_address=client_ip
            )

        except Exception as e:
            logger.error(f"Provider payout failed: {e}")

            # Record failed payout for retry
            from db.models import PaymentSplit
            split = PaymentSplit(
                order_id=order.id,
                btcpay_invoice_id=order.btcpay_invoice_id,
                total_received_sats=order.total_price_sats,
                platform_fee_sats=order.platform_fee_sats,
                provider_payout_sats=order.provider_payout_sats,
                provider_paid=False
            )
            session.add(split)

            await AuditLogRepository.log(
                session,
                action="provider_payout_failed",
                entity_type="order",
                entity_id=order.id,
                details={
                    "amount_sats": order.provider_payout_sats,
                    "error": str(e)
                },
                ip_address=client_ip
            )

    # Send Nostr notification to provider
    if provider and provider.nostr_pubkey:
        await notify_provider_via_nostr(order, provider)


async def notify_provider_via_nostr(order, provider):
    """
    Send order notification to provider via Nostr bot HTTP endpoint.
    Decrypts shipping data and sends to bot for DM delivery.
    """
    try:
        # Build notification payload with decrypted data
        payload = {
            "order_id": order.id,
            "order_uuid": order.order_uuid,
            "provider_pubkey": provider.nostr_pubkey,
            "filename": order.filename,
            "original_filename": order.original_filename,
            "quality": order.quality,
            "material_type": order.material_type,
            "color": order.color,
            "shipping_name": decrypt(order.shipping_name) if order.shipping_name else None,
            "shipping_street": decrypt(order.shipping_street) if order.shipping_street else None,
            "shipping_city": decrypt(order.shipping_city) if order.shipping_city else None,
            "shipping_country": decrypt(order.shipping_country) if order.shipping_country else None,
            "shipping_postal_code": decrypt(order.shipping_postal_code) if order.shipping_postal_code else None,
            "customer_email": decrypt(order.customer_email) if order.customer_email else None,
            "provider_payout_sats": order.provider_payout_sats
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{NOSTR_BOT_URL}/notify",
                json=payload
            )

            if response.status_code == 200:
                logger.info(f"Nostr notification sent for order {order.order_uuid[:8]}")
            else:
                logger.warning(
                    f"Nostr bot returned {response.status_code}: {response.text}"
                )

    except httpx.ConnectError:
        logger.warning("Could not connect to Nostr bot - notification queued")
    except Exception as e:
        logger.error(f"Failed to send Nostr notification: {e}")


# ============================================
# Manual Payout Retry (Admin)
# ============================================

@router.post("/retry-payout/{order_uuid}", response_model=APIResponse)
async def retry_provider_payout(
    request: Request,
    order_uuid: str,
    user: dict = Depends(get_current_user)
):
    """Retry failed provider payout (admin only)"""
    if not user or not user.get("is_admin"):
        raise HTTPException(403, "Admin access required")

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.payment_status != PaymentStatusEnum.PAID:
            raise HTTPException(400, "Order not paid")

        provider = await ProviderRepository.get_by_id(session, order.provider_id)
        if not provider:
            raise HTTPException(400, "No provider assigned")

        # Decrypt the lightning address for payout
        decrypted_la = decrypt(provider.lightning_address)

        try:
            payout_result = await btcpay.send_lightning_payment(
                lightning_address=decrypted_la,
                amount_sats=order.provider_payout_sats,
                memo=f"POD21 Order {order.order_uuid[:8]} (retry)"
            )

            await AuditLogRepository.log(
                session,
                action="provider_payout_retry_success",
                entity_type="order",
                entity_id=order.id,
                actor_type="admin",
                actor_id=user["sub"],
                details={
                    "amount_sats": order.provider_payout_sats,
                    "payment_hash": payout_result.get("payment_hash")
                },
                ip_address=client_ip
            )

            return APIResponse(
                success=True,
                message="Payout sent successfully",
                data={"payment_hash": payout_result.get("payment_hash")}
            )

        except Exception as e:
            logger.error(f"Payout retry failed: {e}")
            raise HTTPException(500, f"Payout failed: {str(e)}")


# ============================================
# Get Invoice Details
# ============================================

@router.get("/invoice/{invoice_id}", response_model=APIResponse)
async def get_invoice_details(invoice_id: str):
    """Get BTCPay invoice details"""
    try:
        invoice = await btcpay.get_invoice(invoice_id)
        return APIResponse(
            success=True,
            message="Invoice details",
            data=invoice
        )
    except Exception as e:
        logger.error(f"Could not fetch invoice: {e}")
        raise HTTPException(404, "Invoice not found")
