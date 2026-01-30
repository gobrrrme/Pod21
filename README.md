# Pod21

**The Decentralized 3D Printing Network**

*Check it out live at [Pod21.com](https://pod21.com)*

Connect with 3D print providers worldwide. Pay with Bitcoin Lightning. No accounts, no passwords, just Nostr.

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

## Features

- **Passwordless Authentication** - Login with your Nostr identity (NIP-07) or receive a login code via DM
- **Bitcoin Lightning Payments** - Instant settlement via BTCPay Server Integration
- **Decentralized Messaging** - Order notifications and tracking via Nostr DMs (NIP-04/NIP-17)
- **Browser-Based Slicing** - Upload 3MF/STL files and get instant quotes using OrcaSlicer
- **Provider Marketplace** - Browse providers on an interactive globe, filter by location and rating
- **Censorship Resistant** - Built on open protocols, no central point of failure

## Architecture

Pod21 runs as a multi-container Docker stack:

| Container | Purpose |
|-----------|---------|
| `pod21-web` | FastAPI web application |
| `pod21-admin` | Admin dashboard (Flask) |
| `pod21-nostr-bot` | Nostr DM notifications ([Pod21-NostrBot](https://github.com/gobrrrme/Pod21-NostrBot)) |
| `pod21-slicer` | OrcaSlicer service |
| `pod21-db` | PostgreSQL database |

All sensitive data is encrypted at rest using Fernet (AES-128-CBC).

## Quick Start

### Prerequisites

- Docker and Docker Compose v2
- A BTCPay Server instance with Lightning enabled
- A Nostr private key for the bot (generate with any Nostr client)

### Setup

1. Clone the repository:
```bash
git clone https://github.com/gobrrrme/pod21.git
cd pod21
```

2. Copy the example environment file:
```bash
cp .env.example .env
```

3. Edit `.env` with your configuration:
```bash
# Generate secure keys:
python -c "import secrets; print(secrets.token_urlsafe(32))"

# Required variables:
DB_PASSWORD=your-secure-database-password
DB_ENCRYPTION_KEY=your-32-char-encryption-key
SECRET_KEY=your-32-char-jwt-secret
```

4. Start the stack:
```bash
docker compose up -d
```

5. Access the admin panel at `http://localhost:8083` to configure:
   - BTCPay Server connection
   - Nostr bot private key
   - Platform fee percentage
   - Pricing configuration

## Configuration

### Environment Variables (`.env`)

Only bootstrap values go in `.env`:

| Variable | Description |
|----------|-------------|
| `DB_PASSWORD` | PostgreSQL password |
| `DB_ENCRYPTION_KEY` | Fernet encryption key (32 chars) |
| `SECRET_KEY` | JWT signing secret |
| `DEBUG` | Enable debug mode (default: false) |

### Database Settings

All other settings (BTCPay, Nostr, pricing) are stored **encrypted** in the database and managed via the Admin UI. This allows runtime configuration changes without redeploying containers.

## Development

### Project Structure

```
pod21/
├── main.py              # FastAPI application entry
├── config.py            # Configuration management
├── security.py          # JWT authentication
├── nostr_auth.py        # Nostr signature verification
├── schemas.py           # Pydantic models
├── db/                  # Database layer
│   ├── models.py        # SQLAlchemy models
│   ├── database.py      # Repository classes
│   └── encryption.py    # Fernet encryption
├── routers/             # API endpoints
│   ├── user.py          # User authentication
│   ├── provider.py      # Provider management
│   ├── payment.py       # BTCPay integration
│   └── slicing.py       # File processing
├── services/            # Business logic
│   ├── btcpay.py        # BTCPay Server client
│   └── slicer_service.py# OrcaSlicer integration
├── admin/               # Admin dashboard
├── templates/           # Jinja2 templates
├── static/              # CSS, JS, images
└── files/               # Slicer configuration
```

### Running Locally

For development with hot reload:
```bash
# Web container mounts source files as volumes
docker compose up -d --build web
```

### Database Migrations

SQL migrations are in `migrations/`. Apply manually via:
```bash
docker exec -it pod21-db psql -U pod21 -d pod21 -f /migrations/xxx.sql
```

## Security

- All sensitive fields encrypted with Fernet (AES-128-CBC)
- Passwords hashed with bcrypt
- JWT tokens for session management
- NIP-07 signature verification for Nostr auth
- Rate limiting on authentication endpoints
- Input validation via Pydantic

See `CLAUDE.md` for detailed security architecture documentation.

## Contributing

Contributions are welcome! Please read `CLAUDE.md` for architectural guidelines.

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Submit a pull request

## Tech Stack

- **Backend**: FastAPI, SQLAlchemy, asyncpg
- **Frontend**: Jinja2, vanilla JS, Three.js (globe)
- **Database**: PostgreSQL 16
- **Payments**: BTCPay Server
- **Messaging**: Nostr (nostr-sdk)
- **Slicing**: OrcaSlicer
- **Deployment**: Docker Compose

## Related Repositories

### [Pod21-NostrBot](https://github.com/gobrrrme/Pod21-NostrBot)

Our Nostr bot handles all DM-based functionality:
- Order notifications to providers via NIP-04/NIP-17 encrypted DMs
- Passwordless login codes for users without browser extensions
- Tracking number updates and order status changes
- Provider payouts via BTCPay Server

The bot runs as the `pod21-nostr-bot` container and shares the same database and encryption key as the main application.

## License

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**.

This means:
- You can view, use, and modify the code
- You can run your own instance
- If you modify and run it as a network service, you **must** publish your source code
- Any derivative work must also be AGPL-3.0

See [LICENSE](LICENSE) for the full text.

## Credits

Built by Bitcoiners for Bitcoiners.






Co-developed with [Claude](https://claude.ai).

---

**Pod21** - Decentralizing 3D printing, one layer at a time.
