# Changelog

All notable changes to this project will be documented in this file.

## [2026-02-02] - Admin Payout Management

### Provider Payout Display & Manual Creation

Added ability for admins to view payout status and manually create provider payouts from the order detail page.

**New Features:**
- **Payout Status Display:** Shows whether payout has been created, pending approval, or not yet created
- **Create Payout Button:** Creates a BTCPay payout request for orders that are paid but not yet paid out
- **Separate Payout API Key:** New `btcpay_payout_api_key` setting for dedicated payout permissions
- **Dual Implementation:**
  - Option A: Calls nostr bot's new `/create-payout/{order_uuid}` endpoint
  - Option B: Falls back to direct BTCPay API call from admin container

**Files Modified:**
- `nostr_bot/main.py` - Added `/create-payout/{order_uuid}` endpoint, support for dedicated payout API key
- `nostr_bot/payout_service.py` - Fixed API field name and amount conversion
- `admin/main.py` - Added payout creation endpoint, BTCPay integration, separate payout API key support
- `admin/templates/order_detail.html` - Added Provider Payout section with status and button

**BTCPay API Fixes:**
- Changed `paymentMethod` to `payoutMethodId` (correct field name)
- Added sats to BTC conversion (BTCPay expects BTC amounts: 5745 sats → 0.00005745 BTC)
- Requires API key with `btcpay.store.cancreatenonapprovedpullpayments` permission

**Workflow:**
1. Admin opens order detail page
2. If order is paid but no payout exists, "Create Payout Request" button appears
3. Clicking creates a payout in BTCPay Server (amount in BTC, shows as sats in BTCPay UI)
4. Admin approves payout in BTCPay to send funds to provider's lightning address

---

## [2026-02-02] - Nostr Bot Default Protocol Change

### Default to NIP-04 for Unknown Users

**Change:** Bot now defaults to NIP-04 (legacy) instead of NIP-17 (Gift Wrap) when sending DMs to users it hasn't received a message from.

**Reason:** Many Nostr clients still only support NIP-04. Users were missing messages because the bot defaulted to NIP-17 which their clients couldn't decrypt.

**Behavior:**
- New users → NIP-04 (for compatibility)
- Users who sent NIP-04 → NIP-04
- Users who sent NIP-17 → NIP-17
- `force_protocol` parameter still available to override

**File Modified:** `nostr_bot/main.py` line 811

---

## [2026-02-02] - Admin Bug Fixes + Tracking Validation

### Provider Management - Fixed Approve Button Display

**Issue:** The "Approve" button was showing for all providers including already approved ones.

**Cause:** PostgreSQL enum values are stored uppercase (`APPROVED`) but the template compared against lowercase (`approved`).

**Fix:** Updated the SQL query to use `LOWER(status::text)` for consistent lowercase comparison.

**File Modified:** `admin/main.py` line 457

### Order Status - Tracking Number Validation

**Issue:** Orders could be marked as "Shipped" without entering a tracking number.

**Fix:** Both admin and provider dashboards now require a tracking number before allowing status change to "shipped".

**Files Modified:**
- `admin/main.py` - Added tracking validation for admin dashboard
- `routers/provider.py` - Added tracking validation for provider dashboard
- `admin/templates/order_detail.html` - Added user-friendly error message

**Error Message:** "Tracking number is required to mark this order as shipped. Please add tracking info first."

### Enum Case Consistency Fix

**Issue:** Various endpoints used lowercase enum values (`suspended`, `shipped`) but PostgreSQL expects uppercase (`SUSPENDED`, `SHIPPED`).

**Fixes Applied:**
- `admin/main.py:562` - Soft delete now uses `'SUSPENDED'` instead of `'suspended'`
- `admin/main.py:721` - Status update now uses `new_status.upper()`

---

## [2026-02-02] - Mobile Login Fixes + DM Login UI Simplification + Bot Protocol Override

### Nostr Bot - Force Protocol Option

Added `force_protocol` parameter to `/send-dm` endpoint to override auto-detected protocol.

**Use case:** Some users' Nostr clients only support NIP-04 (legacy encryption). If the bot hasn't received a message from them, it defaults to NIP-17 which they can't read.

**Usage:**
```bash
curl -X POST http://nostr-bot:8082/send-dm \
  -H "Content-Type: application/json" \
  -d '{"recipient": "npub1...", "message": "Hello", "force_protocol": "nip04"}'
```

**Values:**
- `"nip04"` - Force legacy NIP-04 encryption
- `"nip17"` - Force NIP-17 Gift Wrap encryption
- `null` (default) - Auto-detect based on user's previous messages

---

## [2026-02-02] - Mobile Login Fixes + DM Login UI Simplification

### Files Modified
- `templates/user/login.html`
- `templates/provider/login.html`
- `templates/provider/register.html`

### Summary
Fixed mobile-specific bugs in the Nostr DM login flow and simplified the UI by showing all fields on a single card.

### UI Changes

**Before:** Two-step hidden flow
- User enters npub, clicks "Send Login Word"
- Hidden code input section appears
- User enters code, clicks "Verify"

**After:** Single card with all fields visible
- npub input field (always visible)
- "Send Login Word" button
- Divider line
- Secret word input (disabled initially, grayed out)
- "Verify" button (disabled initially, grayed out)
- Cancel button

After clicking "Send Login Word":
- npub input becomes disabled (locked in)
- Secret word input becomes enabled
- Verify button becomes enabled
- Button text changes to "Resend"
- Focus moves to secret word input

### Mobile Bug Fixes

1. **Button Disable During Loading**
   - Buttons are disabled immediately on click to prevent double-tap issues on mobile
   - Re-enabled appropriately after success/failure

2. **Fetch Timeout with AbortController**
   - 15-second timeout prevents infinite loading on flaky mobile connections
   - Shows "Request timed out. Please try again." message on timeout

3. **Check response.ok Before Parsing**
   - Validates HTTP status before attempting to parse JSON
   - Throws descriptive error for server errors (e.g., "Server error: 500")

4. **Always Hide Loading in Finally Block**
   - `hideLoading()` called in `finally` block ensures loading overlay is always dismissed
   - Prevents stuck loading states on errors

5. **Mobile-Compatible Disabled State Handling**
   - Uses `removeAttribute('disabled')` instead of `.disabled = false` for better mobile browser compatibility
   - Uses `setAttribute('disabled', 'disabled')` for consistency
   - Added `setTimeout` delay before `.focus()` for mobile compatibility

### CSS Additions

```css
.dm-login-form {
    display: flex;
    flex-direction: column;
    gap: 15px;
}

.dm-login-form .form-group {
    display: flex;
    flex-direction: column;
    gap: 8px;
    text-align: left;
}

.dm-login-form .form-group label {
    color: #888;
    font-size: 0.9rem;
}

.dm-login-form .form-divider {
    height: 1px;
    background: #333;
    margin: 10px 0;
}

.dm-login-form input:disabled {
    opacity: 0.5;
    cursor: not-allowed;
}

.dm-login-form button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
}
```

### JavaScript Pattern (Applied to All Three Files)

```javascript
document.getElementById('sendLoginCode').addEventListener('click', async () => {
    const sendBtn = document.getElementById('sendLoginCode');
    const npubInput = document.getElementById('npubInput');
    const codeInput = document.getElementById('loginCodeInput');
    const verifyBtn = document.getElementById('verifyLoginCode');

    // Validation
    const npub = npubInput.value.trim();
    if (!npub || !npub.startsWith('npub1')) {
        showStatus('error', 'Please enter a valid npub');
        return;
    }

    // Disable button to prevent double-clicks
    sendBtn.disabled = true;
    showLoading('Sending login word...');

    // Timeout controller for mobile
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);

    let success = false;
    try {
        const response = await fetch('/api/user/auth/send-login-code', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ npub }),
            signal: controller.signal
        });

        clearTimeout(timeout);

        if (!response.ok) {
            throw new Error(`Server error: ${response.status}`);
        }

        const result = await response.json();

        if (result.success) {
            success = true;
            // Use removeAttribute for mobile compatibility
            npubInput.setAttribute('disabled', 'disabled');
            codeInput.removeAttribute('disabled');
            verifyBtn.removeAttribute('disabled');
            sendBtn.textContent = 'Resend';
            showStatus('success', 'Login word sent! Check your Nostr DMs.');
            // Focus after brief delay for mobile
            setTimeout(() => codeInput.focus(), 100);
        } else {
            showStatus('error', result.message || 'Failed to send code');
        }
    } catch (e) {
        if (e.name === 'AbortError') {
            showStatus('error', 'Request timed out. Please try again.');
        } else {
            showStatus('error', e.message || 'Failed to send login word');
        }
    } finally {
        clearTimeout(timeout);
        hideLoading();
        if (!success) {
            sendBtn.disabled = false;
        } else {
            sendBtn.removeAttribute('disabled');
        }
    }
});
```

### File-Specific Redirects
- `user/login.html` → `/user/dashboard`
- `provider/login.html` → `/provider/dashboard`
- `provider/register.html` → `/provider/register/complete?pubkey={hex}`

### Testing Verified
- Desktop browser: Flow works correctly
- Mobile (tested):
  - Multiple rapid taps only sends once
  - Timeout works on slow connections
  - Disabled fields properly enable after success
  - Enter key triggers verify on code input
