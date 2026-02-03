"""
POD21 Configuration with Pydantic Settings
Secure, validated configuration management
"""
from pydantic_settings import BaseSettings
from pydantic import Field, field_validator
from typing import Optional
from functools import lru_cache
import secrets


class Settings(BaseSettings):
    """Application settings with validation"""

    # App
    app_name: str = "POD21"
    app_version: str = "2.0.0"
    debug: bool = False

    # Security
    secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(32))
    api_key: Optional[str] = None
    allowed_hosts: list[str] = ["*"]
    cors_origins: list[str] = ["*"]

    # Rate Limiting
    rate_limit_requests: int = 10
    rate_limit_window: int = 60  # seconds

    # Database
    database_url: str = "sqlite+aiosqlite:///./pod21.db"

    # BTCPay Server
    btcpay_url: str = "https://btcpay.pod21.com"
    btcpay_api_key: str = ""
    btcpay_store_id: str = ""
    btcpay_webhook_secret: str = Field(default_factory=lambda: secrets.token_urlsafe(32))

    # Lightning
    platform_fee_percent: float = 5.0  # 5% platform fee

    # Slicing
    max_file_size: int = 21 * 1024 * 1024  # 21MB
    max_concurrent_slicing: int = 3
    slicing_timeout: int = 600  # 10 minutes
    slicer_url: Optional[str] = None  # If set, use remote slicer service (e.g., http://slicer:8081)

    # Pricing (in cents)
    price_pla_filament: float = 2.4
    price_petg_filament: float = 2.6
    price_electricity: float = 24.002
    printer_power_consumption: float = 120
    maintenance_every: float = 240 * 60
    maintenance_cost: float = 36
    printer_cost_per_hour: float = 240
    minimum_price: float = 240

    # Directories
    temp_dir: str = "temp"
    exports_dir: str = "exports"
    quarantine_dir: str = "quarantine"

    # Admin
    admin_username: str = "admin"
    admin_password: str = Field(default_factory=lambda: secrets.token_urlsafe(16))

    # Data Encryption
    db_encryption_key: str = Field(default_factory=lambda: secrets.token_urlsafe(32))

    # Nostr Bot
    nostr_bot_privkey: str = ""  # Hex-encoded private key for bot
    nostr_bot_url: str = "http://nostr-bot:8082"  # Internal URL for Nostr bot container
    nostr_relays: list[str] = ["ws://relay.gobrrr.me:4848", "wss://relay.damus.io"]

    # Admin
    admin_pubkey: str = "fd0266485777bd73e97c7c37f520c83c82e362fe4c25a6be93f3380083d4646b"  # Admin Nostr pubkey (hex)

    @field_validator("btcpay_url")
    @classmethod
    def validate_btcpay_url(cls, v: str) -> str:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("BTCPay URL must start with http:// or https://")
        return v.rstrip("/")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False


@lru_cache()
def get_settings() -> Settings:
    """Cached settings instance"""
    return Settings()


# Convenience access
settings = get_settings()
