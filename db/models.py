"""
POD21 SQLAlchemy ORM Models
Async-compatible database models
"""
from sqlalchemy import (
    Column, Integer, String, Float, Boolean, DateTime, Text,
    ForeignKey, BigInteger, Index, Enum as SQLEnum
)
from sqlalchemy.orm import relationship, declarative_base
from sqlalchemy.sql import func
from datetime import datetime
import enum

Base = declarative_base()


# ============================================
# Enums
# ============================================

class ProviderStatusEnum(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    SUSPENDED = "suspended"
    REJECTED = "rejected"


class OrderStatusEnum(str, enum.Enum):
    NEW = "new"
    ASSIGNED = "assigned"
    PRINTING = "printing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


class PaymentStatusEnum(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    PAID = "paid"
    EXPIRED = "expired"
    FAILED = "failed"
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"


# ============================================
# Provider Model
# ============================================

class Provider(Base):
    __tablename__ = "providers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    nostr_pubkey = Column(String(64), unique=True, nullable=False, index=True)
    nostr_npub = Column(String(100), nullable=True)
    name = Column(String(100), nullable=False)
    logo_url = Column(String(500), nullable=True)
    bio = Column(Text, nullable=True)

    # Nostr profile data (fetched from relays)
    nostr_name = Column(String(100), nullable=True)  # Display name from Nostr profile
    nostr_picture = Column(String(500), nullable=True)
    nostr_nip05 = Column(String(255), nullable=True)
    nostr_about = Column(Text, nullable=True)

    # Location
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)  # State/Province/Bundesland
    country = Column(String(100), nullable=True)

    # Payment
    lightning_address = Column(String(255), nullable=False)
    website_url = Column(String(255), nullable=True)
    shipping_cost_sats = Column(Integer, default=0)  # Shipping cost in satoshis

    # Status
    status = Column(
        SQLEnum(ProviderStatusEnum),
        default=ProviderStatusEnum.PENDING,
        nullable=False
    )
    is_active = Column(Boolean, default=False)

    # Stats
    rating = Column(Float, default=0.0)
    total_orders = Column(Integer, default=0)

    # Timestamps
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    # Relationships
    materials = relationship("ProviderMaterial", back_populates="provider", cascade="all, delete-orphan")
    orders = relationship("Order", back_populates="provider")
    api_keys = relationship("ProviderAPIKey", back_populates="provider", cascade="all, delete-orphan")

    # Indexes
    __table_args__ = (
        Index("idx_provider_location", "latitude", "longitude"),
        Index("idx_provider_status", "status", "is_active"),
    )


# ============================================
# User Model (Customers)
# ============================================

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    nostr_pubkey = Column(String(64), unique=True, nullable=False, index=True)
    nostr_npub = Column(String(100), nullable=True)

    # Nostr profile data (fetched from relays)
    nostr_name = Column(String(100), nullable=True)
    nostr_picture = Column(String(500), nullable=True)
    nostr_nip05 = Column(String(255), nullable=True)
    nostr_about = Column(Text, nullable=True)

    # Lightning for refunds
    lightning_address = Column(String(255), nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    last_login = Column(DateTime, nullable=True)

    # Soft delete
    deleted_at = Column(DateTime, nullable=True)

    # Relationships
    orders = relationship("Order", back_populates="user")


# ============================================
# Provider Materials
# ============================================

class ProviderMaterial(Base):
    __tablename__ = "provider_materials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider_id = Column(Integer, ForeignKey("providers.id", ondelete="CASCADE"), nullable=False)
    material_type = Column(String(50), nullable=False)  # PLA, PETG, ABS
    colors = Column(Text, nullable=True)  # JSON array
    price_modifier = Column(Float, default=1.0)

    # Relationships
    provider = relationship("Provider", back_populates="materials")


# ============================================
# Provider API Keys
# ============================================

class ProviderAPIKey(Base):
    __tablename__ = "provider_api_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider_id = Column(Integer, ForeignKey("providers.id", ondelete="CASCADE"), nullable=False)
    api_key = Column(String(64), unique=True, nullable=False, index=True)
    api_secret = Column(String(128), nullable=False)
    name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)
    last_used = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=func.now())

    # Relationships
    provider = relationship("Provider", back_populates="api_keys")


# ============================================
# Order Model
# ============================================

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_uuid = Column(String(36), unique=True, nullable=False, index=True)

    # Customer
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    customer_email = Column(Text, nullable=True)  # Encrypted
    customer_nostr_pubkey = Column(String(64), nullable=True)

    # Provider
    provider_id = Column(Integer, ForeignKey("providers.id"), nullable=True)

    # File
    filename = Column(String(255), nullable=False)
    original_filename = Column(String(255), nullable=True)
    file_path = Column(String(500), nullable=True)
    result_id = Column(String(8), nullable=True)  # Reference to slice result cache

    # Print Settings
    quality = Column(String(100), nullable=False)
    material_type = Column(String(50), nullable=False)
    color = Column(String(50), nullable=True)

    # Pricing (in satoshis)
    base_price_sats = Column(BigInteger, nullable=False)  # Print cost without shipping
    shipping_cost_sats = Column(BigInteger, default=0)  # Shipping from provider
    total_price_sats = Column(BigInteger, nullable=False)  # base + shipping
    platform_fee_sats = Column(BigInteger, nullable=False)
    provider_payout_sats = Column(BigInteger, nullable=False)

    # Payment
    btcpay_invoice_id = Column(String(100), nullable=True, index=True)
    payment_status = Column(
        SQLEnum(PaymentStatusEnum),
        default=PaymentStatusEnum.PENDING,
        nullable=False
    )

    # Order Status
    order_status = Column(
        SQLEnum(OrderStatusEnum),
        default=OrderStatusEnum.NEW,
        nullable=False
    )

    # Shipping (structured) - using Text for encrypted fields
    shipping_address = Column(Text, nullable=True)  # Legacy single-field address (encrypted)
    shipping_name = Column(Text, nullable=True)  # Encrypted
    shipping_street = Column(Text, nullable=True)  # Encrypted
    shipping_city = Column(Text, nullable=True)  # Encrypted
    shipping_country = Column(String(100), nullable=True)  # Not encrypted (for filtering)
    shipping_postal_code = Column(Text, nullable=True)  # Encrypted
    tracking_number = Column(String(100), nullable=True)
    tracking_url = Column(String(500), nullable=True)

    # Provider Payout
    btcpay_payout_id = Column(String(100), nullable=True)  # BTCPay payout request ID

    # Notification tracking
    customer_notified = Column(Boolean, default=False)

    # Timestamps
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    paid_at = Column(DateTime, nullable=True)
    shipped_at = Column(DateTime, nullable=True)

    # Refund tracking
    refund_amount_sats = Column(BigInteger, nullable=True)  # Amount to refund
    btcpay_refund_id = Column(String(100), nullable=True)  # BTCPay payout request ID for refund

    # Relationships
    user = relationship("User", back_populates="orders")
    provider = relationship("Provider", back_populates="orders")
    payment_splits = relationship("PaymentSplit", back_populates="order", cascade="all, delete-orphan")

    # Indexes
    __table_args__ = (
        Index("idx_order_status", "payment_status", "order_status"),
        Index("idx_order_provider", "provider_id", "created_at"),
        Index("idx_order_user", "user_id"),
    )


# ============================================
# Payment Split Model
# ============================================

class PaymentSplit(Base):
    __tablename__ = "payment_splits"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)

    # BTCPay Invoice
    btcpay_invoice_id = Column(String(100), nullable=False)

    # Amounts
    total_received_sats = Column(BigInteger, nullable=False)
    platform_fee_sats = Column(BigInteger, nullable=False)
    provider_payout_sats = Column(BigInteger, nullable=False)

    # Payout Status
    provider_paid = Column(Boolean, default=False)
    provider_payment_hash = Column(String(64), nullable=True)
    provider_paid_at = Column(DateTime, nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=func.now())

    # Relationships
    order = relationship("Order", back_populates="payment_splits")


# ============================================
# Admin Model
# ============================================

class Admin(Base):
    __tablename__ = "admins"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), unique=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=func.now())
    last_login = Column(DateTime, nullable=True)


# ============================================
# Session Model (for Nostr auth challenges)
# ============================================

class AuthChallenge(Base):
    __tablename__ = "auth_challenges"

    id = Column(Integer, primary_key=True, autoincrement=True)
    challenge = Column(String(64), unique=True, nullable=False, index=True)
    client_ip = Column(String(45), nullable=True)
    created_at = Column(DateTime, default=func.now())
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)


# ============================================
# Audit Log Model
# ============================================

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    action = Column(String(100), nullable=False)
    entity_type = Column(String(50), nullable=True)  # provider, order, etc.
    entity_id = Column(Integer, nullable=True)
    actor_type = Column(String(20), nullable=True)  # admin, provider, system
    actor_id = Column(String(64), nullable=True)
    details = Column(Text, nullable=True)  # JSON
    ip_address = Column(String(45), nullable=True)
    created_at = Column(DateTime, default=func.now(), index=True)

    __table_args__ = (
        Index("idx_audit_entity", "entity_type", "entity_id"),
        Index("idx_audit_actor", "actor_type", "actor_id"),
    )


# ============================================
# App Settings Model
# ============================================

class AppSetting(Base):
    """Key-value store for application settings"""
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(100), unique=True, nullable=False, index=True)
    value = Column(Text, nullable=True)
    value_type = Column(String(20), default="string")  # string, int, float, bool, json
    category = Column(String(50), default="general")  # pricing, btcpay, system, etc.
    description = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


# ============================================
# Slice Result Model (for persistence)
# ============================================

class SliceResult(Base):
    """Stores slice results for persistence across restarts"""
    __tablename__ = "slice_results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    result_id = Column(String(8), unique=True, nullable=False, index=True)

    # File info
    original_filename = Column(String(255), nullable=False)
    quality = Column(String(100), nullable=False)
    filament_type = Column(String(50), nullable=False)

    # Slice data (JSON)
    result_data = Column(Text, nullable=False)  # JSON string of all result fields

    # Gcode content (can be large)
    gcode_content = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=func.now(), index=True)
    expires_at = Column(DateTime, nullable=False)

    __table_args__ = (
        Index("idx_slice_result_expires", "expires_at"),
    )


# ============================================
# Nostr Bot Message Model
# ============================================

class NostrMessageStatusEnum(str, enum.Enum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    RECEIVED = "received"


# ============================================
# Login Code Model (for passwordless auth via Nostr DM)
# ============================================

class LoginCode(Base):
    """
    Secure login codes sent via Nostr DM for users without browser extensions.
    All sensitive data is encrypted at rest.
    """
    __tablename__ = "login_codes"

    id = Column(Integer, primary_key=True, autoincrement=True)

    # Hashed pubkey for lookup (SHA256 of hex pubkey)
    # We hash instead of encrypt so we can still do lookups
    pubkey_hash = Column(String(64), nullable=False, index=True)

    # Encrypted fields for maximum security
    code_encrypted = Column(Text, nullable=False)  # Encrypted 6-digit code
    pubkey_encrypted = Column(Text, nullable=False)  # Encrypted original pubkey
    client_ip_encrypted = Column(Text, nullable=True)  # Encrypted IP address

    # Security tracking
    attempt_count = Column(Integer, default=0)  # Failed verification attempts
    max_attempts = Column(Integer, default=5)  # Max attempts before invalidation

    # Status
    used = Column(Boolean, default=False)
    sent_via_nostr = Column(Boolean, default=False)  # Whether DM was successfully sent

    # Timestamps
    created_at = Column(DateTime, default=func.now())
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_login_code_lookup", "pubkey_hash", "used", "expires_at"),
    )


class NostrBotMessage(Base):
    """Tracks Nostr DM messages sent/received by the bot"""
    __tablename__ = "nostr_bot_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True)

    # Message direction and parties
    direction = Column(String(10), nullable=False)  # "inbound" or "outbound"
    recipient_pubkey = Column(String(64), nullable=True)  # For outbound
    sender_pubkey = Column(String(64), nullable=True)  # For inbound

    # Nostr event details
    nostr_event_id = Column(String(64), unique=True, nullable=True)
    content_encrypted = Column(Text, nullable=True)  # NIP-04 encrypted content
    content_plain = Column(Text, nullable=True)  # Decrypted content (for our records)

    # Status tracking
    status = Column(
        SQLEnum(NostrMessageStatusEnum),
        default=NostrMessageStatusEnum.PENDING,
        nullable=False
    )
    error_message = Column(Text, nullable=True)
    retry_count = Column(Integer, default=0)

    # Timestamps
    created_at = Column(DateTime, default=func.now())
    sent_at = Column(DateTime, nullable=True)

    # Relationships
    order = relationship("Order", backref="nostr_messages")

    __table_args__ = (
        Index("idx_nostr_message_status", "status"),
        Index("idx_nostr_message_order", "order_id"),
    )
