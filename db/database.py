"""
POD21 Database Layer
Async SQLAlchemy with connection pooling
"""
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from sqlalchemy import select, update, delete, func, and_, or_
from sqlalchemy.exc import IntegrityError
from contextlib import asynccontextmanager
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta
import hashlib
import secrets
import logging
import json

from config import settings
from db.models import (
    Base, Provider, ProviderMaterial, ProviderAPIKey, User,
    Order, PaymentSplit, Admin, AuthChallenge, AuditLog, AppSetting,
    LoginCode, ProviderStatusEnum, OrderStatusEnum, PaymentStatusEnum
)
from db.encryption import encrypt_setting, decrypt_setting, encrypt, decrypt

# Import bcrypt for secure password hashing
from passlib.context import CryptContext
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

logger = logging.getLogger(__name__)

# ============================================
# Engine & Session Factory
# ============================================

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False
)


@asynccontextmanager
async def get_session():
    """Async context manager for database sessions"""
    session = async_session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def init_db():
    """Initialize database tables"""
    import asyncio

    async with engine.begin() as conn:
        try:
            # checkfirst=True is default, but we also catch exceptions
            # for race conditions with multiple workers
            await conn.run_sync(Base.metadata.create_all)
        except Exception as e:
            # Tables may already exist from another worker - that's OK
            if "already exists" not in str(e):
                raise
            logger.debug(f"Tables already created by another worker: {e}")

    logger.info("Database initialized")


async def close_db():
    """Close database connections"""
    await engine.dispose()


# ============================================
# Provider Repository
# ============================================

class ProviderRepository:
    """Provider CRUD operations"""

    @staticmethod
    async def create(session: AsyncSession, data: Dict[str, Any]) -> Provider:
        """Create new provider"""
        provider = Provider(**data)
        session.add(provider)
        await session.flush()
        await session.refresh(provider)
        return provider

    @staticmethod
    async def get_by_id(session: AsyncSession, provider_id: int) -> Optional[Provider]:
        """Get provider by ID"""
        result = await session.execute(
            select(Provider)
            .options(selectinload(Provider.materials))
            .where(Provider.id == provider_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_pubkey(session: AsyncSession, pubkey: str) -> Optional[Provider]:
        """Get provider by Nostr public key"""
        result = await session.execute(
            select(Provider)
            .options(selectinload(Provider.materials))
            .where(Provider.nostr_pubkey == pubkey.lower())
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_all(
        session: AsyncSession,
        status: Optional[ProviderStatusEnum] = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0
    ) -> List[Provider]:
        """Get all providers with optional filters"""
        query = select(Provider).options(selectinload(Provider.materials))

        if status:
            query = query.where(Provider.status == status)
        if active_only:
            query = query.where(Provider.is_active == True)

        query = query.order_by(Provider.created_at.desc())
        query = query.limit(limit).offset(offset)

        result = await session.execute(query)
        return list(result.scalars().all())

    @staticmethod
    async def get_active_for_globe(session: AsyncSession) -> List[Provider]:
        """Get active providers for globe display"""
        result = await session.execute(
            select(Provider)
            .where(
                and_(
                    Provider.status == ProviderStatusEnum.APPROVED,
                    Provider.is_active == True
                )
            )
            .order_by(Provider.rating.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def update(
        session: AsyncSession,
        provider_id: int,
        data: Dict[str, Any]
    ) -> Optional[Provider]:
        """Update provider"""
        await session.execute(
            update(Provider)
            .where(Provider.id == provider_id)
            .values(**data, updated_at=datetime.utcnow())
        )
        return await ProviderRepository.get_by_id(session, provider_id)

    @staticmethod
    async def update_status(
        session: AsyncSession,
        provider_id: int,
        status: ProviderStatusEnum
    ) -> Optional[Provider]:
        """Update provider status"""
        return await ProviderRepository.update(
            session, provider_id, {"status": status}
        )

    @staticmethod
    async def increment_orders(session: AsyncSession, provider_id: int):
        """Increment provider order count"""
        await session.execute(
            update(Provider)
            .where(Provider.id == provider_id)
            .values(total_orders=Provider.total_orders + 1)
        )

    @staticmethod
    async def count(
        session: AsyncSession,
        status: Optional[ProviderStatusEnum] = None
    ) -> int:
        """Count providers"""
        query = select(func.count(Provider.id))
        if status:
            query = query.where(Provider.status == status)
        result = await session.execute(query)
        return result.scalar() or 0


# ============================================
# User Repository
# ============================================

class UserRepository:
    """User (Customer) CRUD operations"""

    @staticmethod
    async def create(session: AsyncSession, data: Dict[str, Any]) -> User:
        """Create new user"""
        user = User(**data)
        session.add(user)
        await session.flush()
        await session.refresh(user)
        return user

    @staticmethod
    async def get_by_id(session: AsyncSession, user_id: int) -> Optional[User]:
        """Get user by ID"""
        result = await session.execute(
            select(User).where(
                and_(User.id == user_id, User.deleted_at.is_(None))
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_pubkey(session: AsyncSession, pubkey: str) -> Optional[User]:
        """Get user by Nostr public key"""
        result = await session.execute(
            select(User).where(
                and_(User.nostr_pubkey == pubkey.lower(), User.deleted_at.is_(None))
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_or_create(session: AsyncSession, pubkey: str) -> User:
        """Get existing user or create new one"""
        user = await UserRepository.get_by_pubkey(session, pubkey)
        if not user:
            user = await UserRepository.create(session, {
                "nostr_pubkey": pubkey.lower()
            })
        return user

    @staticmethod
    async def update(
        session: AsyncSession,
        user_id: int,
        data: Dict[str, Any]
    ) -> Optional[User]:
        """Update user"""
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(**data, updated_at=datetime.utcnow())
        )
        return await UserRepository.get_by_id(session, user_id)

    @staticmethod
    async def update_last_login(session: AsyncSession, user_id: int):
        """Update last login timestamp"""
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(last_login=datetime.utcnow())
        )

    @staticmethod
    async def soft_delete(session: AsyncSession, user_id: int) -> bool:
        """Soft delete user (set deleted_at timestamp)"""
        result = await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(deleted_at=datetime.utcnow())
        )
        return result.rowcount > 0

    @staticmethod
    async def get_orders(
        session: AsyncSession,
        user_id: int,
        limit: int = 50,
        offset: int = 0
    ) -> List[Order]:
        """Get orders for a user"""
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.provider))
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())


# ============================================
# Order Repository
# ============================================

class OrderRepository:
    """Order CRUD operations"""

    @staticmethod
    async def create(session: AsyncSession, data: Dict[str, Any]) -> Order:
        """Create new order"""
        if "order_uuid" not in data:
            import uuid
            data["order_uuid"] = str(uuid.uuid4())

        order = Order(**data)
        session.add(order)
        await session.flush()
        await session.refresh(order)
        return order

    @staticmethod
    async def get_by_uuid(session: AsyncSession, order_uuid: str) -> Optional[Order]:
        """Get order by UUID"""
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.provider))
            .where(Order.order_uuid == order_uuid)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_invoice_id(session: AsyncSession, invoice_id: str) -> Optional[Order]:
        """Get order by BTCPay invoice ID"""
        result = await session.execute(
            select(Order)
            .options(selectinload(Order.provider))
            .where(Order.btcpay_invoice_id == invoice_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_provider(
        session: AsyncSession,
        provider_id: int,
        limit: int = 50,
        offset: int = 0
    ) -> List[Order]:
        """Get orders for a provider"""
        result = await session.execute(
            select(Order)
            .where(Order.provider_id == provider_id)
            .order_by(Order.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_all(
        session: AsyncSession,
        payment_status: Optional[PaymentStatusEnum] = None,
        order_status: Optional[OrderStatusEnum] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[Order]:
        """Get all orders with optional filters"""
        query = select(Order).options(selectinload(Order.provider))

        if payment_status:
            query = query.where(Order.payment_status == payment_status)
        if order_status:
            query = query.where(Order.order_status == order_status)

        query = query.order_by(Order.created_at.desc())
        query = query.limit(limit).offset(offset)

        result = await session.execute(query)
        return list(result.scalars().all())

    @staticmethod
    async def update(
        session: AsyncSession,
        order_uuid: str,
        data: Dict[str, Any]
    ) -> Optional[Order]:
        """Update order"""
        await session.execute(
            update(Order)
            .where(Order.order_uuid == order_uuid)
            .values(**data, updated_at=datetime.utcnow())
        )
        return await OrderRepository.get_by_uuid(session, order_uuid)

    @staticmethod
    async def update_payment_status(
        session: AsyncSession,
        order_uuid: str,
        status: PaymentStatusEnum,
        invoice_id: Optional[str] = None
    ) -> Optional[Order]:
        """Update order payment status"""
        data = {"payment_status": status}
        if invoice_id:
            data["btcpay_invoice_id"] = invoice_id
        if status == PaymentStatusEnum.PAID:
            data["paid_at"] = datetime.utcnow()
        return await OrderRepository.update(session, order_uuid, data)

    @staticmethod
    async def count(
        session: AsyncSession,
        since: Optional[datetime] = None
    ) -> int:
        """Count orders"""
        query = select(func.count(Order.id))
        if since:
            query = query.where(Order.created_at >= since)
        result = await session.execute(query)
        return result.scalar() or 0

    @staticmethod
    async def total_revenue(session: AsyncSession) -> int:
        """Get total revenue in sats"""
        result = await session.execute(
            select(func.sum(Order.total_price_sats))
            .where(Order.payment_status == PaymentStatusEnum.PAID)
        )
        return result.scalar() or 0

    @staticmethod
    async def total_fees(session: AsyncSession) -> int:
        """Get total platform fees in sats"""
        result = await session.execute(
            select(func.sum(Order.platform_fee_sats))
            .where(Order.payment_status == PaymentStatusEnum.PAID)
        )
        return result.scalar() or 0


# ============================================
# Admin Repository
# ============================================

class AdminRepository:
    """Admin CRUD operations"""

    @staticmethod
    def _hash_password(password: str) -> str:
        """Hash password with bcrypt (secure against brute force)"""
        return pwd_context.hash(password)

    @staticmethod
    def _verify_password_hash(password: str, password_hash: str) -> bool:
        """Verify password against bcrypt hash, with SHA256 fallback for migration"""
        # Try bcrypt first (new format)
        if password_hash.startswith("$2"):
            return pwd_context.verify(password, password_hash)
        # Fallback to SHA256 for legacy hashes (migration support)
        legacy_hash = hashlib.sha256(password.encode()).hexdigest()
        return password_hash == legacy_hash

    @staticmethod
    async def create(
        session: AsyncSession,
        username: str,
        password: str
    ) -> Admin:
        """Create admin user"""
        admin = Admin(
            username=username,
            password_hash=AdminRepository._hash_password(password)
        )
        session.add(admin)
        await session.flush()
        return admin

    @staticmethod
    async def get_by_username(session: AsyncSession, username: str) -> Optional[Admin]:
        """Get admin by username"""
        result = await session.execute(
            select(Admin).where(Admin.username == username)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def verify_password(
        session: AsyncSession,
        username: str,
        password: str
    ) -> Optional[Admin]:
        """Verify admin password"""
        admin = await AdminRepository.get_by_username(session, username)
        if not admin:
            return None

        if not AdminRepository._verify_password_hash(password, admin.password_hash):
            return None

        # Upgrade legacy SHA256 hash to bcrypt if needed
        if not admin.password_hash.startswith("$2"):
            new_hash = AdminRepository._hash_password(password)
            await session.execute(
                update(Admin)
                .where(Admin.id == admin.id)
                .values(password_hash=new_hash)
            )
            logger.info(f"Upgraded admin {username} password to bcrypt")

        # Update last login
        await session.execute(
            update(Admin)
            .where(Admin.id == admin.id)
            .values(last_login=datetime.utcnow())
        )

        return admin

    @staticmethod
    async def ensure_admin_exists(session: AsyncSession):
        """Ensure at least one admin exists"""
        count = await session.execute(select(func.count(Admin.id)))
        if count.scalar() == 0:
            await AdminRepository.create(
                session,
                settings.admin_username,
                settings.admin_password
            )
            logger.info(f"Created default admin user: {settings.admin_username}")


# ============================================
# Auth Challenge Repository
# ============================================

class AuthChallengeRepository:
    """Auth challenge operations"""

    @staticmethod
    async def create(
        session: AsyncSession,
        client_ip: Optional[str] = None,
        expires_in: int = 300
    ) -> AuthChallenge:
        """Create new auth challenge"""
        challenge = AuthChallenge(
            challenge=secrets.token_hex(32),
            client_ip=client_ip,
            expires_at=datetime.utcnow() + timedelta(seconds=expires_in)
        )
        session.add(challenge)
        await session.flush()
        return challenge

    @staticmethod
    async def verify_and_consume(
        session: AsyncSession,
        challenge: str,
        client_ip: Optional[str] = None
    ) -> bool:
        """Verify and consume a challenge"""
        result = await session.execute(
            select(AuthChallenge)
            .where(
                and_(
                    AuthChallenge.challenge == challenge,
                    AuthChallenge.used == False,
                    AuthChallenge.expires_at > datetime.utcnow()
                )
            )
        )
        auth_challenge = result.scalar_one_or_none()

        if not auth_challenge:
            return False

        # Mark as used
        await session.execute(
            update(AuthChallenge)
            .where(AuthChallenge.id == auth_challenge.id)
            .values(used=True)
        )

        return True

    @staticmethod
    async def cleanup_expired(session: AsyncSession):
        """Remove expired challenges"""
        await session.execute(
            delete(AuthChallenge)
            .where(AuthChallenge.expires_at < datetime.utcnow())
        )


# ============================================
# Login Code Repository (Secure DM-based auth)
# ============================================

class LoginCodeRepository:
    """
    Secure login code operations with encryption at rest.
    Used for passwordless auth via Nostr DM for users without browser extensions.
    """

    @staticmethod
    def _hash_pubkey(pubkey: str) -> str:
        """
        Hash pubkey for lookup (SHA256).
        We hash instead of encrypt so we can still do DB lookups.
        """
        return hashlib.sha256(pubkey.lower().encode()).hexdigest()

    @staticmethod
    async def create(
        session: AsyncSession,
        pubkey: str,
        code: str,
        client_ip: Optional[str] = None,
        expires_in: int = 600  # 10 minutes default
    ) -> LoginCode:
        """
        Create new login code with full encryption.
        - pubkey_hash: SHA256 hash for lookup
        - code_encrypted: AES encrypted code
        - pubkey_encrypted: AES encrypted original pubkey
        - client_ip_encrypted: AES encrypted IP
        """
        # Invalidate any existing unused codes for this pubkey
        await LoginCodeRepository.invalidate_for_pubkey(session, pubkey)

        login_code = LoginCode(
            pubkey_hash=LoginCodeRepository._hash_pubkey(pubkey),
            code_encrypted=encrypt(code),
            pubkey_encrypted=encrypt(pubkey.lower()),
            client_ip_encrypted=encrypt(client_ip) if client_ip else None,
            expires_at=datetime.utcnow() + timedelta(seconds=expires_in)
        )
        session.add(login_code)
        await session.flush()
        await session.refresh(login_code)
        return login_code

    @staticmethod
    async def get_active_by_pubkey(session: AsyncSession, pubkey: str) -> Optional[LoginCode]:
        """Get active (unused, non-expired) login code for pubkey"""
        pubkey_hash = LoginCodeRepository._hash_pubkey(pubkey)

        result = await session.execute(
            select(LoginCode)
            .where(
                and_(
                    LoginCode.pubkey_hash == pubkey_hash,
                    LoginCode.used == False,
                    LoginCode.expires_at > datetime.utcnow(),
                    LoginCode.attempt_count < LoginCode.max_attempts
                )
            )
            .order_by(LoginCode.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def verify_and_consume(
        session: AsyncSession,
        pubkey: str,
        code: str
    ) -> tuple[bool, Optional[str], Optional[str]]:
        """
        Verify login code and consume it if valid.
        Returns: (success, error_message, decrypted_pubkey)
        """
        login_code = await LoginCodeRepository.get_active_by_pubkey(session, pubkey)

        if not login_code:
            return False, "No valid login code found. Please request a new one.", None

        # Decrypt stored code for comparison
        stored_code = decrypt(login_code.code_encrypted)

        if stored_code != code:
            # Increment attempt counter
            await session.execute(
                update(LoginCode)
                .where(LoginCode.id == login_code.id)
                .values(attempt_count=LoginCode.attempt_count + 1)
            )

            remaining = login_code.max_attempts - login_code.attempt_count - 1
            if remaining <= 0:
                return False, "Too many failed attempts. Please request a new code.", None
            return False, f"Invalid code. {remaining} attempts remaining.", None

        # Code is valid - mark as used
        await session.execute(
            update(LoginCode)
            .where(LoginCode.id == login_code.id)
            .values(used=True, used_at=datetime.utcnow())
        )

        # Return decrypted pubkey
        decrypted_pubkey = decrypt(login_code.pubkey_encrypted)
        return True, None, decrypted_pubkey

    @staticmethod
    async def mark_sent(session: AsyncSession, login_code_id: int) -> None:
        """Mark login code as successfully sent via Nostr"""
        await session.execute(
            update(LoginCode)
            .where(LoginCode.id == login_code_id)
            .values(sent_via_nostr=True)
        )

    @staticmethod
    async def invalidate_for_pubkey(session: AsyncSession, pubkey: str) -> int:
        """Invalidate all existing codes for a pubkey (before creating new one)"""
        pubkey_hash = LoginCodeRepository._hash_pubkey(pubkey)

        result = await session.execute(
            update(LoginCode)
            .where(
                and_(
                    LoginCode.pubkey_hash == pubkey_hash,
                    LoginCode.used == False
                )
            )
            .values(used=True, used_at=datetime.utcnow())
        )
        return result.rowcount

    @staticmethod
    async def check_rate_limit(
        session: AsyncSession,
        pubkey: str,
        min_interval_seconds: int = 60
    ) -> tuple[bool, int]:
        """
        Check if rate limit applies for this pubkey.
        Returns: (is_rate_limited, seconds_to_wait)
        """
        pubkey_hash = LoginCodeRepository._hash_pubkey(pubkey)

        result = await session.execute(
            select(LoginCode)
            .where(LoginCode.pubkey_hash == pubkey_hash)
            .order_by(LoginCode.created_at.desc())
            .limit(1)
        )
        last_code = result.scalar_one_or_none()

        if not last_code:
            return False, 0

        elapsed = (datetime.utcnow() - last_code.created_at).total_seconds()
        if elapsed < min_interval_seconds:
            return True, int(min_interval_seconds - elapsed)

        return False, 0

    @staticmethod
    async def cleanup_expired(session: AsyncSession) -> int:
        """Remove expired login codes (for housekeeping)"""
        # Keep codes for 24 hours after expiry for audit purposes
        cutoff = datetime.utcnow() - timedelta(hours=24)

        result = await session.execute(
            delete(LoginCode)
            .where(LoginCode.expires_at < cutoff)
        )
        return result.rowcount


# ============================================
# Audit Log Repository
# ============================================

class AuditLogRepository:
    """Audit log operations"""

    @staticmethod
    async def log(
        session: AsyncSession,
        action: str,
        entity_type: Optional[str] = None,
        entity_id: Optional[int] = None,
        actor_type: Optional[str] = None,
        actor_id: Optional[str] = None,
        details: Optional[Dict] = None,
        ip_address: Optional[str] = None
    ):
        """Create audit log entry"""
        log_entry = AuditLog(
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            actor_type=actor_type,
            actor_id=actor_id,
            details=json.dumps(details) if details else None,
            ip_address=ip_address
        )
        session.add(log_entry)


# ============================================
# API Key Repository
# ============================================

class APIKeyRepository:
    """Provider API key operations"""

    @staticmethod
    async def create(
        session: AsyncSession,
        provider_id: int,
        name: Optional[str] = None
    ) -> Dict[str, str]:
        """Create new API key pair"""
        api_key = secrets.token_urlsafe(32)
        api_secret = secrets.token_urlsafe(48)

        # Hash the secret with bcrypt for secure storage
        secret_hash = pwd_context.hash(api_secret)

        key = ProviderAPIKey(
            provider_id=provider_id,
            api_key=api_key,
            api_secret=secret_hash,
            name=name
        )
        session.add(key)
        await session.flush()

        # Return unhashed secret (only shown once)
        return {"api_key": api_key, "api_secret": api_secret}

    @staticmethod
    async def verify(
        session: AsyncSession,
        api_key: str,
        api_secret: str
    ) -> Optional[int]:
        """Verify API key and return provider_id"""
        result = await session.execute(
            select(ProviderAPIKey)
            .where(
                and_(
                    ProviderAPIKey.api_key == api_key,
                    ProviderAPIKey.is_active == True
                )
            )
        )
        key = result.scalar_one_or_none()

        if not key:
            return None

        # Verify secret - support both bcrypt (new) and SHA256 (legacy)
        secret_valid = False
        if key.api_secret.startswith("$2"):
            # bcrypt hash
            secret_valid = pwd_context.verify(api_secret, key.api_secret)
        else:
            # Legacy SHA256 hash
            legacy_hash = hashlib.sha256(api_secret.encode()).hexdigest()
            secret_valid = key.api_secret == legacy_hash
            # Upgrade to bcrypt if valid
            if secret_valid:
                new_hash = pwd_context.hash(api_secret)
                await session.execute(
                    update(ProviderAPIKey)
                    .where(ProviderAPIKey.id == key.id)
                    .values(api_secret=new_hash)
                )
                logger.info(f"Upgraded API key {api_key[:8]}... to bcrypt")

        if not secret_valid:
            return None

        # Update last used
        await session.execute(
            update(ProviderAPIKey)
            .where(ProviderAPIKey.id == key.id)
            .values(last_used=datetime.utcnow())
        )

        return key.provider_id

    @staticmethod
    async def revoke(session: AsyncSession, api_key: str) -> bool:
        """Revoke an API key"""
        result = await session.execute(
            update(ProviderAPIKey)
            .where(ProviderAPIKey.api_key == api_key)
            .values(is_active=False)
        )
        return result.rowcount > 0

    @staticmethod
    async def revoke_by_id(session: AsyncSession, key_id: int, provider_id: int) -> bool:
        """Revoke an API key by ID (ensures ownership)"""
        result = await session.execute(
            update(ProviderAPIKey)
            .where(
                and_(
                    ProviderAPIKey.id == key_id,
                    ProviderAPIKey.provider_id == provider_id
                )
            )
            .values(is_active=False)
        )
        return result.rowcount > 0

    @staticmethod
    async def get_by_provider(session: AsyncSession, provider_id: int) -> List:
        """Get all API keys for a provider"""
        result = await session.execute(
            select(ProviderAPIKey)
            .where(ProviderAPIKey.provider_id == provider_id)
            .order_by(ProviderAPIKey.created_at.desc())
        )
        return result.scalars().all()


# ============================================
# Settings Repository
# ============================================

class SettingsRepository:
    """Application settings CRUD operations"""

    # Default settings with categories
    DEFAULT_SETTINGS = {
        # Pricing settings (in cents)
        "price_pla_filament": {"value": "2.4", "type": "float", "category": "pricing", "description": "PLA filament price per gram (cents)"},
        "price_petg_filament": {"value": "2.6", "type": "float", "category": "pricing", "description": "PETG filament price per gram (cents)"},
        "price_electricity": {"value": "24.002", "type": "float", "category": "pricing", "description": "Electricity price per kWh (cents)"},
        "printer_power_consumption": {"value": "120", "type": "float", "category": "pricing", "description": "Printer power consumption (watts)"},
        "maintenance_every": {"value": "14400", "type": "float", "category": "pricing", "description": "Maintenance interval (minutes)"},
        "maintenance_cost": {"value": "36", "type": "float", "category": "pricing", "description": "Maintenance cost (cents)"},
        "printer_cost_per_hour": {"value": "240", "type": "float", "category": "pricing", "description": "Printer depreciation per hour (cents)"},
        "minimum_price": {"value": "240", "type": "float", "category": "pricing", "description": "Minimum order price (cents)"},
        "platform_fee_percent": {"value": "5.0", "type": "float", "category": "pricing", "description": "Platform fee percentage"},

        # BTCPay settings
        "btcpay_url": {"value": "", "type": "string", "category": "btcpay", "description": "BTCPay Server URL"},
        "btcpay_api_key": {"value": "", "type": "string", "category": "btcpay", "description": "BTCPay API Key (encrypted)"},
        "btcpay_store_id": {"value": "", "type": "string", "category": "btcpay", "description": "BTCPay Store ID"},
        "btcpay_webhook_secret": {"value": "", "type": "string", "category": "btcpay", "description": "BTCPay Webhook Secret (encrypted)"},

        # System settings
        "max_file_size": {"value": "22020096", "type": "int", "category": "system", "description": "Maximum upload file size (bytes)"},
        "slicing_timeout": {"value": "600", "type": "int", "category": "system", "description": "Slicing timeout (seconds)"},
        "max_concurrent_slicing": {"value": "3", "type": "int", "category": "system", "description": "Maximum concurrent slicing jobs"},

        # Rate limiting
        "rate_limit_requests": {"value": "10", "type": "int", "category": "system", "description": "Rate limit requests per window"},
        "rate_limit_window": {"value": "60", "type": "int", "category": "system", "description": "Rate limit window (seconds)"},

        # Nostr Bot settings
        "nostr_bot_privkey": {"value": "", "type": "string", "category": "nostr", "description": "Nostr Bot Private Key (hex, encrypted)"},
        "nostr_relays": {"value": "wss://relay.damus.io,wss://nos.lol,wss://relay.primal.net", "type": "string", "category": "nostr", "description": "Comma-separated list of Nostr relays"},
    }

    @staticmethod
    def _convert_value(value: str, value_type: str) -> Any:
        """Convert string value to appropriate type"""
        if value is None:
            return None
        if value_type == "int":
            return int(value)
        elif value_type == "float":
            return float(value)
        elif value_type == "bool":
            return value.lower() in ("true", "1", "yes")
        elif value_type == "json":
            return json.loads(value)
        return value

    @staticmethod
    async def get(session: AsyncSession, key: str) -> Optional[Any]:
        """Get a setting by key, returns typed value (decrypts if needed)"""
        result = await session.execute(
            select(AppSetting).where(AppSetting.key == key)
        )
        setting = result.scalar_one_or_none()
        if setting:
            # Decrypt sensitive settings
            value = decrypt_setting(key, setting.value) if setting.value else setting.value
            return SettingsRepository._convert_value(value, setting.value_type)
        return None

    @staticmethod
    async def get_raw(session: AsyncSession, key: str) -> Optional[AppSetting]:
        """Get a setting by key, returns full model"""
        result = await session.execute(
            select(AppSetting).where(AppSetting.key == key)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_category(session: AsyncSession, category: str) -> List[AppSetting]:
        """Get all settings in a category"""
        result = await session.execute(
            select(AppSetting)
            .where(AppSetting.category == category)
            .order_by(AppSetting.key)
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_all(session: AsyncSession) -> List[AppSetting]:
        """Get all settings"""
        result = await session.execute(
            select(AppSetting).order_by(AppSetting.category, AppSetting.key)
        )
        return list(result.scalars().all())

    @staticmethod
    async def set(
        session: AsyncSession,
        key: str,
        value: Any,
        value_type: str = "string",
        category: str = "general",
        description: Optional[str] = None
    ) -> AppSetting:
        """Set a setting (create or update, encrypts sensitive values)"""
        # Convert value to string for storage
        if value_type == "json":
            str_value = json.dumps(value)
        elif value_type == "bool":
            str_value = "true" if value else "false"
        else:
            str_value = str(value)

        # Encrypt sensitive settings
        str_value = encrypt_setting(key, str_value)

        # Check if setting exists
        existing = await SettingsRepository.get_raw(session, key)

        if existing:
            await session.execute(
                update(AppSetting)
                .where(AppSetting.key == key)
                .values(value=str_value, updated_at=datetime.utcnow())
            )
            existing.value = str_value
            return existing
        else:
            setting = AppSetting(
                key=key,
                value=str_value,
                value_type=value_type,
                category=category,
                description=description
            )
            session.add(setting)
            await session.flush()
            return setting

    @staticmethod
    async def delete(session: AsyncSession, key: str) -> bool:
        """Delete a setting"""
        result = await session.execute(
            delete(AppSetting).where(AppSetting.key == key)
        )
        return result.rowcount > 0

    @staticmethod
    async def ensure_defaults(session: AsyncSession):
        """Ensure default settings exist"""
        for key, config in SettingsRepository.DEFAULT_SETTINGS.items():
            existing = await SettingsRepository.get_raw(session, key)
            if not existing:
                await SettingsRepository.set(
                    session,
                    key=key,
                    value=config["value"],
                    value_type=config["type"],
                    category=config["category"],
                    description=config["description"]
                )
        logger.info("Default settings initialized")

    @staticmethod
    async def get_pricing_config(session: AsyncSession) -> Dict[str, float]:
        """Get all pricing settings as a dict"""
        settings_list = await SettingsRepository.get_by_category(session, "pricing")
        return {
            s.key: SettingsRepository._convert_value(s.value, s.value_type)
            for s in settings_list
        }


# ============================================
# Slice Result Repository
# ============================================

class SliceResultRepository:
    """Slice result persistence operations"""

    @staticmethod
    async def create(
        session: AsyncSession,
        result_id: str,
        original_filename: str,
        quality: str,
        filament_type: str,
        result_data: Dict[str, Any],
        gcode_content: Optional[str] = None,
        expires_hours: int = 24
    ):
        """Create a new slice result"""
        from db.models import SliceResult

        slice_result = SliceResult(
            result_id=result_id,
            original_filename=original_filename,
            quality=quality,
            filament_type=filament_type,
            result_data=json.dumps(result_data),
            gcode_content=gcode_content,
            expires_at=datetime.utcnow() + timedelta(hours=expires_hours)
        )
        session.add(slice_result)
        await session.flush()
        return slice_result

    @staticmethod
    async def get_by_id(session: AsyncSession, result_id: str):
        """Get slice result by ID"""
        from db.models import SliceResult

        result = await session.execute(
            select(SliceResult)
            .where(
                and_(
                    SliceResult.result_id == result_id,
                    SliceResult.expires_at > datetime.utcnow()
                )
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_data(session: AsyncSession, result_id: str) -> Optional[Dict[str, Any]]:
        """Get slice result data as dict"""
        slice_result = await SliceResultRepository.get_by_id(session, result_id)
        if slice_result:
            return json.loads(slice_result.result_data)
        return None

    @staticmethod
    async def get_gcode(session: AsyncSession, result_id: str) -> Optional[str]:
        """Get gcode content for a result"""
        slice_result = await SliceResultRepository.get_by_id(session, result_id)
        if slice_result:
            return slice_result.gcode_content
        return None

    @staticmethod
    async def cleanup_expired(session: AsyncSession) -> int:
        """Remove expired slice results"""
        from db.models import SliceResult

        result = await session.execute(
            delete(SliceResult)
            .where(SliceResult.expires_at < datetime.utcnow())
        )
        return result.rowcount
