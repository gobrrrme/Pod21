"""
POD21 BTCPay Server Service
Greenfield API client with Lightning Address support
"""
import httpx
from typing import Optional, Dict, Any
from datetime import datetime, timedelta
import logging
import json
import re

from config import settings

logger = logging.getLogger(__name__)

# Cache for database settings
_db_settings_cache: Dict[str, Any] = {}
_db_settings_cache_time: Optional[datetime] = None
_DB_CACHE_DURATION = timedelta(minutes=5)


def clear_btcpay_settings_cache():
    """Clear the BTCPay settings cache - call this when settings are updated"""
    global _db_settings_cache, _db_settings_cache_time
    _db_settings_cache = {}
    _db_settings_cache_time = None
    logger.info("BTCPay settings cache cleared")


async def get_btcpay_settings() -> Dict[str, str]:
    """
    Get BTCPay settings from database, falling back to environment variables.
    Results are cached for 5 minutes.
    """
    global _db_settings_cache, _db_settings_cache_time

    # Check cache
    if (
        _db_settings_cache_time and
        datetime.utcnow() - _db_settings_cache_time < _DB_CACHE_DURATION and
        _db_settings_cache
    ):
        return _db_settings_cache

    # Try to load from database
    try:
        from db import get_session, SettingsRepository

        async with get_session() as session:
            db_url = await SettingsRepository.get(session, "btcpay_url")
            db_api_key = await SettingsRepository.get(session, "btcpay_api_key")
            db_store_id = await SettingsRepository.get(session, "btcpay_store_id")
            db_webhook_secret = await SettingsRepository.get(session, "btcpay_webhook_secret")

            # Log what we got from database (with more detail for debugging)
            api_key_info = f"len={len(db_api_key)}, starts={db_api_key[:8]}..." if db_api_key and len(db_api_key) > 8 else f"value={db_api_key}"
            logger.info(f"BTCPay DB values - url: {db_url[:30] if db_url else 'None'}..., store_id: {db_store_id if db_store_id else 'None'}, api_key: {api_key_info}, webhook_secret: {'set' if db_webhook_secret else 'None'}")

            # Use database settings if they have actual values (not None and not empty string)
            # Only fall back to env if DB value is None or empty
            _db_settings_cache = {
                "url": db_url if db_url and len(db_url.strip()) > 0 else settings.btcpay_url,
                "api_key": db_api_key if db_api_key and len(db_api_key.strip()) > 0 else settings.btcpay_api_key,
                "store_id": db_store_id if db_store_id and len(db_store_id.strip()) > 0 else settings.btcpay_store_id,
                "webhook_secret": db_webhook_secret if db_webhook_secret and len(db_webhook_secret.strip()) > 0 else settings.btcpay_webhook_secret,
            }
            _db_settings_cache_time = datetime.utcnow()

            logger.info(f"BTCPay FINAL settings - url: {_db_settings_cache['url'][:30]}..., store_id: {_db_settings_cache['store_id']}")
            return _db_settings_cache

    except Exception as e:
        logger.warning(f"Could not load BTCPay settings from database: {e}")
        # Fall back to environment variables
        return {
            "url": settings.btcpay_url,
            "api_key": settings.btcpay_api_key,
            "store_id": settings.btcpay_store_id,
            "webhook_secret": settings.btcpay_webhook_secret,
        }


class BTCPayService:
    """BTCPay Server Greenfield API client"""

    def __init__(self):
        # These will be overridden by _load_settings() for async operations
        self._base_url = settings.btcpay_url
        self._api_key = settings.btcpay_api_key
        self._store_id = settings.btcpay_store_id
        self.timeout = 30.0

    async def _load_settings(self):
        """Load settings from database (called before each request)"""
        btcpay_settings = await get_btcpay_settings()
        self._base_url = btcpay_settings["url"]
        self._api_key = btcpay_settings["api_key"]
        self._store_id = btcpay_settings["store_id"]

    @property
    def base_url(self):
        return self._base_url

    @property
    def api_key(self):
        return self._api_key

    @property
    def store_id(self):
        return self._store_id

    @property
    def headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"token {self.api_key}",
            "Content-Type": "application/json"
        }

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None,
        params: Optional[Dict] = None
    ) -> Dict:
        """Make async HTTP request to BTCPay API"""
        # Load settings from database before each request
        await self._load_settings()

        # Replace {store_id} placeholder with actual store_id from settings
        endpoint = endpoint.replace("{store_id}", self.store_id)

        url = f"{self.base_url}/api/v1{endpoint}"

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                response = await client.request(
                    method=method,
                    url=url,
                    headers=self.headers,
                    json=data,
                    params=params
                )
                response.raise_for_status()
                return response.json() if response.text else {}

            except httpx.HTTPStatusError as e:
                logger.error(f"BTCPay API error: {e.response.status_code} - {e.response.text}")
                raise Exception(f"BTCPay API error: {e.response.status_code}")
            except httpx.RequestError as e:
                logger.error(f"BTCPay request failed: {e}")
                raise Exception(f"BTCPay connection error: {e}")

    # ============================================
    # Invoice Management
    # ============================================

    async def create_invoice(
        self,
        amount_sats: int,
        order_id: str,
        buyer_email: Optional[str] = None,
        metadata: Optional[Dict] = None,
        expiration_minutes: int = 30
    ) -> Dict:
        """Create a new BTCPay invoice"""
        data = {
            "amount": str(amount_sats),
            "currency": "SATS",
            "checkout": {
                "speedPolicy": "MediumSpeed",
                "paymentMethods": ["BTC", "BTC-LightningNetwork"],
                "expirationMinutes": expiration_minutes,
                "monitoringMinutes": 60,
                "redirectURL": f"https://pod21.com/order/{order_id}/status",
                "redirectAutomatically": True
            },
            "metadata": {
                "orderId": order_id,
                **(metadata or {})
            }
        }

        if buyer_email:
            data["metadata"]["buyerEmail"] = buyer_email

        return await self._request(
            "POST",
            "/stores/{store_id}/invoices",
            data=data
        )

    async def get_invoice(self, invoice_id: str) -> Dict:
        """Get invoice details"""
        return await self._request(
            "GET",
            f"/stores/{{store_id}}/invoices/{invoice_id}"
        )

    async def get_invoice_payment_methods(self, invoice_id: str) -> Dict:
        """Get payment methods for invoice"""
        return await self._request(
            "GET",
            f"/stores/{{store_id}}/invoices/{invoice_id}/payment-methods"
        )

    # ============================================
    # Lightning Payments
    # ============================================

    async def send_lightning_payment(
        self,
        lightning_address: str,
        amount_sats: int,
        memo: str = ""
    ) -> Dict:
        """
        Send Lightning payment to a Lightning Address.
        Resolves LNURL and pays the invoice.
        """
        # Resolve Lightning Address to LNURL
        invoice = await self._resolve_lightning_address(
            lightning_address, amount_sats, memo
        )

        if not invoice:
            raise Exception(f"Could not resolve Lightning Address: {lightning_address}")

        # Pay the invoice via BTCPay
        return await self._pay_lightning_invoice(invoice)

    async def _resolve_lightning_address(
        self,
        address: str,
        amount_sats: int,
        comment: str = ""
    ) -> Optional[str]:
        """
        Resolve Lightning Address to BOLT11 invoice.
        Lightning Address format: user@domain
        """
        # Parse address
        match = re.match(r'^([^@]+)@([^@]+)$', address)
        if not match:
            raise ValueError(f"Invalid Lightning Address format: {address}")

        username, domain = match.groups()

        # Build LNURL endpoint
        lnurl_url = f"https://{domain}/.well-known/lnurlp/{username}"

        async with httpx.AsyncClient(timeout=10.0) as client:
            try:
                # Step 1: Get LNURL metadata
                response = await client.get(lnurl_url)
                response.raise_for_status()
                lnurl_data = response.json()

                if lnurl_data.get("status") == "ERROR":
                    raise Exception(f"LNURL error: {lnurl_data.get('reason')}")

                # Verify amount is within bounds
                min_sendable = lnurl_data.get("minSendable", 1000)  # millisats
                max_sendable = lnurl_data.get("maxSendable", 100000000000)

                amount_msats = amount_sats * 1000

                if amount_msats < min_sendable or amount_msats > max_sendable:
                    raise Exception(
                        f"Amount {amount_sats} sats out of range "
                        f"({min_sendable//1000}-{max_sendable//1000} sats)"
                    )

                # Step 2: Request invoice
                callback = lnurl_data.get("callback")
                if not callback:
                    raise Exception("No callback URL in LNURL response")

                params = {"amount": amount_msats}
                if comment and lnurl_data.get("commentAllowed", 0) > 0:
                    params["comment"] = comment[:lnurl_data["commentAllowed"]]

                invoice_response = await client.get(callback, params=params)
                invoice_response.raise_for_status()
                invoice_data = invoice_response.json()

                if invoice_data.get("status") == "ERROR":
                    raise Exception(f"Invoice error: {invoice_data.get('reason')}")

                return invoice_data.get("pr")  # BOLT11 invoice

            except httpx.RequestError as e:
                logger.error(f"LNURL resolution failed: {e}")
                raise Exception(f"Could not reach Lightning Address provider: {e}")

    async def _pay_lightning_invoice(self, bolt11: str) -> Dict:
        """Pay a BOLT11 Lightning invoice via BTCPay"""
        # Use BTCPay's Lightning API to pay
        # This requires a Lightning node connected to BTCPay

        data = {
            "BOLT11": bolt11
        }

        try:
            result = await self._request(
                "POST",
                "/stores/{store_id}/lightning/BTC/invoices/pay",
                data=data
            )

            logger.info(f"Lightning payment sent: {result}")
            return result

        except Exception as e:
            logger.error(f"Lightning payment failed: {e}")
            raise

    # ============================================
    # Payouts (Requires manual approval in BTCPay)
    # ============================================

    async def create_payout_request(
        self,
        destination: str,
        amount_sats: int,
        order_uuid: str,
        provider_name: str = ""
    ) -> Dict:
        """
        Create a payout request that requires manual approval in BTCPay Server.

        Args:
            destination: Lightning Address or BOLT11 invoice
            amount_sats: Amount to pay in satoshis
            order_uuid: Order ID for reference
            provider_name: Provider name for the description

        Returns:
            Payout object from BTCPay API
        """
        data = {
            "destination": destination,
            "amount": str(amount_sats),
            "paymentMethod": "BTC-LightningNetwork",
            "metadata": {
                "orderId": order_uuid,
                "provider": provider_name,
                "source": "POD21-auto"
            }
        }

        try:
            result = await self._request(
                "POST",
                "/stores/{store_id}/payouts",
                data=data
            )
            logger.info(f"Payout request created for order {order_uuid[:8]}: {result.get('id', 'unknown')}")
            return result
        except Exception as e:
            logger.error(f"Failed to create payout request for order {order_uuid[:8]}: {e}")
            raise

    async def get_payout(self, payout_id: str) -> Dict:
        """Get payout details"""
        return await self._request(
            "GET",
            f"/stores/{{store_id}}/payouts/{payout_id}"
        )

    async def create_refund_payout(
        self,
        amount_sats: int,
        destination: str,
        description: str = ""
    ) -> Optional[str]:
        """
        Create a refund payout request. Returns payout ID.

        Args:
            amount_sats: Amount to refund in satoshis
            destination: Lightning Address for the refund
            description: Description for the payout

        Returns:
            Payout ID string if successful, None otherwise
        """
        data = {
            "destination": destination,
            "amount": str(amount_sats),
            "paymentMethod": "BTC-LightningNetwork",
            "metadata": {
                "type": "refund",
                "description": description,
                "source": "POD21-refund"
            }
        }

        try:
            result = await self._request(
                "POST",
                "/stores/{store_id}/payouts",
                data=data
            )
            payout_id = result.get("id")
            logger.info(f"Refund payout created: {payout_id} for {amount_sats} sats")
            return payout_id
        except Exception as e:
            logger.error(f"Failed to create refund payout: {e}")
            return None

    # ============================================
    # Pull Payments (Alternative payout method)
    # ============================================

    async def create_pull_payment(
        self,
        amount_sats: int,
        name: str,
        description: str = "",
        expiration_days: int = 30
    ) -> Dict:
        """Create a pull payment (allows provider to claim funds)"""
        data = {
            "name": name,
            "description": description,
            "amount": str(amount_sats),
            "currency": "SATS",
            "paymentMethods": ["BTC-LightningNetwork", "BTC"],
            "autoApproveClaims": True,
            "startsAt": datetime.utcnow().isoformat(),
            "expiresAt": (datetime.utcnow() + timedelta(days=expiration_days)).isoformat()
        }

        return await self._request(
            "POST",
            "/stores/{store_id}/pull-payments",
            data=data
        )

    # ============================================
    # Wallet Info
    # ============================================

    async def get_wallet_balance(self) -> Dict:
        """Get store wallet balance"""
        return await self._request(
            "GET",
            "/stores/{store_id}/payment-methods/onchain/BTC/wallet"
        )

    async def get_lightning_balance(self) -> Dict:
        """Get Lightning node balance"""
        return await self._request(
            "GET",
            "/stores/{store_id}/lightning/BTC/balance"
        )

    # ============================================
    # Health Check
    # ============================================

    async def health_check(self) -> bool:
        """Check if BTCPay is reachable"""
        try:
            await self._request("GET", "/health")
            return True
        except Exception:
            return False


# ============================================
# Price Conversion
# ============================================

class PriceConverter:
    """Convert between EUR/USD and SATS using BTCPay Server rates (with CoinGecko fallback)"""

    def __init__(self):
        self._cache: Dict[str, float] = {}
        self._cache_time: Optional[datetime] = None
        self._cache_duration = timedelta(minutes=5)

    async def get_btc_price(self, currency: str = "EUR") -> float:
        """Get current BTC price in fiat - tries BTCPay first, then CoinGecko"""
        # Check cache
        if (
            self._cache_time and
            datetime.utcnow() - self._cache_time < self._cache_duration and
            currency in self._cache
        ):
            return self._cache[currency]

        # Try BTCPay Server rates API first
        try:
            price = await self._get_btcpay_rate(currency)
            if price and price > 0:
                self._cache[currency] = price
                self._cache_time = datetime.utcnow()
                logger.info(f"BTCPay rate BTC/{currency}: {price}")
                return price
        except Exception as e:
            logger.warning(f"BTCPay rate fetch failed: {e}")

        # Fallback to CoinGecko
        try:
            price = await self._get_coingecko_rate(currency)
            if price and price > 0:
                self._cache[currency] = price
                self._cache_time = datetime.utcnow()
                logger.info(f"CoinGecko rate BTC/{currency}: {price}")
                return price
        except Exception as e:
            logger.warning(f"CoinGecko rate fetch failed: {e}")

        # Return cached value if available
        if currency in self._cache:
            logger.info(f"Using cached rate for {currency}")
            return self._cache[currency]

        # No rate available
        raise Exception(f"Could not get BTC/{currency} rate from any source")

    async def _get_btcpay_rate(self, currency: str) -> Optional[float]:
        """Get rate from BTCPay Server"""
        btcpay_settings = await get_btcpay_settings()
        base_url = btcpay_settings["url"]
        api_key = btcpay_settings["api_key"]
        store_id = btcpay_settings["store_id"]

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{base_url}/api/v1/stores/{store_id}/rates",
                headers={"Authorization": f"token {api_key}"},
                params={"currencyPair": f"BTC_{currency.upper()}"}
            )
            response.raise_for_status()
            data = response.json()

            if data and len(data) > 0:
                return float(data[0].get("rate", 0))
        return None

    async def _get_coingecko_rate(self, currency: str) -> Optional[float]:
        """Get rate from CoinGecko (fallback)"""
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={
                    "ids": "bitcoin",
                    "vs_currencies": currency.lower()
                }
            )
            response.raise_for_status()
            data = response.json()
            return float(data["bitcoin"][currency.lower()])

    async def eur_to_sats(self, eur_amount: float) -> int:
        """Convert EUR to satoshis"""
        btc_price = await self.get_btc_price("EUR")
        btc_amount = eur_amount / btc_price
        sats = int(btc_amount * 100_000_000)
        return sats

    async def sats_to_eur(self, sats: int) -> float:
        """Convert satoshis to EUR"""
        btc_price = await self.get_btc_price("EUR")
        btc_amount = sats / 100_000_000
        eur = btc_amount * btc_price
        return round(eur, 2)


# Global price converter instance
price_converter = PriceConverter()
