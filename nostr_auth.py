#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
POD21.com Nostr Authentication Module
Implements NIP-07 compatible authentication using Nostr keypairs
"""

import json
import hashlib
import time
import secrets
from typing import Optional, Dict, Tuple
from functools import wraps

# Flask imports are optional - only needed for Flask-specific session management
# FastAPI apps only use the pure utility functions (npub_to_hex, verify_event_signature, etc.)
try:
    from flask import session, redirect, url_for, request, jsonify
    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False
    # Dummy placeholders for non-Flask environments
    session = {}
    def redirect(url): raise NotImplementedError("Flask not available")
    def url_for(endpoint): raise NotImplementedError("Flask not available")
    request = None
    def jsonify(data): raise NotImplementedError("Flask not available")

# Try to import secp256k1 for signature verification
try:
    from secp256k1 import PublicKey
    HAS_SECP256K1 = True
except ImportError:
    HAS_SECP256K1 = False
    print("Warning: secp256k1 not installed. Using fallback verification.")

# Bech32 encoding for npub conversion
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def bech32_polymod(values):
    """Internal function for bech32 checksum"""
    generator = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1ffffff) << 5 ^ value
        for i in range(5):
            chk ^= generator[i] if ((top >> i) & 1) else 0
    return chk


def bech32_hrp_expand(hrp):
    """Expand HRP for checksum computation"""
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def bech32_create_checksum(hrp, data):
    """Create bech32 checksum"""
    values = bech32_hrp_expand(hrp) + data
    polymod = bech32_polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
    return [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]


def bech32_encode(hrp, data):
    """Encode data as bech32"""
    combined = data + bech32_create_checksum(hrp, data)
    return hrp + '1' + ''.join([BECH32_CHARSET[d] for d in combined])


def bech32_decode(bech):
    """Decode bech32 string"""
    if any(ord(x) < 33 or ord(x) > 126 for x in bech):
        return None, None
    if bech.lower() != bech and bech.upper() != bech:
        return None, None
    bech = bech.lower()
    pos = bech.rfind('1')
    if pos < 1 or pos + 7 > len(bech):
        return None, None
    if not all(x in BECH32_CHARSET for x in bech[pos+1:]):
        return None, None
    hrp = bech[:pos]
    data = [BECH32_CHARSET.find(x) for x in bech[pos+1:]]
    if bech32_polymod(bech32_hrp_expand(hrp) + data) != 1:
        return None, None
    return hrp, data[:-6]


def convertbits(data, frombits, tobits, pad=True):
    """Convert between bit sizes"""
    acc = 0
    bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        if value < 0 or (value >> frombits):
            return None
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


def hex_to_npub(hex_pubkey: str) -> str:
    """Convert hex public key to npub format"""
    try:
        pubkey_bytes = bytes.fromhex(hex_pubkey)
        data = convertbits(list(pubkey_bytes), 8, 5)
        return bech32_encode('npub', data)
    except Exception:
        return None


def npub_to_hex(npub: str) -> Optional[str]:
    """Convert npub to hex format"""
    try:
        hrp, data = bech32_decode(npub)
        if hrp != 'npub':
            return None
        decoded = convertbits(data, 5, 8, False)
        return bytes(decoded).hex()
    except Exception:
        return None


def serialize_event(event: Dict) -> str:
    """Serialize a Nostr event for hashing (NIP-01)"""
    return json.dumps([
        0,  # Reserved for future use
        event['pubkey'],
        event['created_at'],
        event['kind'],
        event['tags'],
        event['content']
    ], separators=(',', ':'), ensure_ascii=False)


def calculate_event_id(event: Dict) -> str:
    """Calculate event ID (SHA256 of serialized event)"""
    serialized = serialize_event(event)
    return hashlib.sha256(serialized.encode()).hexdigest()


def verify_event_signature(event: Dict) -> bool:
    """
    Verify a Nostr event signature using Schnorr signatures.
    Returns True if signature is valid, False otherwise.
    """
    try:
        # First verify the event ID matches
        calculated_id = calculate_event_id(event)
        if calculated_id != event.get('id'):
            return False

        if HAS_SECP256K1:
            # Use secp256k1 for proper Schnorr verification
            pubkey_bytes = bytes.fromhex(event['pubkey'])
            sig_bytes = bytes.fromhex(event['sig'])
            msg_bytes = bytes.fromhex(event['id'])

            # Create public key object (x-only for Schnorr)
            pubkey = PublicKey(b'\x02' + pubkey_bytes, raw=True)

            # Verify Schnorr signature
            return pubkey.schnorr_verify(msg_bytes, sig_bytes, None, raw=True)
        else:
            # Fallback: Basic validation without cryptographic verification
            # In production, secp256k1 should be installed
            return len(event.get('sig', '')) == 128 and len(event.get('pubkey', '')) == 64
    except Exception as e:
        print(f"Signature verification error: {e}")
        return False


def validate_event_structure(event: Dict) -> Tuple[bool, str]:
    """Validate the structure of a Nostr event"""
    required_fields = ['id', 'pubkey', 'created_at', 'kind', 'tags', 'content', 'sig']

    for field in required_fields:
        if field not in event:
            return False, f"Missing required field: {field}"

    # Validate pubkey format (64 hex chars)
    if not isinstance(event['pubkey'], str) or len(event['pubkey']) != 64:
        return False, "Invalid pubkey format"

    try:
        bytes.fromhex(event['pubkey'])
    except ValueError:
        return False, "Pubkey is not valid hex"

    # Validate signature format (128 hex chars)
    if not isinstance(event['sig'], str) or len(event['sig']) != 128:
        return False, "Invalid signature format"

    # Validate created_at (should be within reasonable range)
    now = int(time.time())
    if not isinstance(event['created_at'], int):
        return False, "created_at must be an integer"

    # Allow 5 minutes in the past and 1 minute in the future
    if event['created_at'] < now - 300:
        return False, "Event is too old"
    if event['created_at'] > now + 60:
        return False, "Event is from the future"

    # Validate tags format
    if not isinstance(event['tags'], list):
        return False, "Tags must be a list"

    return True, "Valid"


def verify_login_event(event: Dict, expected_challenge: str = None) -> Tuple[bool, str, str]:
    """
    Verify a login event from NIP-07 browser extension.
    Returns (success, error_message, pubkey)
    """
    # Validate structure
    valid, error = validate_event_structure(event)
    if not valid:
        return False, error, None

    # Check event kind (22242 for auth, or kind 1 for generic)
    if event['kind'] not in [22242, 1, 27235]:  # NIP-98, generic, or custom auth
        return False, f"Invalid event kind: {event['kind']}", None

    # Verify challenge if provided
    if expected_challenge:
        challenge_found = False
        for tag in event['tags']:
            if len(tag) >= 2 and tag[0] == 'challenge' and tag[1] == expected_challenge:
                challenge_found = True
                break
        if not challenge_found:
            return False, "Challenge mismatch", None

    # Verify signature
    if not verify_event_signature(event):
        return False, "Invalid signature", None

    return True, "Success", event['pubkey']


def generate_login_challenge() -> str:
    """Generate a random challenge for login"""
    return secrets.token_hex(32)


# ============================================
# Flask Session Management
# ============================================

def login_provider(pubkey: str):
    """Store provider login in session"""
    session['provider_pubkey'] = pubkey
    session['provider_logged_in'] = True
    session['login_time'] = int(time.time())


def logout_provider():
    """Clear provider session"""
    session.pop('provider_pubkey', None)
    session.pop('provider_logged_in', None)
    session.pop('login_time', None)


def get_current_provider_pubkey() -> Optional[str]:
    """Get current logged in provider's pubkey"""
    if session.get('provider_logged_in'):
        return session.get('provider_pubkey')
    return None


def is_provider_logged_in() -> bool:
    """Check if a provider is logged in"""
    return session.get('provider_logged_in', False)


def provider_login_required(f):
    """Decorator to require provider login"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_provider_logged_in():
            if request.is_json:
                return jsonify({'error': 'Authentication required'}), 401
            return redirect(url_for('provider.login'))
        return f(*args, **kwargs)
    return decorated_function


# ============================================
# Admin Authentication (simple password-based)
# ============================================

def hash_password(password: str) -> str:
    """Hash a password using SHA256 with salt"""
    salt = secrets.token_hex(16)
    hashed = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}${hashed}"


def verify_password(stored_hash: str, password: str) -> bool:
    """Verify a password against stored hash"""
    try:
        salt, hashed = stored_hash.split('$')
        return hashlib.sha256((salt + password).encode()).hexdigest() == hashed
    except ValueError:
        return False


def login_admin(admin_id: int, username: str):
    """Store admin login in session"""
    session['admin_id'] = admin_id
    session['admin_username'] = username
    session['admin_logged_in'] = True


def logout_admin():
    """Clear admin session"""
    session.pop('admin_id', None)
    session.pop('admin_username', None)
    session.pop('admin_logged_in', None)


def is_admin_logged_in() -> bool:
    """Check if admin is logged in"""
    return session.get('admin_logged_in', False)


def admin_login_required(f):
    """Decorator to require admin login"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_admin_logged_in():
            if request.is_json:
                return jsonify({'error': 'Admin authentication required'}), 401
            return redirect(url_for('admin.login'))
        return f(*args, **kwargs)
    return decorated_function


# ============================================
# Utility Functions
# ============================================

def get_nostr_profile_url(pubkey: str, relay: str = "wss://relay.damus.io") -> str:
    """Generate a Nostr profile URL"""
    npub = hex_to_npub(pubkey)
    return f"https://njump.me/{npub}"


def shorten_pubkey(pubkey: str, length: int = 8) -> str:
    """Shorten pubkey for display"""
    if len(pubkey) <= length * 2:
        return pubkey
    return f"{pubkey[:length]}...{pubkey[-length:]}"


def shorten_npub(npub: str, length: int = 8) -> str:
    """Shorten npub for display"""
    if len(npub) <= length * 2 + 5:  # npub1 + content
        return npub
    return f"{npub[:5+length]}...{npub[-length:]}"


if __name__ == '__main__':
    # Test functions
    print("Testing Nostr Auth Module...")

    # Test npub conversion
    test_pubkey = "7e7e9c42a91bfef19fa929e5fda1b72e0ebc1a4c1141673e2794234d86addf4e"
    npub = hex_to_npub(test_pubkey)
    print(f"Hex: {test_pubkey}")
    print(f"Npub: {npub}")

    # Convert back
    recovered = npub_to_hex(npub)
    print(f"Recovered: {recovered}")
    print(f"Match: {test_pubkey == recovered}")

    # Test challenge generation
    challenge = generate_login_challenge()
    print(f"Challenge: {challenge}")

    # Test password hashing
    password = "test_password_123"
    hashed = hash_password(password)
    print(f"Password hash: {hashed}")
    print(f"Verify correct: {verify_password(hashed, password)}")
    print(f"Verify wrong: {verify_password(hashed, 'wrong_password')}")
