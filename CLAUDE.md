# Pod21 Project Reference for Claude

**READ THIS FILE BEFORE MAKING ANY CHANGES!**

This document contains critical architectural decisions and patterns that MUST be followed to maintain consistency across all containers.

---

## 1. Container Architecture

All containers share **ONE PostgreSQL database** and **ONE encryption key**.

| Container | Image | Port | Purpose |
|-----------|-------|------|---------|
| pod21-web | devapp-web | 8080 | Main FastAPI app (orders, providers, users) |
| pod21-admin | devapp-admin | 8083 | Admin Flask app (settings, provider approval) |
| pod21-nostr-bot | devapp-nostr-bot | 8082 | Nostr DM bot (notifications, tracking) |
| pod21-slicer | pod21-slicer:stable | 8081 | 3D model slicer service |
| pod21-db | postgres:16-alpine | 5432 | PostgreSQL 16 database |

### Container Communication
```
[User] → [Nginx :443] → [pod21-web :8080]
                      → [pod21-admin :8083]

[pod21-web] → [pod21-slicer :8081] (slicing)
            → [pod21-nostr-bot :8082] (notifications)
            → [pod21-db :5432] (data)

[pod21-admin] → [pod21-db :5432] (settings, providers)

[pod21-nostr-bot] → [pod21-db :5432] (orders, messages)
                  → [Nostr Relays] (DMs)
```

---

## 2. Database & Encryption

### Single Source of Truth
- **Database**: PostgreSQL 16 (`pod21-db`)
- **Connection**: `postgresql+asyncpg://pod21:${DB_PASSWORD}@db:5432/pod21`
- **Encryption Key**: `DB_ENCRYPTION_KEY` (same for ALL containers)

### Encryption Algorithm (IDENTICAL in all containers)
```python
# All use SHA256 → Base64 → Fernet
key_bytes = hashlib.sha256(encryption_key.encode()).digest()
fernet_key = base64.urlsafe_b64encode(key_bytes)
fernet = Fernet(fernet_key)
```

### Encryption Format
- Encrypted values: `ENC:{base64_fernet_ciphertext}`
- Plaintext fallback: `PLAIN:{value}` (when encryption disabled)
- Legacy/unencrypted: raw value (no prefix)

### Encrypted Fields

| Table | Field | Encrypted |
|-------|-------|-----------|
| providers | lightning_address | YES |
| users | lightning_address | YES |
| orders | customer_email | YES |
| orders | shipping_name | YES |
| orders | shipping_street | YES |
| orders | shipping_city | YES |
| orders | shipping_postal_code | YES |
| app_settings | btcpay_api_key | YES |
| app_settings | btcpay_webhook_secret | YES |
| app_settings | nostr_bot_privkey | YES |
| login_codes | code_encrypted | YES |
| login_codes | pubkey_encrypted | YES |
| login_codes | client_ip_encrypted | YES |
| nostr_bot_messages | content_plain | YES |

### NOT Encrypted (by design)
- `nostr_pubkey` - Public keys are public, needed for DB lookups
- `login_codes.pubkey_hash` - SHA256 hash for lookups

---

## 3. Key Files by Container

### pod21-web (Main App)
```
main.py                    # FastAPI app, routes, lifespan
config.py                  # Settings from env/db
db/
  database.py              # Repositories (CRUD operations)
  models.py                # SQLAlchemy models
  encryption.py            # encrypt()/decrypt() functions
  __init__.py              # Exports all repositories
routers/
  user.py                  # User auth, login codes, orders
  provider.py              # Provider registration, profile
  payment.py               # BTCPay, checkout, webhooks
security.py                # JWT tokens, auth decorators
nostr_auth.py              # npub_to_hex, signature verification
```

### pod21-admin
```
admin/
  main.py                  # Flask app, all routes
  templates/               # Jinja2 templates
```
- Has its own `encrypt_value()`/`decrypt_value()` functions
- Uses same algorithm as web container

### pod21-nostr-bot
```
nostr_bot/
  main.py                  # FastAPI app, NostrBot class, DM handling
  db_client.py             # DatabaseClient with encryption
  payout_service.py        # BTCPay payout creation
  requirements.txt         # nostr-sdk, asyncpg, etc.
```
- Uses nostr-sdk (Rust bindings) for NIP-17/NIP-04
- Has own `_encrypt()`/`_decrypt()` methods (same algorithm)

### pod21-slicer
```
slicer/
  main.py                  # FastAPI app
  slicer_service.py        # PrusaSlicer integration
```
- Stateless, no database access
- Only processes 3MF/STL files

---

## 4. Authentication Patterns

### Nostr Auth (Users & Providers)
1. Client requests challenge: `GET /api/user/auth/challenge`
2. Client signs with Nostr key (NIP-07 or manual)
3. Client submits: `POST /api/user/auth/verify` with signed event
4. Server verifies signature, creates JWT token

### Login Code Auth (Users without extensions)
1. User submits npub: `POST /api/user/auth/send-login-code`
2. Server generates 6-digit code, stores encrypted in `login_codes` table
3. Server calls Nostr bot to send DM: `POST nostr-bot:8082/send-login-code`
4. User receives DM, enters code: `POST /api/user/auth/verify-login-code`
5. Server verifies against encrypted DB record, creates JWT

### Provider API Keys
- Stored in `provider_api_keys` table
- Secret hashed with bcrypt
- Used for programmatic access

### Admin Auth
- Nostr-based (same as users)
- Checks against admin whitelist in settings

---

## 5. Settings Management

### app_settings Table
- Single source for all dynamic configuration
- Managed via Admin container
- Read by all containers

### Key Settings
```
btcpay_url              # BTCPay Server URL
btcpay_api_key          # API Key (ENCRYPTED)
btcpay_store_id         # Store ID
btcpay_webhook_secret   # Webhook secret (ENCRYPTED)
nostr_bot_privkey       # Bot private key (ENCRYPTED)
nostr_relays            # Comma-separated relay URLs
platform_fee_percent    # Platform fee (default 5%)
price_*                 # Pricing configuration
```

### How Containers Read Settings

**Web Container:**
```python
from db import SettingsRepository, get_session
async with get_session() as session:
    value = await SettingsRepository.get(session, "btcpay_api_key")
    # Returns decrypted value
```

**Nostr Bot:**
```python
db = DatabaseClient(database_url, encryption_key)
value = await db.get_setting("nostr_bot_privkey")
# Returns decrypted value
```

**Admin Container:**
```python
# Direct SQL with decrypt_value()
result = await session.execute(text("SELECT value FROM app_settings WHERE key = :key"), {"key": key})
value = decrypt_value(result.scalar())
```

---

## 6. Order Flow

```
1. User uploads 3MF/STL → pod21-web
2. pod21-web → pod21-slicer (slice file)
3. User selects provider, enters shipping
4. pod21-web creates BTCPay invoice
5. User pays via Lightning
6. BTCPay webhook → pod21-web (payment confirmed)
7. pod21-web → pod21-nostr-bot (notify provider)
8. Provider receives DM with order details
9. Provider ships, replies with tracking
10. pod21-nostr-bot updates order status
11. pod21-nostr-bot creates BTCPay payout
```

---

## 7. Common Pitfalls (AVOID THESE!)

### 1. Duplicate Encryption Logic
**WRONG:** Creating new encryption functions
**RIGHT:** Use existing `db/encryption.py` or container's equivalent

### 2. In-Memory Storage for Sensitive Data
**WRONG:** `LOGIN_CODES = {}` (doesn't survive restarts, no multi-instance)
**RIGHT:** Store in database with encryption

### 3. Hardcoded Settings
**WRONG:** `BTCPAY_URL = "https://..."`
**RIGHT:** Read from `app_settings` table or environment

### 4. Direct Database Queries Without Encryption
**WRONG:** `SELECT lightning_address FROM providers` → returns `ENC:...`
**RIGHT:** Use repository methods that decrypt, or call `decrypt()` explicitly

### 5. Different Encryption Keys per Container
**WRONG:** Each container with its own key
**RIGHT:** All containers use same `DB_ENCRYPTION_KEY`

### 6. Storing Private Keys Unencrypted
**WRONG:** Plain nsec/privkey in database
**RIGHT:** Encrypt with Fernet before storing

### 7. Forgetting to Export New Repositories
**WRONG:** Create repository but don't export from `db/__init__.py`
**RIGHT:** Add to both imports and `__all__` list

---

## 8. Adding New Features Checklist

### New Database Table
- [ ] Add model to `db/models.py`
- [ ] Add repository to `db/database.py`
- [ ] Export from `db/__init__.py` (both imports AND `__all__`)
- [ ] Identify sensitive fields → use `encrypt()`

### New Encrypted Field
- [ ] Use `Text` type in model (encrypted values can be long)
- [ ] Encrypt on write: `encrypt(value)`
- [ ] Decrypt on read: `decrypt(value)`
- [ ] Add to encrypted fields list in this document

### New API Endpoint
- [ ] Add to appropriate router in `routers/`
- [ ] Use `async with get_session() as session:` for DB access
- [ ] Use `AuditLogRepository.log()` for sensitive actions
- [ ] Return consistent response format

### New Setting
- [ ] Add to `SettingsRepository.DEFAULT_SETTINGS`
- [ ] If sensitive, add to `SENSITIVE_SETTING_KEYS` in `db/encryption.py`
- [ ] Document in admin UI

---

## 9. Testing Commands

```bash
# Check container logs
docker logs -f pod21-web
docker logs -f pod21-admin
docker logs -f pod21-nostr-bot

# Database access
docker exec -it pod21-db psql -U pod21 -d pod21

# Check encryption is working
docker exec pod21-db psql -U pod21 -d pod21 -c \
  "SELECT key, LEFT(value, 20) FROM app_settings WHERE key = 'btcpay_api_key';"
# Should show: btcpay_api_key | ENC:gAAAAA...

# Restart all containers
docker compose restart

# Rebuild and restart
docker compose up -d --build
```

---

## 10. Environment Variables vs Database Settings

### IMPORTANT: Two-Tier Configuration

**Tier 1: `.env` file (Bootstrap only)**
Only these values belong in `.env`:
```env
# Database connection (needed before DB is available)
DATABASE_URL=postgresql+asyncpg://pod21:password@db:5432/pod21
DB_PASSWORD=your-db-password

# Encryption key (needed to decrypt DB values)
DB_ENCRYPTION_KEY=your-32-char-key

# JWT signing (stateless, not stored in DB)
SECRET_KEY=your-jwt-secret

# Debug mode
DEBUG=false
```

**Tier 2: `app_settings` table (Everything else)**
All other settings are stored ENCRYPTED in the database and managed via Admin UI:
```
btcpay_url              → ENCRYPTED in DB
btcpay_api_key          → ENCRYPTED in DB
btcpay_store_id         → ENCRYPTED in DB
btcpay_webhook_secret   → ENCRYPTED in DB
nostr_bot_privkey       → ENCRYPTED in DB
nostr_relays            → in DB (not sensitive)
platform_fee_percent    → in DB
price_*                 → in DB
```

### Why This Matters
- `.env` values are visible in docker-compose, logs, process lists
- Database values are encrypted at rest with Fernet
- Admin can change settings without redeploying containers
- Nostr bot loads settings from DB on startup (falls back to env only if DB fails)

### Container Startup Order
1. Container reads `DB_ENCRYPTION_KEY` from environment
2. Container connects to database
3. Container loads settings from `app_settings` table
4. Container decrypts sensitive settings using the key
5. If DB setting missing → may fall back to env (legacy support only)

---

## 11. File Locations Quick Reference

| What | Where |
|------|-------|
| Main app entry | `/home/brrr/devapp/main.py` |
| Database models | `/home/brrr/devapp/db/models.py` |
| Repositories | `/home/brrr/devapp/db/database.py` |
| Encryption | `/home/brrr/devapp/db/encryption.py` |
| User routes | `/home/brrr/devapp/routers/user.py` |
| Provider routes | `/home/brrr/devapp/routers/provider.py` |
| Payment routes | `/home/brrr/devapp/routers/payment.py` |
| Admin app | `/home/brrr/devapp/admin/main.py` |
| Nostr bot | `/home/brrr/devapp/nostr_bot/main.py` |
| Nostr bot DB | `/home/brrr/devapp/nostr_bot/db_client.py` |
| Docker compose | `/home/brrr/devapp/docker-compose.yml` |
| Environment | `/home/brrr/devapp/.env` |
| This file | `/home/brrr/devapp/CLAUDE.md` |

---

General guidelines and things to remember when building Pod21.com - The decentralized 3D-printing network

- We alway follow highest and most up to date security standards. Encrypt everything.
- This app will be open source and claude will be credited in the repo, make sure to follow high standards in case the app faces scrutiny
- We are bitcoiners, nostr users, we like lightning and 3D printing, we pay in sats, we must think like bitcoiners and nostr users when building
- Bitcoin and BTCpayserver and lightning invoices are involved, that means bad people with lots of resources will try to break things, we must be prepared.
- Hackers might try to use the bot or our API to create or modify invoices or find ways to trigger payouts (once fully implemented) or drain funds in other ways, we must make it impossible.
- Visual consistency is very important, all parts of the website must follow the same dark neobrutalism CSS and must look and feel the same. Example: Prices always displayed in "1 234 sats" space as thousand separator, sats all lowercase.
- Language consistency is equally important, we build the site in english and always use the same, casual, short, competent and friendly style
- Pod21 is always written like this "Pod21", only the P is uppercase.
- We want an easy way for the site to autotranslate at some point in the future
- We need maximum SEO optimization in form of metatags and alt descriptions for everything which often reference the pod21.com domain, all the things that are not seen by users but make a big difference, be my SEO guru
- Whenever a user profile or provider profile is displayed on the site it must contain: nostr pfp, bio (truncated), nostr name and nip05 name, tiny copy button for npub, klick on nostr name opens new tab to njump.me/npub, follow and zap icons which work, read up on nostr zaps,. Below the social/nostr info, a small section which marks providers and makes them stand out visually, a nostr purple badge with white checkmark signals that they are approved providers, unapproved are red.
- We use docker compose v2 and docker commands need sudo so you cannot execute them but can give me the correct commands to do so
- You can question my ideas and offer superior ways to solve problems, you try to be as efficient as possible and we avoid debug loops
- Double check everything





**Last Updated:** 2026-01-17
**Containers:** web, admin, nostr-bot, slicer, db
