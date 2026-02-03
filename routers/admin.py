"""
POD21 Admin Router
Platform administration and management
"""
from fastapi import APIRouter, HTTPException, Request, Depends, Query
from fastapi.responses import JSONResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from typing import List, Optional
from datetime import datetime, timedelta
import logging
import os

from schemas import (
    AdminStats, ProviderResponse, OrderResponse,
    APIResponse, ErrorResponse
)
from security import require_admin
from db import (
    get_session, ProviderRepository, OrderRepository,
    AdminRepository, AuditLogRepository, SettingsRepository,
    ProviderStatusEnum, OrderStatusEnum, PaymentStatusEnum
)
from config import settings

logger = logging.getLogger(__name__)

# Templates
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

router = APIRouter(prefix="/api/admin", tags=["Admin"])


# ============================================
# HTML Pages
# ============================================

# Separate router for admin HTML pages (no /api prefix)
html_router = APIRouter(prefix="/admin", tags=["Admin HTML"])


@html_router.get("/login", response_class=HTMLResponse)
async def admin_login_page(request: Request):
    """Admin login page"""
    return templates.TemplateResponse("admin/login.html", {"request": request})


@html_router.get("/dashboard", response_class=HTMLResponse)
async def admin_dashboard_page(request: Request):
    """Admin dashboard page"""
    return templates.TemplateResponse("admin/dashboard.html", {
        "request": request,
        "stats": {
            "total_providers": 0,
            "active_providers": 0,
            "pending_providers": 0,
            "total_orders": 0,
            "paid_orders": 0,
            "pending_orders": 0,
            "total_revenue_sats": 0
        },
        "recent_providers": [],
        "recent_orders": []
    })


@html_router.get("/settings", response_class=HTMLResponse)
async def admin_settings_page(request: Request):
    """Admin settings page"""
    return templates.TemplateResponse("admin/settings.html", {"request": request})


@html_router.get("/providers", response_class=HTMLResponse)
async def admin_providers_page(request: Request, status: Optional[str] = None):
    """Admin providers list page"""
    return templates.TemplateResponse("admin/providers.html", {
        "request": request,
        "status_filter": status
    })


@html_router.get("/orders", response_class=HTMLResponse)
async def admin_orders_page(request: Request, status: Optional[str] = None):
    """Admin orders list page"""
    return templates.TemplateResponse("admin/orders.html", {
        "request": request,
        "status_filter": status
    })


# ============================================
# Dashboard Stats
# ============================================

@router.get("/stats", response_model=AdminStats)
async def get_admin_stats(user: dict = Depends(require_admin)):
    """Get platform statistics"""
    async with get_session() as session:
        # Provider counts
        total_providers = await ProviderRepository.count(session)
        active_providers = await ProviderRepository.count(
            session, status=ProviderStatusEnum.APPROVED
        )
        pending_providers = await ProviderRepository.count(
            session, status=ProviderStatusEnum.PENDING
        )

        # Order counts
        total_orders = await OrderRepository.count(session)
        today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        orders_today = await OrderRepository.count(session, since=today)

        # Revenue
        total_revenue = await OrderRepository.total_revenue(session)
        platform_fees = await OrderRepository.total_fees(session)

        return AdminStats(
            total_providers=total_providers,
            active_providers=active_providers,
            pending_providers=pending_providers,
            total_orders=total_orders,
            orders_today=orders_today,
            total_revenue_sats=total_revenue,
            platform_fees_sats=platform_fees
        )


# ============================================
# Provider Management
# ============================================

@router.get("/providers", response_model=List[ProviderResponse])
async def list_providers(
    user: dict = Depends(require_admin),
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0)
):
    """List all providers"""
    async with get_session() as session:
        status_enum = ProviderStatusEnum(status) if status else None
        providers = await ProviderRepository.get_all(
            session,
            status=status_enum,
            limit=limit,
            offset=offset
        )
        return [ProviderResponse.model_validate(p) for p in providers]


@router.get("/providers/{provider_id}", response_model=ProviderResponse)
async def get_provider(
    provider_id: int,
    user: dict = Depends(require_admin)
):
    """Get provider details"""
    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")
        return ProviderResponse.model_validate(provider)


@router.post("/providers/{provider_id}/approve", response_model=APIResponse)
async def approve_provider(
    request: Request,
    provider_id: int,
    user: dict = Depends(require_admin)
):
    """Approve a pending provider"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")

        await ProviderRepository.update(
            session,
            provider_id,
            {
                "status": ProviderStatusEnum.APPROVED,
                "is_active": True
            }
        )

        await AuditLogRepository.log(
            session,
            action="provider_approved",
            entity_type="provider",
            entity_id=provider_id,
            actor_type="admin",
            actor_id=user["sub"],
            details={"provider_name": provider.name},
            ip_address=client_ip
        )

        logger.info(f"Provider {provider.name} approved by admin {user['username']}")

        # Notify provider of approval via Nostr bot
        if provider.nostr_pubkey:
            try:
                import httpx
                async with httpx.AsyncClient(timeout=5.0) as client:
                    await client.post(
                        f"{settings.nostr_bot_url}/notify/provider/approved",
                        json={
                            "provider_pubkey": provider.nostr_pubkey,
                            "provider_name": provider.name
                        }
                    )
            except Exception as e:
                logger.warning(f"Failed to notify provider of approval via Nostr: {e}")

        return APIResponse(
            success=True,
            message=f"Provider {provider.name} approved"
        )


@router.post("/providers/{provider_id}/suspend", response_model=APIResponse)
async def suspend_provider(
    request: Request,
    provider_id: int,
    reason: Optional[str] = None,
    user: dict = Depends(require_admin)
):
    """Suspend an active provider"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")

        await ProviderRepository.update(
            session,
            provider_id,
            {
                "status": ProviderStatusEnum.SUSPENDED,
                "is_active": False
            }
        )

        await AuditLogRepository.log(
            session,
            action="provider_suspended",
            entity_type="provider",
            entity_id=provider_id,
            actor_type="admin",
            actor_id=user["sub"],
            details={"provider_name": provider.name, "reason": reason},
            ip_address=client_ip
        )

        logger.info(f"Provider {provider.name} suspended by admin {user['username']}")

        return APIResponse(
            success=True,
            message=f"Provider {provider.name} suspended"
        )


@router.post("/providers/{provider_id}/reject", response_model=APIResponse)
async def reject_provider(
    request: Request,
    provider_id: int,
    reason: Optional[str] = None,
    user: dict = Depends(require_admin)
):
    """Reject a pending provider"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")

        if provider.status != ProviderStatusEnum.PENDING:
            raise HTTPException(400, "Can only reject pending providers")

        await ProviderRepository.update(
            session,
            provider_id,
            {"status": ProviderStatusEnum.REJECTED}
        )

        await AuditLogRepository.log(
            session,
            action="provider_rejected",
            entity_type="provider",
            entity_id=provider_id,
            actor_type="admin",
            actor_id=user["sub"],
            details={"provider_name": provider.name, "reason": reason},
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message=f"Provider {provider.name} rejected"
        )


# ============================================
# Order Management
# ============================================

@router.get("/orders", response_model=List[OrderResponse])
async def list_orders(
    user: dict = Depends(require_admin),
    payment_status: Optional[str] = None,
    order_status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0)
):
    """List all orders"""
    async with get_session() as session:
        payment_enum = PaymentStatusEnum(payment_status) if payment_status else None
        order_enum = OrderStatusEnum(order_status) if order_status else None

        orders = await OrderRepository.get_all(
            session,
            payment_status=payment_enum,
            order_status=order_enum,
            limit=limit,
            offset=offset
        )
        return [OrderResponse.model_validate(o) for o in orders]


@router.get("/orders/{order_uuid}", response_model=OrderResponse)
async def get_order(
    order_uuid: str,
    user: dict = Depends(require_admin)
):
    """Get order details"""
    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")
        return OrderResponse.model_validate(order)


@router.post("/orders/{order_uuid}/reassign", response_model=APIResponse)
async def reassign_order(
    request: Request,
    order_uuid: str,
    provider_id: int,
    user: dict = Depends(require_admin)
):
    """Reassign order to different provider"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")

        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")

        if provider.status != ProviderStatusEnum.APPROVED:
            raise HTTPException(400, "Provider not active")

        old_provider_id = order.provider_id

        await OrderRepository.update(
            session,
            order_uuid,
            {"provider_id": provider_id}
        )

        await AuditLogRepository.log(
            session,
            action="order_reassigned",
            entity_type="order",
            entity_id=order.id,
            actor_type="admin",
            actor_id=user["sub"],
            details={
                "old_provider_id": old_provider_id,
                "new_provider_id": provider_id
            },
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message=f"Order reassigned to {provider.name}"
        )


@router.post("/orders/{order_uuid}/cancel", response_model=APIResponse)
async def cancel_order(
    request: Request,
    order_uuid: str,
    reason: Optional[str] = None,
    user: dict = Depends(require_admin)
):
    """Cancel an order"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")

        if order.order_status == OrderStatusEnum.DELIVERED:
            raise HTTPException(400, "Cannot cancel delivered order")

        await OrderRepository.update(
            session,
            order_uuid,
            {"order_status": OrderStatusEnum.CANCELLED}
        )

        await AuditLogRepository.log(
            session,
            action="order_cancelled",
            entity_type="order",
            entity_id=order.id,
            actor_type="admin",
            actor_id=user["sub"],
            details={"reason": reason},
            ip_address=client_ip
        )

        return APIResponse(
            success=True,
            message="Order cancelled"
        )


# ============================================
# Audit Logs
# ============================================

@router.get("/audit-logs", response_model=APIResponse)
async def get_audit_logs(
    user: dict = Depends(require_admin),
    entity_type: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0)
):
    """Get audit logs"""
    from sqlalchemy import select
    from db.models import AuditLog

    async with get_session() as session:
        query = select(AuditLog).order_by(AuditLog.created_at.desc())

        if entity_type:
            query = query.where(AuditLog.entity_type == entity_type)
        if action:
            query = query.where(AuditLog.action.contains(action))

        query = query.limit(limit).offset(offset)
        result = await session.execute(query)
        logs = result.scalars().all()

        return APIResponse(
            success=True,
            message=f"Found {len(logs)} audit logs",
            data={
                "logs": [
                    {
                        "id": log.id,
                        "action": log.action,
                        "entity_type": log.entity_type,
                        "entity_id": log.entity_id,
                        "actor_type": log.actor_type,
                        "actor_id": log.actor_id,
                        "details": log.details,
                        "ip_address": log.ip_address,
                        "created_at": log.created_at.isoformat()
                    }
                    for log in logs
                ]
            }
        )


# ============================================
# System Health
# ============================================

@router.get("/health", response_model=APIResponse)
async def system_health(user: dict = Depends(require_admin)):
    """Get system health status"""
    from services.btcpay import BTCPayService

    btcpay = BTCPayService()
    btcpay_healthy = await btcpay.health_check()

    return APIResponse(
        success=True,
        message="System health",
        data={
            "btcpay": "ok" if btcpay_healthy else "error",
            "database": "ok",  # If we got here, DB is working
            "timestamp": datetime.utcnow().isoformat()
        }
    )


@router.get("/debug/btcpay", response_model=APIResponse)
async def debug_btcpay_settings(user: dict = Depends(require_admin)):
    """Debug BTCPay settings - shows what values are actually being used"""
    from services.btcpay import get_btcpay_settings, clear_btcpay_settings_cache
    from db.encryption import decrypt_setting

    # Clear cache to get fresh values
    clear_btcpay_settings_cache()

    # Get settings
    settings = await get_btcpay_settings()

    # Get raw DB values for comparison
    async with get_session() as session:
        raw_api_key = await SettingsRepository.get_raw(session, "btcpay_api_key")
        raw_value = raw_api_key.value if raw_api_key else None

    api_key = settings.get("api_key", "")

    return APIResponse(
        success=True,
        message="BTCPay debug info",
        data={
            "url": settings.get("url", "")[:50] + "..." if settings.get("url") else None,
            "store_id": settings.get("store_id"),
            "api_key_length": len(api_key) if api_key else 0,
            "api_key_preview": api_key[:12] + "..." if api_key and len(api_key) > 12 else api_key,
            "api_key_raw_in_db": raw_value[:30] + "..." if raw_value and len(raw_value) > 30 else raw_value,
            "webhook_secret_set": bool(settings.get("webhook_secret")),
        }
    )


# ============================================
# Settings Management
# ============================================

@router.get("/settings", response_model=APIResponse)
async def get_all_settings(user: dict = Depends(require_admin)):
    """Get all application settings"""
    from db.encryption import decrypt_setting

    async with get_session() as session:
        settings_list = await SettingsRepository.get_all(session)

        # Group by category
        by_category = {}
        for s in settings_list:
            if s.category not in by_category:
                by_category[s.category] = []
            # Decrypt sensitive values for display
            display_value = decrypt_setting(s.key, s.value) if s.value else s.value
            by_category[s.category].append({
                "key": s.key,
                "value": display_value,
                "value_type": s.value_type,
                "description": s.description,
                "updated_at": s.updated_at.isoformat() if s.updated_at else None
            })

        return APIResponse(
            success=True,
            message=f"Found {len(settings_list)} settings",
            data={"settings": by_category}
        )


@router.get("/settings/{category}", response_model=APIResponse)
async def get_settings_by_category(
    category: str,
    user: dict = Depends(require_admin)
):
    """Get settings by category"""
    from db.encryption import decrypt_setting

    async with get_session() as session:
        settings_list = await SettingsRepository.get_by_category(session, category)

        return APIResponse(
            success=True,
            message=f"Found {len(settings_list)} settings in {category}",
            data={
                "settings": [
                    {
                        "key": s.key,
                        "value": decrypt_setting(s.key, s.value) if s.value else s.value,
                        "value_type": s.value_type,
                        "description": s.description,
                        "updated_at": s.updated_at.isoformat() if s.updated_at else None
                    }
                    for s in settings_list
                ]
            }
        )


@router.put("/settings/{key}", response_model=APIResponse)
async def update_setting(
    request: Request,
    key: str,
    user: dict = Depends(require_admin)
):
    """Update a setting"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)
    body = await request.json()
    value = body.get("value")

    if value is None:
        raise HTTPException(400, "Value is required")

    async with get_session() as session:
        # Get existing setting to preserve type
        existing = await SettingsRepository.get_raw(session, key)
        if not existing:
            raise HTTPException(404, "Setting not found")

        old_value = existing.value

        # Update the setting
        await SettingsRepository.set(
            session,
            key=key,
            value=value,
            value_type=existing.value_type,
            category=existing.category,
            description=existing.description
        )

        # Audit log
        await AuditLogRepository.log(
            session,
            action="setting_updated",
            entity_type="setting",
            actor_type="admin",
            actor_id=user["sub"],
            details={
                "key": key,
                "old_value": old_value,
                "new_value": str(value)
            },
            ip_address=client_ip
        )

        logger.info(f"Setting {key} updated by admin {user['username']}")

        # Clear BTCPay cache if BTCPay setting was updated
        if key.startswith("btcpay_"):
            from services.btcpay import clear_btcpay_settings_cache
            clear_btcpay_settings_cache()

        return APIResponse(
            success=True,
            message=f"Setting {key} updated"
        )


@router.post("/settings/bulk", response_model=APIResponse)
async def update_settings_bulk(
    request: Request,
    user: dict = Depends(require_admin)
):
    """Update multiple settings at once"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)
    body = await request.json()
    settings_data = body.get("settings", {})

    logger.info(f"Bulk settings update received: {list(settings_data.keys())}")

    if not settings_data:
        raise HTTPException(400, "No settings provided")

    # Log BTCPay API key if present (first 8 chars only)
    if "btcpay_api_key" in settings_data:
        api_key = settings_data["btcpay_api_key"]
        logger.info(f"Received btcpay_api_key: len={len(api_key) if api_key else 0}, starts={api_key[:8] if api_key and len(api_key) > 8 else api_key}")

    updated_count = 0

    async with get_session() as session:
        for key, value in settings_data.items():
            existing = await SettingsRepository.get_raw(session, key)
            if existing:
                old_value = existing.value

                await SettingsRepository.set(
                    session,
                    key=key,
                    value=value,
                    value_type=existing.value_type,
                    category=existing.category,
                    description=existing.description
                )

                await AuditLogRepository.log(
                    session,
                    action="setting_updated",
                    entity_type="setting",
                    actor_type="admin",
                    actor_id=user["sub"],
                    details={
                        "key": key,
                        "old_value": old_value,
                        "new_value": str(value)
                    },
                    ip_address=client_ip
                )

                updated_count += 1

        logger.info(f"{updated_count} settings updated by admin {user['username']}")

        # Verify btcpay_api_key was saved correctly
        if "btcpay_api_key" in settings_data:
            saved = await SettingsRepository.get_raw(session, "btcpay_api_key")
            logger.info(f"Verified saved btcpay_api_key in DB: {saved.value[:30] if saved and saved.value else 'None'}...")

        # Clear BTCPay cache if any BTCPay setting was updated
        if any(key.startswith("btcpay_") for key in settings_data.keys()):
            from services.btcpay import clear_btcpay_settings_cache
            clear_btcpay_settings_cache()

        return APIResponse(
            success=True,
            message=f"{updated_count} settings updated"
        )


@router.post("/settings/reset-defaults", response_model=APIResponse)
async def reset_settings_to_defaults(
    request: Request,
    user: dict = Depends(require_admin)
):
    """Reset all settings to defaults"""
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        # Delete all settings
        from sqlalchemy import delete
        from db.models import AppSetting
        await session.execute(delete(AppSetting))

        # Re-create defaults
        await SettingsRepository.ensure_defaults(session)

        await AuditLogRepository.log(
            session,
            action="settings_reset",
            entity_type="setting",
            actor_type="admin",
            actor_id=user["sub"],
            details={"action": "reset_to_defaults"},
            ip_address=client_ip
        )

        logger.info(f"Settings reset to defaults by admin {user['username']}")

        # Clear BTCPay cache since settings were reset
        from services.btcpay import clear_btcpay_settings_cache
        clear_btcpay_settings_cache()

        return APIResponse(
            success=True,
            message="Settings reset to defaults"
        )
