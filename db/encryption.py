"""
POD21 Data Encryption Module
Application-level encryption for sensitive fields using Fernet (AES-128-CBC)
"""
import base64
import hashlib
import logging
from typing import Optional
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

# Global encryption key - set via init_encryption()
_fernet: Optional[Fernet] = None


def init_encryption(key: str) -> None:
    """
    Initialize encryption with a key.
    Key should be at least 32 characters - it will be hashed to derive Fernet key.
    """
    global _fernet

    if not key or len(key) < 16:
        logger.warning("Encryption key too short or missing - encryption disabled")
        _fernet = None
        return

    # Derive a 32-byte key from the provided key using SHA256
    key_bytes = hashlib.sha256(key.encode()).digest()
    # Fernet requires url-safe base64 encoded 32-byte key
    fernet_key = base64.urlsafe_b64encode(key_bytes)
    _fernet = Fernet(fernet_key)
    logger.info("Encryption initialized")


def encrypt(plaintext: str) -> str:
    """
    Encrypt a string. Returns base64-encoded ciphertext.
    If encryption is not initialized, returns plaintext with marker.
    """
    if not plaintext:
        return plaintext

    if _fernet is None:
        # Return plaintext with marker if encryption not available
        return f"PLAIN:{plaintext}"

    try:
        encrypted = _fernet.encrypt(plaintext.encode())
        return f"ENC:{encrypted.decode()}"
    except Exception as e:
        logger.error(f"Encryption failed: {e}")
        return f"PLAIN:{plaintext}"


def decrypt(ciphertext: str) -> str:
    """
    Decrypt a string. Handles both encrypted and plaintext values.
    """
    if not ciphertext:
        return ciphertext

    # Handle plaintext (not encrypted)
    if ciphertext.startswith("PLAIN:"):
        return ciphertext[6:]

    # Handle encrypted data
    if ciphertext.startswith("ENC:"):
        if _fernet is None:
            logger.error("Cannot decrypt - encryption not initialized")
            return "[ENCRYPTED DATA - KEY MISSING]"

        try:
            encrypted_data = ciphertext[4:].encode()
            decrypted = _fernet.decrypt(encrypted_data)
            return decrypted.decode()
        except InvalidToken:
            logger.error("Decryption failed - invalid token or wrong key")
            return "[DECRYPTION FAILED]"
        except Exception as e:
            logger.error(f"Decryption error: {e}")
            return "[DECRYPTION ERROR]"

    # Legacy data without prefix - assume plaintext
    return ciphertext


def is_encrypted(value: str) -> bool:
    """Check if a value is encrypted."""
    return value and value.startswith("ENC:")


def encryption_enabled() -> bool:
    """Check if encryption is currently enabled."""
    return _fernet is not None


# ============================================
# Field-level helpers for common patterns
# ============================================

def encrypt_email(email: str) -> str:
    """Encrypt an email address."""
    return encrypt(email) if email else email


def decrypt_email(encrypted_email: str) -> str:
    """Decrypt an email address."""
    return decrypt(encrypted_email) if encrypted_email else encrypted_email


def encrypt_address(address_dict: dict) -> dict:
    """
    Encrypt shipping address fields.
    Input: {'name': '...', 'street': '...', 'city': '...', ...}
    """
    if not address_dict:
        return address_dict

    encrypted = {}
    sensitive_fields = ['name', 'street', 'email']

    for key, value in address_dict.items():
        if key in sensitive_fields and value:
            encrypted[key] = encrypt(value)
        else:
            encrypted[key] = value

    return encrypted


def decrypt_address(encrypted_dict: dict) -> dict:
    """Decrypt shipping address fields."""
    if not encrypted_dict:
        return encrypted_dict

    decrypted = {}
    for key, value in encrypted_dict.items():
        if value and isinstance(value, str):
            decrypted[key] = decrypt(value)
        else:
            decrypted[key] = value

    return decrypted


# ============================================
# Sensitive Settings Encryption
# ============================================

# Keys that contain sensitive data and should be encrypted
SENSITIVE_SETTING_KEYS = {
    'btcpay_api_key',
    'btcpay_webhook_secret',
    'nostr_bot_privkey',
    'smtp_password',
    'api_secret',
}


def is_sensitive_setting(key: str) -> bool:
    """Check if a setting key should be encrypted."""
    key_lower = key.lower()
    # Check exact match or if key contains sensitive patterns
    if key_lower in SENSITIVE_SETTING_KEYS:
        return True
    # Check for sensitive patterns in key name
    sensitive_patterns = ['secret', 'password', 'privkey', 'private_key', 'api_key', 'token']
    return any(pattern in key_lower for pattern in sensitive_patterns)


def encrypt_setting(key: str, value: str) -> str:
    """Encrypt a setting value if it's sensitive."""
    if not value:
        return value
    # Don't double-encrypt already encrypted values
    if value.startswith("ENC:") or value.startswith("PLAIN:"):
        return value
    if is_sensitive_setting(key):
        return encrypt(value)
    return value


def decrypt_setting(key: str, value: str) -> str:
    """Decrypt a setting value if it's encrypted."""
    if not value:
        return value
    # Always try to decrypt if it has the ENC: prefix
    if value.startswith("ENC:"):
        return decrypt(value)
    # Return plaintext as-is
    if value.startswith("PLAIN:"):
        return value[6:]
    return value


# ============================================
# Additional Field Encryption Helpers
# ============================================

def encrypt_nostr_pubkey(pubkey: str) -> str:
    """Encrypt a Nostr public key."""
    return encrypt(pubkey) if pubkey else pubkey


def decrypt_nostr_pubkey(encrypted_pubkey: str) -> str:
    """Decrypt a Nostr public key."""
    return decrypt(encrypted_pubkey) if encrypted_pubkey else encrypted_pubkey


def encrypt_message_content(content: str) -> str:
    """Encrypt message content (for Nostr bot messages)."""
    return encrypt(content) if content else content


def decrypt_message_content(encrypted_content: str) -> str:
    """Decrypt message content."""
    return decrypt(encrypted_content) if encrypted_content else encrypted_content
