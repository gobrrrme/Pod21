"""
POD21 API Routers
"""
from routers.auth import router as auth_router
from routers.provider import router as provider_router
from routers.payment import router as payment_router
from routers.admin import router as admin_router
from routers.slicing import router as slicing_router

__all__ = [
    "auth_router",
    "provider_router",
    "payment_router",
    "admin_router",
    "slicing_router",
]
