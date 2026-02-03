"""
POD21 Database Module
"""
from db.database import (
    engine,
    async_session_factory,
    get_session,
    init_db,
    close_db,
    ProviderRepository,
    UserRepository,
    OrderRepository,
    AdminRepository,
    AuthChallengeRepository,
    LoginCodeRepository,
    AuditLogRepository,
    APIKeyRepository,
    SettingsRepository,
    SliceResultRepository
)
from db.models import (
    Base,
    Provider,
    ProviderMaterial,
    ProviderAPIKey,
    User,
    Order,
    PaymentSplit,
    Admin,
    AuthChallenge,
    LoginCode,
    AuditLog,
    AppSetting,
    SliceResult,
    NostrBotMessage,
    ProviderStatusEnum,
    OrderStatusEnum,
    PaymentStatusEnum,
    NostrMessageStatusEnum
)

__all__ = [
    # Database
    "engine",
    "async_session_factory",
    "get_session",
    "init_db",
    "close_db",
    # Repositories
    "ProviderRepository",
    "UserRepository",
    "OrderRepository",
    "AdminRepository",
    "AuthChallengeRepository",
    "LoginCodeRepository",
    "AuditLogRepository",
    "APIKeyRepository",
    "SettingsRepository",
    "SliceResultRepository",
    # Models
    "Base",
    "Provider",
    "ProviderMaterial",
    "ProviderAPIKey",
    "User",
    "Order",
    "PaymentSplit",
    "Admin",
    "AuthChallenge",
    "LoginCode",
    "AuditLog",
    "AppSetting",
    "SliceResult",
    "NostrBotMessage",
    # Enums
    "ProviderStatusEnum",
    "OrderStatusEnum",
    "PaymentStatusEnum",
    "NostrMessageStatusEnum",
]
