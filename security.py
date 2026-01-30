"""
POD21 Security Middleware
Comprehensive security for FastAPI
"""
from fastapi import Request, HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional, Callable
import hashlib
import hmac
import time
import jwt
import logging

from config import settings

logger = logging.getLogger(__name__)

# ============================================
# Security Headers Middleware
# ============================================

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses"""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = await call_next(request)

        # Security headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"

        # Content Security Policy
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net https://unpkg.com https://esm.sh; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https: blob:; "
            "connect-src 'self' https://api.pod21.com https://api.nostr.band https://nostr.band https://esm.sh wss:; "
            "frame-ancestors 'none';"
        )

        # HSTS (only in production)
        if not settings.debug:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains; preload"
            )

        return response


# ============================================
# Rate Limiting
# ============================================

class RateLimiter:
    """In-memory rate limiter with sliding window"""

    def __init__(self):
        self.requests: dict[str, list[float]] = defaultdict(list)
        self.blocked: dict[str, float] = {}

    def _get_client_id(self, request: Request) -> str:
        """Get unique client identifier"""
        # Check for forwarded IP (behind proxy)
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            ip = forwarded.split(",")[0].strip()
        else:
            ip = request.client.host if request.client else "unknown"

        # Include user agent for better fingerprinting
        ua = request.headers.get("User-Agent", "")[:100]
        return hashlib.sha256(f"{ip}:{ua}".encode()).hexdigest()[:16]

    def is_blocked(self, client_id: str) -> bool:
        """Check if client is temporarily blocked"""
        if client_id in self.blocked:
            if time.time() < self.blocked[client_id]:
                return True
            del self.blocked[client_id]
        return False

    def block_client(self, client_id: str, duration: int = 300):
        """Block client for duration seconds"""
        self.blocked[client_id] = time.time() + duration
        logger.warning(f"Client {client_id} blocked for {duration}s")

    def check_rate_limit(
        self,
        request: Request,
        max_requests: int = None,
        window_seconds: int = None
    ) -> bool:
        """Check if request is within rate limit"""
        max_requests = max_requests or settings.rate_limit_requests
        window_seconds = window_seconds or settings.rate_limit_window

        client_id = self._get_client_id(request)

        # Check if blocked
        if self.is_blocked(client_id):
            return False

        now = time.time()
        window_start = now - window_seconds

        # Clean old requests
        self.requests[client_id] = [
            ts for ts in self.requests[client_id]
            if ts > window_start
        ]

        # Check limit
        if len(self.requests[client_id]) >= max_requests:
            # Block if repeatedly hitting limit
            if len(self.requests[client_id]) >= max_requests * 2:
                self.block_client(client_id)
            return False

        # Record request
        self.requests[client_id].append(now)
        return True


# Global rate limiter instance
rate_limiter = RateLimiter()


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Rate limiting middleware"""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Skip rate limiting for static files, health checks, and certain APIs
        skip_paths = [
            "/static",
            "/health",
            "/api/geocode",
            "/api/gcode",
            "/provider/auth",  # Auth flow needs multiple requests
            "/result"
        ]

        if any(request.url.path.startswith(p) for p in skip_paths):
            return await call_next(request)

        # Stricter limits for sensitive endpoints
        if request.url.path.startswith(("/api/payment", "/api/admin")):
            max_requests = 10
            window = 60
        elif request.method == "POST":
            max_requests = 20
            window = 60
        else:
            max_requests = 60  # More generous for general browsing
            window = settings.rate_limit_window

        if not rate_limiter.check_rate_limit(request, max_requests, window):
            logger.warning(f"Rate limit exceeded for {request.url.path}")
            return Response(
                content='{"error": "Rate limit exceeded", "retry_after": 60}',
                status_code=429,
                media_type="application/json",
                headers={"Retry-After": "60"}
            )

        return await call_next(request)


# ============================================
# JWT Authentication
# ============================================

security_bearer = HTTPBearer(auto_error=False)


def create_access_token(
    data: dict,
    expires_delta: Optional[timedelta] = None
) -> str:
    """Create JWT access token"""
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(hours=24))
    to_encode.update({"exp": expire, "iat": datetime.utcnow()})

    return jwt.encode(
        to_encode,
        settings.secret_key,
        algorithm="HS256"
    )


def decode_access_token(token: str) -> Optional[dict]:
    """Decode and validate JWT token"""
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=["HS256"]
        )
        return payload
    except jwt.ExpiredSignatureError:
        logger.warning("Token expired")
        return None
    except jwt.InvalidTokenError as e:
        logger.warning(f"Invalid token: {e}")
        return None


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer)
) -> Optional[dict]:
    """Get current user from JWT token"""
    if not credentials:
        return None

    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"}
        )

    return payload


async def require_auth(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer)
) -> dict:
    """Require authentication"""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"}
        )

    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"}
        )

    return payload


async def require_admin(user: dict = Depends(require_auth)) -> dict:
    """Require admin role"""
    if not user.get("is_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required"
        )
    return user


async def require_provider(user: dict = Depends(require_auth)) -> dict:
    """Require provider role"""
    if not user.get("provider_id"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Provider access required"
        )
    return user


async def require_user(user: dict = Depends(require_auth)) -> dict:
    """Require user (customer) role"""
    if not user.get("user_id"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User access required"
        )
    return user


# ============================================
# API Key Authentication
# ============================================

async def verify_api_key(request: Request) -> bool:
    """Verify API key for external integrations"""
    if not settings.api_key:
        return True  # No API key configured

    provided_key = request.headers.get("X-API-Key")
    if not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key required"
        )

    if not hmac.compare_digest(provided_key, settings.api_key):
        logger.warning(f"Invalid API key attempt from {request.client.host}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key"
        )

    return True


# ============================================
# Webhook Signature Verification
# ============================================

def verify_btcpay_signature(payload: bytes, signature: str, secret: Optional[str] = None) -> bool:
    """Verify BTCPay webhook signature"""
    # Use provided secret or fall back to settings
    webhook_secret = secret if secret else settings.btcpay_webhook_secret
    if not webhook_secret:
        return False

    expected = hmac.new(
        webhook_secret.encode(),
        payload,
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(f"sha256={expected}", signature)


# ============================================
# Input Sanitization
# ============================================

def sanitize_filename(filename: str) -> str:
    """Sanitize filename to prevent path traversal"""
    import os
    import re

    # Remove path components
    filename = os.path.basename(filename)

    # Replace dangerous characters
    filename = re.sub(r'[^\w\.-]', '_', filename)

    # Limit length
    if len(filename) > 255:
        name, ext = os.path.splitext(filename)
        filename = name[:255-len(ext)] + ext

    return filename


def sanitize_html(text: str) -> str:
    """Basic HTML sanitization"""
    import html
    return html.escape(text)


# ============================================
# Request Validation
# ============================================

class RequestValidator:
    """Validate incoming requests"""

    @staticmethod
    def validate_file_upload(
        content_type: str,
        file_size: int,
        filename: str
    ) -> None:
        """Validate file upload parameters"""
        allowed_types = {
            "application/octet-stream",
            "model/stl",
            "model/3mf",
            "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
        }

        allowed_extensions = {".stl", ".3mf", ".obj", ".step", ".stp"}

        # Check content type (loose check as browsers vary)
        # if content_type not in allowed_types:
        #     raise HTTPException(400, f"Invalid content type: {content_type}")

        # Check file size
        if file_size > settings.max_file_size:
            raise HTTPException(
                status_code=413,
                detail=f"File too large. Max size: {settings.max_file_size // 1024 // 1024}MB"
            )

        if file_size == 0:
            raise HTTPException(400, "Empty file")

        # Check extension
        import os
        ext = os.path.splitext(filename.lower())[1]
        if ext not in allowed_extensions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file type. Allowed: {', '.join(allowed_extensions)}"
            )
