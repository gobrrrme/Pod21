# Pod21 Whitepaper

**A Decentralized 3D Printing Network**

Version 1.0 | February 2026

---

## Abstract

Pod21 is a decentralized marketplace connecting people who need 3D printed objects with providers who own 3D printers. By leveraging Bitcoin Lightning for instant payments and Nostr for identity and communication, Pod21 eliminates traditional intermediaries while preserving user privacy and enabling global, permissionless participation.

---

## 1. Introduction

### The Problem

Traditional 3D printing services suffer from several limitations:

- **Centralization**: Large platforms control pricing, take significant fees, and can deplatform users arbitrarily
- **Payment friction**: Credit cards, PayPal, and bank transfers add fees, delays, and geographic restrictions
- **Privacy concerns**: Users must provide extensive personal data to centralized platforms
- **Geographic limitations**: Many services only operate in specific regions

### The Solution

Pod21 creates a peer-to-peer marketplace where:

- Anyone with a 3D printer can become a provider
- Anyone can order prints without creating accounts on centralized platforms
- Payments settle instantly via Lightning Network
- Identity is portable via Nostr keys
- Only the provider sees shipping information

---

## 2. Architecture

### 2.1 Core Components

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│    User     │────▶│   Pod21     │────▶│  Provider   │
│  (Browser)  │     │  Platform   │     │  (Printer)  │
└─────────────┘     └─────────────┘     └─────────────┘
       │                   │                   │
       │                   ▼                   │
       │            ┌─────────────┐            │
       │            │  BTCPay     │            │
       │            │  Server     │            │
       │            └─────────────┘            │
       │                   │                   │
       ▼                   ▼                   ▼
┌─────────────────────────────────────────────────┐
│              Nostr Relay Network                │
└─────────────────────────────────────────────────┘
```

### 2.2 Technology Stack

| Layer | Technology | Purpose |
|-------|------------|---------|
| Identity | Nostr (NIP-07, NIP-04, NIP-17) | Authentication, messaging |
| Payments | Bitcoin Lightning via BTCPay | Instant settlement |
| Slicing | PrusaSlicer | Print time/material estimation |
| Storage | PostgreSQL | Order and provider data |
| Encryption | Fernet (AES-128) | Data at rest protection |

### 2.3 Data Flow

1. **Upload**: User uploads 3MF/STL file
2. **Slice**: Platform estimates print time and material usage
3. **Quote**: User selects provider, sees price in sats
4. **Pay**: Lightning invoice generated, user pays
5. **Notify**: Provider receives encrypted DM via Nostr
6. **Print**: Provider prints and ships
7. **Payout**: Provider receives sats minus platform fee

---

## 3. Identity & Authentication

### 3.1 Nostr-Based Identity

Users and providers authenticate using Nostr keypairs. This provides:

- **Portability**: Same identity works across all Nostr-compatible services
- **Self-sovereignty**: No email/password to be leaked or reset
- **Reputation**: Public key history visible on Nostr

### 3.2 Authentication Methods

| Method | Use Case |
|--------|----------|
| NIP-07 Browser Extension | Desktop users with Alby, nos2x, etc. |
| DM Login Code | Mobile users without extensions |
| API Keys | Provider automation/integrations |

### 3.3 DM Login Flow

For users without browser extensions:

1. User enters their npub
2. Platform sends one-time word via Nostr DM
3. User enters word to complete login
4. Session established with JWT token

This enables mobile-first users to participate without installing extensions.

---

## 4. Payments

### 4.1 Lightning Network

All payments flow through Bitcoin's Lightning Network:

- **Speed**: Payments confirm in seconds
- **Fees**: Typically < 1 sat for any amount
- **Global**: No banking restrictions
- **Privacy**: No personal financial data required

### 4.2 Payment Flow

```
User                    Platform                 Provider
  │                         │                        │
  │── Lightning Invoice ───▶│                        │
  │                         │                        │
  │◀── Invoice (bolt11) ────│                        │
  │                         │                        │
  │── Pay Invoice ─────────▶│                        │
  │                         │                        │
  │                         │── Nostr DM (order) ───▶│
  │                         │                        │
  │                         │         ... printing ...
  │                         │                        │
  │                         │◀── Tracking info ──────│
  │                         │                        │
  │                         │── Lightning Payout ───▶│
  │                         │                        │
```

### 4.3 Pricing Model

| Component | Description |
|-----------|-------------|
| Base price | Provider-set rate per gram/hour |
| Material cost | Calculated from sliced model |
| Shipping | Provider-specified by region |
| Platform fee | Percentage of total (transparent) |

All prices displayed in satoshis with clear breakdown.

### 4.4 Provider Payouts

Providers receive payouts to their Lightning address after order fulfillment:

1. Order marked as shipped with tracking
2. Platform creates payout request in BTCPay
3. Admin approves payout
4. Sats sent instantly to provider's Lightning address

---

## 5. Privacy & Security

### 5.1 Data Minimization

Pod21 collects only what's necessary:

| Data | Who Sees It | Encrypted |
|------|-------------|-----------|
| Nostr pubkey | Public | No (it's public) |
| Shipping address | Provider only | Yes |
| Email (optional) | Provider only | Yes |
| Lightning address | Platform | Yes |
| Order history | User, Provider, Admin | Partially |

### 5.2 Encryption

All sensitive data encrypted at rest using Fernet symmetric encryption:

- Shipping addresses
- Contact information
- Lightning addresses
- API keys and secrets

### 5.3 No Accounts Required

Users can place orders without creating accounts:

1. Upload file
2. Select provider
3. Enter shipping info
4. Pay Lightning invoice
5. Receive order via provided contact method

Shipping data is encrypted and only accessible to the fulfilling provider.

---

## 6. Provider Network

### 6.1 Becoming a Provider

1. Authenticate with Nostr keypair
2. Submit application with printer details
3. Set pricing and shipping zones
4. Receive approval
5. Start accepting orders

### 6.2 Provider Verification

Providers are verified through:

- Nostr identity history
- Sample print quality (optional)
- Community reputation
- Order completion rate

### 6.3 Provider Tools

- **Dashboard**: View and manage orders
- **Nostr DM Integration**: Receive orders, send updates
- **API Access**: Automate workflows
- **Earnings Tracking**: Monitor payouts in sats

---

## 7. Order Lifecycle

### 7.1 Status Flow

```
┌─────┐    ┌──────────┐    ┌──────────┐    ┌─────────┐    ┌───────────┐
│ New │───▶│ Assigned │───▶│ Printing │───▶│ Shipped │───▶│ Delivered │
└─────┘    └──────────┘    └──────────┘    └─────────┘    └───────────┘
                                                │
                                                ▼
                                          ┌───────────┐
                                          │  Payout   │
                                          │  Created  │
                                          └───────────┘
```

### 7.2 Communication

All order communication happens via Nostr DMs:

- Order notifications to provider
- Status updates to user
- Tracking information
- Support messages

This keeps communication decentralized and portable.

---

## 8. Economics

### 8.1 Fee Structure

| Fee Type | Amount | Recipient |
|----------|--------|-----------|
| Platform fee | ~5% | Pod21 |
| Lightning routing | < 1 sat | Network |
| Provider margin | Variable | Provider |

### 8.2 Sustainability

Platform fees fund:

- Infrastructure (servers, relays)
- Development
- Support
- Marketing

### 8.3 Provider Earnings

Providers keep the majority of each order:

```
Order Total: 10,000 sats
├── Platform Fee (5%): 500 sats
└── Provider Payout: 9,500 sats
```

---

## 9. Future Development

### 9.1 Planned Features

- **Reputation System**: On-chain proof of completed orders
- **Multi-provider Orders**: Split large orders across providers
- **Material Marketplace**: Providers buy/sell filament for sats
- **Design Marketplace**: Creators sell 3D models for sats
- **Escrow Options**: Trustless payment release on delivery

### 9.2 Decentralization Roadmap

| Phase | Status | Description |
|-------|--------|-------------|
| 1. MVP | Complete | Centralized platform, Lightning payments |
| 2. Nostr Integration | Complete | Decentralized identity and messaging |
| 3. Federation | Planned | Multiple platform instances |
| 4. Full P2P | Research | Direct user-provider connections |

---

## 10. Conclusion

Pod21 demonstrates that decentralized marketplaces are not only possible but practical. By combining:

- **Nostr** for identity and communication
- **Lightning** for instant, global payments
- **Open source** for transparency and trust

We create a 3D printing network that serves users and providers without extractive intermediaries.

The future of commerce is peer-to-peer. Pod21 is building it, one print at a time.

---

## References

- [Nostr Protocol](https://github.com/nostr-protocol/nostr)
- [Lightning Network](https://lightning.network)
- [BTCPay Server](https://btcpayserver.org)
- [NIP-07: Browser Extensions](https://github.com/nostr-protocol/nips/blob/master/07.md)
- [NIP-04: Encrypted DMs](https://github.com/nostr-protocol/nips/blob/master/04.md)
- [NIP-17: Gift Wrapped DMs](https://github.com/nostr-protocol/nips/blob/master/17.md)

---

## Contact

- **Website**: https://pod21.com
- **Nostr**: npub1pod21...
- **GitHub**: https://github.com/pod21

---

*Pod21 is open source software. This whitepaper is subject to change as the project evolves.*
