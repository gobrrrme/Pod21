"""
POD21 Pydantic Schemas
Strict validation for all API inputs/outputs
"""
from pydantic import BaseModel, Field, field_validator, EmailStr
from typing import Optional, List
from datetime import datetime
from enum import Enum
import re


# ============================================
# Enums
# ============================================

class ProviderStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    SUSPENDED = "suspended"
    REJECTED = "rejected"


class OrderStatus(str, Enum):
    NEW = "new"
    ASSIGNED = "assigned"
    PRINTING = "printing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    PAID = "paid"
    EXPIRED = "expired"
    FAILED = "failed"


class FilamentType(str, Enum):
    PLA = "PLA"
    PETG = "PETG"


# ============================================
# Base Schemas
# ============================================

class NostrPubkey(BaseModel):
    """Validated Nostr public key"""
    pubkey: str = Field(..., min_length=64, max_length=64)

    @field_validator("pubkey")
    @classmethod
    def validate_hex(cls, v: str) -> str:
        if not re.match(r"^[0-9a-fA-F]{64}$", v):
            raise ValueError("Invalid Nostr public key format (must be 64 hex chars)")
        return v.lower()


class LightningAddress(BaseModel):
    """Validated Lightning Address"""
    address: str = Field(..., min_length=3, max_length=255)

    @field_validator("address")
    @classmethod
    def validate_lightning_address(cls, v: str) -> str:
        # Lightning address format: user@domain
        if not re.match(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$", v):
            raise ValueError("Invalid Lightning Address format")
        return v.lower()


# ============================================
# Provider Schemas
# ============================================

class ProviderBase(BaseModel):
    """Base provider data"""
    name: str = Field(..., min_length=2, max_length=100)
    lightning_address: str = Field(..., min_length=3, max_length=255)
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)  # State/Province/Bundesland
    country: Optional[str] = Field(None, max_length=100)
    bio: Optional[str] = Field(None, max_length=1000)
    website_url: Optional[str] = Field(None, max_length=255)
    logo_url: Optional[str] = Field(None, max_length=500)
    # Nostr profile data
    nostr_name: Optional[str] = Field(None, max_length=100)
    nostr_picture: Optional[str] = Field(None, max_length=500)
    nostr_nip05: Optional[str] = Field(None, max_length=255)
    nostr_about: Optional[str] = Field(None, max_length=2000)

    @field_validator("lightning_address")
    @classmethod
    def validate_ln_address(cls, v: str) -> str:
        if not re.match(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$", v):
            raise ValueError("Invalid Lightning Address")
        return v.lower()

    @field_validator("website_url")
    @classmethod
    def validate_url(cls, v: Optional[str]) -> Optional[str]:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v


class ProviderCreate(ProviderBase):
    """Create provider request"""
    nostr_pubkey: str = Field(..., min_length=64, max_length=64)

    @field_validator("nostr_pubkey")
    @classmethod
    def validate_pubkey(cls, v: str) -> str:
        if not re.match(r"^[0-9a-fA-F]{64}$", v):
            raise ValueError("Invalid Nostr public key")
        return v.lower()


class ProviderUpdate(BaseModel):
    """Update provider request"""
    name: Optional[str] = Field(None, min_length=2, max_length=100)
    lightning_address: Optional[str] = Field(None, min_length=3, max_length=255)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)
    country: Optional[str] = Field(None, max_length=100)
    bio: Optional[str] = Field(None, max_length=1000)
    website_url: Optional[str] = Field(None, max_length=255)
    logo_url: Optional[str] = Field(None, max_length=500)
    is_active: Optional[bool] = None


class ProviderResponse(ProviderBase):
    """Provider response"""
    id: int
    nostr_pubkey: str
    nostr_npub: Optional[str] = None
    status: ProviderStatus
    is_active: bool
    rating: float
    total_orders: int
    created_at: datetime

    class Config:
        from_attributes = True


class ProviderPublic(BaseModel):
    """Public provider info (for globe)"""
    id: int
    name: str
    latitude: float
    longitude: float
    city: Optional[str] = None
    country: Optional[str] = None
    logo_url: Optional[str] = None
    rating: float
    total_orders: int

    class Config:
        from_attributes = True


# ============================================
# Order Schemas
# ============================================

class OrderBase(BaseModel):
    """Base order data"""
    filename: str = Field(..., min_length=1, max_length=255)
    quality: str = Field(..., min_length=1, max_length=100)
    material_type: FilamentType
    color: Optional[str] = Field(None, max_length=50)


class OrderCreate(OrderBase):
    """Create order request"""
    customer_email: Optional[EmailStr] = None
    customer_nostr_pubkey: Optional[str] = Field(None, min_length=64, max_length=64)
    shipping_address: Optional[str] = Field(None, max_length=500)
    provider_id: Optional[int] = None  # Auto-assign if not specified
    customer_latitude: Optional[float] = Field(None, ge=-90, le=90)
    customer_longitude: Optional[float] = Field(None, ge=-180, le=180)

    @field_validator("customer_nostr_pubkey")
    @classmethod
    def validate_customer_pubkey(cls, v: Optional[str]) -> Optional[str]:
        if v and not re.match(r"^[0-9a-fA-F]{64}$", v):
            raise ValueError("Invalid Nostr public key")
        return v.lower() if v else None


class OrderResponse(OrderBase):
    """Order response"""
    id: int
    order_uuid: str
    provider_id: Optional[int]
    customer_email: Optional[str]
    total_price_sats: int
    platform_fee_sats: int
    provider_payout_sats: int
    payment_status: PaymentStatus
    order_status: OrderStatus
    btcpay_invoice_id: Optional[str]
    shipping_address: Optional[str]
    tracking_number: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class OrderStatusUpdate(BaseModel):
    """Update order status"""
    order_status: OrderStatus
    tracking_number: Optional[str] = Field(None, max_length=100)


# ============================================
# Payment Schemas
# ============================================

class PaymentCreate(BaseModel):
    """Create payment request with shipping data"""
    order_uuid: str = Field(..., min_length=36, max_length=36)
    # Shipping information
    shipping_name: Optional[str] = Field(None, max_length=255)
    shipping_street: Optional[str] = Field(None, max_length=500)
    shipping_postal_code: Optional[str] = Field(None, max_length=20)
    shipping_city: Optional[str] = Field(None, max_length=100)
    shipping_country: Optional[str] = Field(None, max_length=100)
    customer_email: Optional[EmailStr] = None


class InvoiceResponse(BaseModel):
    """BTCPay invoice response"""
    invoice_id: str
    checkout_url: str
    amount_sats: int
    status: str
    expires_at: datetime


class PaymentWebhook(BaseModel):
    """BTCPay webhook payload"""
    invoice_id: str = Field(..., alias="invoiceId")
    type: str
    timestamp: int
    store_id: str = Field(..., alias="storeId")

    class Config:
        populate_by_name = True


# ============================================
# Auth Schemas
# ============================================

class NostrChallenge(BaseModel):
    """Nostr login challenge"""
    challenge: str
    expires_at: datetime


class NostrLoginRequest(BaseModel):
    """Nostr login with signed event"""
    id: str = Field(..., min_length=64, max_length=64)
    pubkey: str = Field(..., min_length=64, max_length=64)
    created_at: int
    kind: int
    tags: List[List[str]]
    content: str
    sig: str = Field(..., min_length=128, max_length=128)

    @field_validator("kind")
    @classmethod
    def validate_kind(cls, v: int) -> int:
        if v != 22242:  # NIP-98 Auth
            raise ValueError("Invalid event kind for auth")
        return v


class TokenResponse(BaseModel):
    """JWT token response"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int


# ============================================
# Slicing Schemas
# ============================================

class SlicingRequest(BaseModel):
    """Slicing job request"""
    quality: str = Field(..., min_length=1, max_length=100)
    filament_type: FilamentType


class SlicingResult(BaseModel):
    """Slicing job result"""
    success: bool
    quality: str
    filament_type: str
    filament_used_g: float
    filament_used_m: float
    print_time_minutes: float
    max_z_height: float
    material_cost_eur: float
    electricity_cost_eur: float
    total_cost_eur: float
    total_cost_sats: int
    export_filename: Optional[str] = None


# ============================================
# Admin Schemas
# ============================================

class AdminLogin(BaseModel):
    """Admin login request"""
    username: str = Field(..., min_length=1, max_length=50)
    password: str = Field(..., min_length=1, max_length=100)


class AdminStats(BaseModel):
    """Platform statistics"""
    total_providers: int
    active_providers: int
    pending_providers: int
    total_orders: int
    orders_today: int
    total_revenue_sats: int
    platform_fees_sats: int


# ============================================
# API Responses
# ============================================

class APIResponse(BaseModel):
    """Standard API response"""
    success: bool
    message: str
    data: Optional[dict] = None


class ErrorResponse(BaseModel):
    """Error response"""
    success: bool = False
    error: str
    detail: Optional[str] = None


class PaginatedResponse(BaseModel):
    """Paginated list response"""
    items: List
    total: int
    page: int
    per_page: int
    pages: int
