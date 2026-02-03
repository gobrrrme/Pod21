"""
POD21 Provider Router
Provider registration, profile, and dashboard
"""
from fastapi import APIRouter, HTTPException, Request, Depends, Query
from fastapi.responses import JSONResponse, FileResponse
from typing import List, Optional
from pathlib import Path
import logging
import os

from schemas import (
    ProviderCreate, ProviderUpdate, ProviderResponse, ProviderPublic,
    APIResponse, ErrorResponse, OrderResponse
)
from security import require_auth, require_provider, get_current_user
from db import (
    get_session, ProviderRepository, OrderRepository,
    APIKeyRepository, AuditLogRepository, ProviderStatusEnum
)
from db.encryption import encrypt, decrypt
from config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/provider", tags=["Provider"])


def _provider_to_response(provider) -> dict:
    """Convert provider model to response dict with decrypted fields"""
    return {
        **{c.name: getattr(provider, c.name) for c in provider.__table__.columns},
        "lightning_address": decrypt(provider.lightning_address) if provider.lightning_address else None
    }


# ============================================
# Provider Registration
# ============================================

@router.post("/register", response_model=ProviderResponse)
async def register_provider(
    request: Request,
    provider_data: ProviderCreate,
    user: dict = Depends(require_auth)
):
    """
    Register as a new provider.
    Requires Nostr authentication.
    """
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Verify pubkey matches authenticated user
    if provider_data.nostr_pubkey.lower() != user.get("sub", "").lower():
        raise HTTPException(403, "Pubkey mismatch with authenticated user")

    async with get_session() as session:
        # Check if already registered
        existing = await ProviderRepository.get_by_pubkey(
            session, provider_data.nostr_pubkey
        )
        if existing:
            raise HTTPException(400, "Provider already registered")

        # Prepare provider data with encrypted sensitive fields
        provider_dict = provider_data.model_dump()
        if provider_dict.get("lightning_address"):
            provider_dict["lightning_address"] = encrypt(provider_dict["lightning_address"])

        # Create provider with PENDING status - requires admin approval
        provider = await ProviderRepository.create(
            session,
            {
                **provider_dict,
                "status": ProviderStatusEnum.PENDING,
                "is_active": False
            }
        )

        await AuditLogRepository.log(
            session,
            action="provider_registered",
            entity_type="provider",
            entity_id=provider.id,
            actor_type="provider",
            actor_id=provider_data.nostr_pubkey,
            details={"name": provider.name, "country": provider.country},
            ip_address=client_ip
        )

        logger.info(f"New provider registered: {provider.name} ({provider.id})")

        # Notify admin and provider via Nostr bot (async, don't block)
        try:
            import httpx
            async with httpx.AsyncClient(timeout=5.0) as client:
                # Notify admin of new registration
                await client.post(
                    f"{settings.nostr_bot_url}/notify/admin/new-provider",
                    json={
                        "admin_pubkey": settings.admin_pubkey,
                        "provider_name": provider.name,
                        "provider_id": provider.id,
                        "state": provider.state,
                        "country": provider.country
                    }
                )
                # Confirm registration to provider
                await client.post(
                    f"{settings.nostr_bot_url}/notify/provider/registered",
                    json={
                        "provider_pubkey": provider_data.nostr_pubkey,
                        "provider_name": provider.name
                    }
                )
        except Exception as e:
            logger.warning(f"Failed to send registration notifications via Nostr: {e}")

        return ProviderResponse.model_validate(_provider_to_response(provider))


# ============================================
# Provider Profile
# ============================================

@router.get("/me", response_model=ProviderResponse)
async def get_my_profile(user: dict = Depends(require_provider)):
    """Get current provider's profile"""
    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(
            session, user["provider_id"]
        )
        if not provider:
            raise HTTPException(404, "Provider not found")

        return ProviderResponse.model_validate(_provider_to_response(provider))


@router.patch("/me", response_model=ProviderResponse)
async def update_my_profile(
    request: Request,
    update_data: ProviderUpdate,
    user: dict = Depends(require_provider)
):
    """Update current provider's profile"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        # Filter out None values
        update_dict = {
            k: v for k, v in update_data.model_dump().items()
            if v is not None
        }

        if not update_dict:
            raise HTTPException(400, "No fields to update")

        provider = await ProviderRepository.update(
            session, user["provider_id"], update_dict
        )

        if not provider:
            raise HTTPException(404, "Provider not found")

        await AuditLogRepository.log(
            session,
            action="provider_profile_updated",
            entity_type="provider",
            entity_id=user["provider_id"],
            actor_type="provider",
            actor_id=user["sub"],
            details={"fields": list(update_dict.keys())},
            ip_address=client_ip
        )

        return ProviderResponse.model_validate(_provider_to_response(provider))


# ============================================
# Provider Orders
# ============================================

@router.get("/orders", response_model=List[OrderResponse])
async def get_my_orders(
    user: dict = Depends(require_provider),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0)
):
    """Get orders assigned to current provider"""
    async with get_session() as session:
        orders = await OrderRepository.get_by_provider(
            session,
            provider_id=user["provider_id"],
            limit=limit,
            offset=offset
        )

        return [OrderResponse.model_validate(o) for o in orders]


@router.get("/orders/{order_uuid}", response_model=OrderResponse)
async def get_order_detail(
    order_uuid: str,
    user: dict = Depends(require_provider)
):
    """Get specific order details"""
    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != user["provider_id"]:
            raise HTTPException(403, "Order not assigned to you")

        return OrderResponse.model_validate(order)


@router.get("/orders/{order_uuid}/download")
async def download_order_file(
    order_uuid: str,
    user: dict = Depends(require_provider)
):
    """Download the gcode file for an order"""
    from db import SliceResultRepository
    from fastapi.responses import PlainTextResponse

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != user["provider_id"]:
            raise HTTPException(403, "Order not assigned to you")

        # Try to get gcode from result_id first
        if order.result_id:
            # Try database first
            slice_result = await SliceResultRepository.get_by_id(session, order.result_id)
            if slice_result and slice_result.gcode_content:
                download_name = (order.original_filename or order.filename or "model").rsplit(".", 1)[0] + ".gcode"
                return PlainTextResponse(
                    content=slice_result.gcode_content,
                    media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{download_name}"'}
                )

        # Fallback: Check file path
        if order.file_path:
            file_path = Path(order.file_path)

            # Also try temp directory if path doesn't exist
            if not file_path.exists():
                file_path = Path(settings.temp_dir) / order.filename

            # Try exports directory
            if not file_path.exists():
                file_path = Path(settings.exports_dir) / order.filename

            if file_path.exists():
                # Use original filename for download
                download_name = order.original_filename or order.filename
                if not download_name.lower().endswith('.3mf'):
                    download_name = f"{download_name}.3mf"

                return FileResponse(
                    path=file_path,
                    filename=download_name,
                    media_type="application/octet-stream"
                )

        # No file found
        raise HTTPException(404, "File not found for this order")


@router.post("/orders/{order_uuid}/accept", response_model=APIResponse)
async def accept_order(
    request: Request,
    order_uuid: str,
    user: dict = Depends(require_provider)
):
    """Accept an assigned order - changes status to printing"""
    from db import OrderStatusEnum

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != user["provider_id"]:
            raise HTTPException(403, "Order not assigned to you")

        if order.order_status != OrderStatusEnum.ASSIGNED:
            raise HTTPException(400, "Can only accept orders with status 'assigned'")

        # Get provider for notification
        provider = await ProviderRepository.get_by_id(session, user["provider_id"])

        # Update to printing status
        order = await OrderRepository.update(
            session, order_uuid, {"order_status": OrderStatusEnum.PRINTING}
        )

        await AuditLogRepository.log(
            session,
            action="order_accepted",
            entity_type="order",
            entity_id=order.id,
            actor_type="provider",
            actor_id=str(user["provider_id"]),
            details={"order_uuid": order_uuid},
            ip_address=client_ip
        )

        # Notify customer via Nostr bot (async, don't block)
        if order.customer_nostr_pubkey:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=5.0) as client:
                    customer_pubkey = decrypt(order.customer_nostr_pubkey) if order.customer_nostr_pubkey else None
                    await client.post(
                        f"{settings.nostr_bot_url}/notify/customer/accepted",
                        json={
                            "order_uuid": order_uuid,
                            "id": order.id,
                            "customer_nostr_pubkey": customer_pubkey,
                            "provider_name": provider.name if provider else "Your provider"
                        }
                    )
            except Exception as e:
                logger.warning(f"Failed to notify customer via Nostr: {e}")

        return APIResponse(success=True, message="Order accepted")


@router.post("/orders/{order_uuid}/reject", response_model=APIResponse)
async def reject_order(
    request: Request,
    order_uuid: str,
    user: dict = Depends(require_provider)
):
    """Reject an assigned order - unassigns provider"""
    from db import OrderStatusEnum

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != user["provider_id"]:
            raise HTTPException(403, "Order not assigned to you")

        if order.order_status != OrderStatusEnum.ASSIGNED:
            raise HTTPException(400, "Can only reject orders with status 'assigned'")

        # Get provider name for notification
        provider = await ProviderRepository.get_by_id(session, user["provider_id"])
        provider_name = provider.name if provider else "The provider"

        # Store customer pubkey before unassigning
        customer_pubkey = None
        if order.customer_nostr_pubkey:
            customer_pubkey = decrypt(order.customer_nostr_pubkey)

        # Unassign provider and reset status to new
        order = await OrderRepository.update(
            session, order_uuid, {
                "provider_id": None,
                "order_status": OrderStatusEnum.NEW
            }
        )

        await AuditLogRepository.log(
            session,
            action="order_rejected",
            entity_type="order",
            entity_id=order.id,
            actor_type="provider",
            actor_id=str(user["provider_id"]),
            details={"order_uuid": order_uuid},
            ip_address=client_ip
        )

        # Notify customer via Nostr bot (async, don't block)
        if customer_pubkey:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=5.0) as client:
                    await client.post(
                        f"{settings.nostr_bot_url}/notify/customer/rejected",
                        json={
                            "order_uuid": order_uuid,
                            "id": order.id,
                            "customer_nostr_pubkey": customer_pubkey,
                            "provider_name": provider_name
                        }
                    )
            except Exception as e:
                logger.warning(f"Failed to notify customer via Nostr: {e}")

        return APIResponse(success=True, message="Order rejected")


@router.patch("/orders/{order_uuid}/status", response_model=OrderResponse)
async def update_order_status(
    request: Request,
    order_uuid: str,
    status: str,
    tracking_number: Optional[str] = None,
    user: dict = Depends(require_provider)
):
    """Update order status (provider can set printing, shipped)"""
    from db import OrderStatusEnum

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Validate status transition
    allowed_statuses = ["printing", "shipped"]
    if status not in allowed_statuses:
        raise HTTPException(400, f"Invalid status. Allowed: {allowed_statuses}")

    # Require tracking number for shipped status
    if status == "shipped" and not tracking_number:
        raise HTTPException(400, "Tracking number is required to mark order as shipped")

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != user["provider_id"]:
            raise HTTPException(403, "Order not assigned to you")

        # Update order (use bracket notation to lookup enum by NAME)
        update_data = {"order_status": OrderStatusEnum[status.upper()]}
        if tracking_number:
            update_data["tracking_number"] = tracking_number

        order = await OrderRepository.update(session, order_uuid, update_data)

        await AuditLogRepository.log(
            session,
            action="order_status_updated",
            entity_type="order",
            entity_id=order.id,
            actor_type="provider",
            actor_id=str(user["provider_id"]),
            details={"new_status": status, "tracking": tracking_number},
            ip_address=client_ip
        )

        return OrderResponse.model_validate(order)


# ============================================
# API Keys
# ============================================

@router.post("/api-keys", response_model=APIResponse)
async def create_api_key(
    request: Request,
    name: Optional[str] = None,
    user: dict = Depends(require_provider)
):
    """Create new API key for WordPress integration"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        keys = await APIKeyRepository.create(
            session,
            provider_id=user["provider_id"],
            name=name
        )

        await AuditLogRepository.log(
            session,
            action="api_key_created",
            entity_type="provider",
            entity_id=user["provider_id"],
            actor_type="provider",
            actor_id=user["sub"],
            details={"name": name},
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message="API key created. Save the secret - it won't be shown again!",
            data=keys
        )


@router.delete("/api-keys/{api_key}", response_model=APIResponse)
async def revoke_api_key(
    request: Request,
    api_key: str,
    user: dict = Depends(require_provider)
):
    """Revoke an API key"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        success = await APIKeyRepository.revoke(session, api_key)

        if not success:
            raise HTTPException(404, "API key not found")

        await AuditLogRepository.log(
            session,
            action="api_key_revoked",
            entity_type="provider",
            entity_id=user["provider_id"],
            actor_type="provider",
            actor_id=user["sub"],
            details={"api_key": api_key[:8] + "..."},
            ip_address=client_ip
        )

        return APIResponse(success=True, message="API key revoked")


# ============================================
# Public Provider Endpoints
# ============================================

@router.get("/public", response_model=List[ProviderPublic])
async def list_public_providers():
    """List all active providers (for globe display)"""
    async with get_session() as session:
        providers = await ProviderRepository.get_active_for_globe(session)
        return [ProviderPublic.model_validate(p) for p in providers]


@router.get("/public/{provider_id}", response_model=ProviderPublic)
async def get_public_provider(provider_id: int):
    """Get public provider info"""
    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(session, provider_id)

        if not provider:
            raise HTTPException(404, "Provider not found")

        if provider.status != ProviderStatusEnum.APPROVED:
            raise HTTPException(404, "Provider not available")

        return ProviderPublic.model_validate(provider)


# ============================================
# Provider Stats
# ============================================

@router.get("/stats", response_model=APIResponse)
async def get_my_stats(user: dict = Depends(require_provider)):
    """Get provider statistics"""
    from db import PaymentStatusEnum
    from sqlalchemy import select, func
    from db.models import Order

    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(
            session, user["provider_id"]
        )

        if not provider:
            raise HTTPException(404, "Provider not found")

        # Get order stats
        orders = await OrderRepository.get_by_provider(
            session, user["provider_id"], limit=1000
        )

        paid_orders = [o for o in orders if o.payment_status == PaymentStatusEnum.PAID]
        total_earned = sum(o.provider_payout_sats for o in paid_orders)

        return APIResponse(
            success=True,
            message="Provider stats",
            data={
                "total_orders": provider.total_orders,
                "rating": provider.rating,
                "total_earned_sats": total_earned,
                "pending_orders": len([
                    o for o in orders
                    if o.order_status.value in ("new", "assigned", "printing")
                ]),
                "completed_orders": len([
                    o for o in orders
                    if o.order_status.value in ("shipped", "delivered")
                ])
            }
        )
