/**
 * POD21 Nostr Login Module
 *
 * Supports:
 * - NIP-07: Browser extensions (Alby, nos2x, etc.)
 * - NIP-46: Nostr Connect / Bunker (nsecBunker, Amber, etc.)
 * - Amber: Android signer app with deep links
 * - QR Code: For mobile apps to scan
 *
 * Usage:
 *   const login = new NostrLogin({
 *     challengeEndpoint: '/api/user/auth/challenge',
 *     verifyEndpoint: '/api/user/auth/verify',
 *     onSuccess: (result) => { ... },
 *     onError: (error) => { ... }
 *   });
 *
 *   login.loginWithExtension();
 *   login.loginWithNostrConnect(bunkerUrl);
 *   login.loginWithAmber();
 */

class NostrLogin {
    constructor(options = {}) {
        this.challengeEndpoint = options.challengeEndpoint || '/api/user/auth/challenge';
        this.verifyEndpoint = options.verifyEndpoint || '/api/user/auth/verify';
        this.onSuccess = options.onSuccess || (() => {});
        this.onError = options.onError || ((e) => console.error(e));
        this.onStatusChange = options.onStatusChange || (() => {});

        // NIP-46 state
        this.nip46Client = null;
        this.nip46Session = null;

        // Default relays for NIP-46
        this.defaultRelays = [
            'wss://relay.nsec.app',
            'wss://relay.damus.io',
            'wss://nos.lol'
        ];

        // Current challenge
        this.currentChallenge = null;

        // Amber callback handling - defer until DOM is ready
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => this._setupAmberCallback());
        } else {
            // DOM already loaded, run immediately but with a small delay for UI setup
            setTimeout(() => this._setupAmberCallback(), 100);
        }
    }

    /**
     * Get a fresh challenge from the server
     */
    async getChallenge() {
        try {
            const response = await fetch(this.challengeEndpoint);
            const data = await response.json();
            this.currentChallenge = data.challenge;
            return data.challenge;
        } catch (error) {
            throw new Error('Failed to get authentication challenge');
        }
    }

    /**
     * Create the authentication event
     */
    createAuthEvent(challenge, pubkey = null) {
        return {
            kind: 22242,
            created_at: Math.floor(Date.now() / 1000),
            tags: [
                ['challenge', challenge],
                ['r', 'wss://relay.damus.io'],
                ['r', 'wss://nos.lol']
            ],
            content: `POD21 Login: ${challenge}`,
            ...(pubkey && { pubkey })
        };
    }

    /**
     * Verify signed event with server
     */
    async verifyWithServer(challenge, signedEvent) {
        const response = await fetch(this.verifyEndpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ challenge, event: signedEvent })
        });

        const result = await response.json();

        if (!response.ok || !result.success) {
            throw new Error(result.message || result.error || 'Authentication failed');
        }

        return result;
    }

    /**
     * Store authentication tokens
     */
    storeAuth(result, type = 'user') {
        if (type === 'user') {
            localStorage.setItem('user_token', result.token);
            document.cookie = `user_token=${result.token}; path=/; max-age=86400; samesite=lax`;

            if (result.user) {
                localStorage.setItem('pod21_user', JSON.stringify({
                    name: result.user.name || result.user.nostr_name,
                    picture: result.user.picture || result.user.nostr_picture,
                    nip05: result.user.nip05 || result.user.nostr_nip05,
                    pubkey: result.user.pubkey || result.user.nostr_pubkey
                }));
            }
        } else if (type === 'provider') {
            localStorage.setItem('pod21_token', result.token);
            if (result.provider) {
                localStorage.setItem('pod21_provider', JSON.stringify(result.provider));
            }
        }
    }

    // ==========================================
    // NIP-07: Browser Extension Login
    // ==========================================

    /**
     * Check if NIP-07 extension is available
     */
    hasExtension() {
        return typeof window.nostr !== 'undefined';
    }

    /**
     * Login with browser extension (NIP-07)
     */
    async loginWithExtension() {
        if (!this.hasExtension()) {
            throw new Error('Nostr extension not found. Please install Alby, nos2x, or another NIP-07 extension.');
        }

        this.onStatusChange('connecting', 'Connecting to extension...');

        try {
            // Get pubkey
            const pubkey = await window.nostr.getPublicKey();

            // Get challenge
            this.onStatusChange('challenge', 'Getting authentication challenge...');
            const challenge = await this.getChallenge();

            // Create and sign event
            this.onStatusChange('signing', 'Please sign the authentication request...');
            const event = this.createAuthEvent(challenge, pubkey);
            const signedEvent = await window.nostr.signEvent(event);

            // Verify with server
            this.onStatusChange('verifying', 'Verifying signature...');
            const result = await this.verifyWithServer(challenge, signedEvent);

            this.onStatusChange('success', 'Login successful!');
            this.onSuccess(result);
            return result;

        } catch (error) {
            this.onStatusChange('error', error.message);
            this.onError(error);
            throw error;
        }
    }

    // ==========================================
    // NIP-46: Nostr Connect / Bunker
    // ==========================================

    /**
     * Parse bunker:// URL
     * Format: bunker://<remote-signer-pubkey>?relay=<relay>&secret=<secret>
     */
    parseBunkerUrl(url) {
        if (!url.startsWith('bunker://')) {
            throw new Error('Invalid bunker URL');
        }

        const parsed = new URL(url);
        const remotePubkey = parsed.hostname || parsed.pathname.replace('//', '');
        const relay = parsed.searchParams.get('relay');
        const secret = parsed.searchParams.get('secret');

        return { remotePubkey, relay, secret };
    }

    /**
     * Generate nostrconnect:// URL for QR code
     * Format: nostrconnect://<client-pubkey>?relay=<relay>&metadata=<metadata>
     */
    async generateNostrConnectUrl(relays = null) {
        // Generate ephemeral keypair for this session
        const clientKeys = await this._generateEphemeralKeys();

        const connectRelays = relays || this.defaultRelays;
        const metadata = {
            name: 'POD21',
            url: window.location.origin,
            description: 'Decentralized 3D Printing Network'
        };

        let url = `nostrconnect://${clientKeys.pubkey}`;
        url += `?relay=${encodeURIComponent(connectRelays[0])}`;
        url += `&metadata=${encodeURIComponent(JSON.stringify(metadata))}`;

        // Store session data for later
        this.nip46Session = {
            clientKeys,
            relays: connectRelays,
            status: 'pending'
        };

        // Save to localStorage for persistence
        localStorage.setItem('nip46_pending_session', JSON.stringify({
            clientSecretKey: clientKeys.secretKey,
            relays: connectRelays,
            createdAt: Date.now()
        }));

        return url;
    }

    /**
     * Connect using bunker:// URL
     */
    async loginWithBunkerUrl(bunkerUrl) {
        this.onStatusChange('parsing', 'Parsing bunker URL...');

        try {
            const { remotePubkey, relay, secret } = this.parseBunkerUrl(bunkerUrl);

            if (!remotePubkey) {
                throw new Error('Invalid bunker URL: missing remote pubkey');
            }

            const relays = relay ? [relay] : this.defaultRelays;

            this.onStatusChange('connecting', 'Connecting to remote signer...');

            // For now, we'll use a simplified approach
            // In production, you'd want full NIP-46 implementation
            // This opens the bunker URL and waits for callback

            // Store pending connection
            const pendingConnection = {
                remotePubkey,
                relays,
                secret,
                createdAt: Date.now()
            };
            localStorage.setItem('nip46_pending', JSON.stringify(pendingConnection));

            // The full NIP-46 flow would involve:
            // 1. Connect to relay
            // 2. Subscribe to events tagged with our pubkey
            // 3. Send connect request
            // 4. Wait for ack
            // 5. Use the connection for signing

            this.onStatusChange('waiting', 'Waiting for signer approval...');

            // For apps that support deep linking, open the bunker URL
            window.location.href = bunkerUrl;

        } catch (error) {
            this.onStatusChange('error', error.message);
            this.onError(error);
            throw error;
        }
    }

    /**
     * Generate ephemeral keypair for NIP-46
     * Uses Web Crypto API for secure key generation
     */
    async _generateEphemeralKeys() {
        // Generate random 32 bytes for secret key
        const secretKeyBytes = new Uint8Array(32);
        crypto.getRandomValues(secretKeyBytes);
        const secretKey = Array.from(secretKeyBytes)
            .map(b => b.toString(16).padStart(2, '0'))
            .join('');

        // Derive public key (simplified - in production use secp256k1)
        // For demo purposes, we'll use a placeholder
        // Real implementation needs secp256k1 library
        const pubkey = secretKey; // Placeholder - needs proper derivation

        return { secretKey, pubkey };
    }

    // ==========================================
    // Amber (Android Signer)
    // ==========================================

    /**
     * Check if we're on Android
     */
    isAndroid() {
        return /android/i.test(navigator.userAgent);
    }

    /**
     * Login with Amber (Android signer app)
     * Uses nostrsigner: deep link protocol
     */
    async loginWithAmber() {
        this.onStatusChange('preparing', 'Preparing authentication...');

        try {
            // Get challenge first
            const challenge = await this.getChallenge();
            console.log('[Amber] Got challenge:', challenge);

            // Create unsigned event with placeholder id (Amber will recalculate)
            const event = this.createAuthEvent(challenge);
            // Add placeholder fields that Amber expects
            event.id = '';
            event.pubkey = '';
            event.sig = '';

            const eventJson = JSON.stringify(event);
            console.log('[Amber] Event JSON:', eventJson);

            // Create callback URL - use clean base URL
            const baseUrl = window.location.origin + window.location.pathname;
            const callbackUrl = `${baseUrl}?amber_callback=1&challenge=${encodeURIComponent(challenge)}`;
            console.log('[Amber] Callback URL:', callbackUrl);

            // Build Amber URI with relay parameter
            // Format: nostrsigner:<event_json>?type=sign_event&returnType=event&callbackUrl=<url>&relay=<relay>
            const relay = 'wss://relay.damus.io';
            const amberUri = `nostrsigner:${encodeURIComponent(eventJson)}?` +
                `type=sign_event&` +
                `returnType=event&` +
                `relay=${encodeURIComponent(relay)}&` +
                `callbackUrl=${encodeURIComponent(callbackUrl)}`;

            console.log('[Amber] URI:', amberUri);

            // Store pending auth data
            localStorage.setItem('amber_pending', JSON.stringify({
                challenge,
                event: event,
                timestamp: Date.now()
            }));

            this.onStatusChange('opening', 'Opening Amber...');

            // Small delay to ensure storage is written
            await new Promise(resolve => setTimeout(resolve, 100));

            // Open Amber
            window.location.href = amberUri;

        } catch (error) {
            console.error('[Amber] Error:', error);
            this.onStatusChange('error', error.message);
            this.onError(error);
            throw error;
        }
    }

    /**
     * Setup handler for Amber callback
     */
    _setupAmberCallback() {
        // Check URL params on page load
        const urlParams = new URLSearchParams(window.location.search);

        console.log('[Amber Callback] URL params:', window.location.search);
        console.log('[Amber Callback] Has amber_callback:', urlParams.has('amber_callback'));

        if (urlParams.has('amber_callback')) {
            console.log('[Amber Callback] Processing callback...');

            // We're returning from Amber - get all params for debugging
            const eventParam = urlParams.get('event');
            const signatureParam = urlParams.get('signature') || urlParams.get('sig');
            const idParam = urlParams.get('id');
            const challengeParam = urlParams.get('challenge');
            const pubkeyParam = urlParams.get('pubkey');

            console.log('[Amber Callback] event:', eventParam ? eventParam.substring(0, 100) + '...' : 'null');
            console.log('[Amber Callback] signature:', signatureParam);
            console.log('[Amber Callback] id:', idParam);
            console.log('[Amber Callback] challenge:', challengeParam);
            console.log('[Amber Callback] pubkey:', pubkeyParam);

            // Get stored challenge and event
            const pendingData = localStorage.getItem('amber_pending');
            console.log('[Amber Callback] Pending data exists:', !!pendingData);

            if (!pendingData) {
                console.error('[Amber Callback] No pending Amber authentication found');
                this.onError(new Error('No pending authentication. Please try again.'));
                return;
            }

            const { challenge, event: originalEvent, timestamp } = JSON.parse(pendingData);
            console.log('[Amber Callback] Stored challenge:', challenge);

            // Check if not expired (10 minutes)
            if (Date.now() - timestamp > 10 * 60 * 1000) {
                localStorage.removeItem('amber_pending');
                console.error('[Amber Callback] Authentication expired');
                this.onError(new Error('Authentication expired. Please try again.'));
                return;
            }

            // Clean up URL immediately
            const cleanUrl = new URL(window.location.href);
            cleanUrl.search = '';
            window.history.replaceState({}, '', cleanUrl.toString());

            // Process the response
            if (eventParam) {
                // Full signed event returned
                try {
                    const signedEvent = JSON.parse(decodeURIComponent(eventParam));
                    console.log('[Amber Callback] Parsed signed event:', signedEvent);
                    this._processAmberResponse(challengeParam || challenge, signedEvent);
                } catch (e) {
                    console.error('[Amber Callback] Failed to parse event:', e);
                    this.onError(new Error('Failed to parse signed event from Amber'));
                }
            } else if (signatureParam) {
                // Signature only returned - reconstruct the event
                console.log('[Amber Callback] Reconstructing event from signature...');
                try {
                    const signedEvent = {
                        ...originalEvent,
                        id: idParam || '',
                        pubkey: pubkeyParam || '',
                        sig: signatureParam
                    };

                    // If we don't have pubkey, we can't proceed
                    if (!signedEvent.pubkey) {
                        throw new Error('Missing pubkey in Amber response');
                    }

                    console.log('[Amber Callback] Reconstructed event:', signedEvent);
                    this._processAmberResponse(challengeParam || challenge, signedEvent);
                } catch (e) {
                    console.error('[Amber Callback] Failed to reconstruct event:', e);
                    this.onError(new Error('Failed to process Amber signature: ' + e.message));
                }
            } else {
                console.error('[Amber Callback] No event or signature in response');
                this.onError(new Error('Amber did not return a signed event. Please try again.'));
            }

            // Clean up storage
            localStorage.removeItem('amber_pending');
        }
    }

    /**
     * Process Amber callback response
     */
    async _processAmberResponse(challenge, signedEvent) {
        console.log('[Amber] Processing response with challenge:', challenge);
        console.log('[Amber] Signed event:', JSON.stringify(signedEvent));

        this.onStatusChange('verifying', 'Verifying signature...');

        try {
            const result = await this.verifyWithServer(challenge, signedEvent);
            console.log('[Amber] Verification successful:', result);
            this.onStatusChange('success', 'Login successful!');
            this.onSuccess(result);
        } catch (error) {
            console.error('[Amber] Verification failed:', error);
            this.onStatusChange('error', error.message);
            this.onError(error);
        }
    }

    /**
     * Check if there's a pending Amber callback in the URL
     */
    hasAmberCallback() {
        return window.location.search.includes('amber_callback');
    }

    /**
     * Manually trigger Amber callback processing
     * Call this after UI is ready if automatic detection fails
     */
    checkAmberCallback() {
        if (this.hasAmberCallback()) {
            console.log('[Amber] Manual callback check triggered');
            this._setupAmberCallback();
        }
    }

    // ==========================================
    // Manual Event Paste
    // ==========================================

    /**
     * Process a manually pasted signed event
     */
    async processSignedEvent(eventData, challenge = null) {
        this.onStatusChange('parsing', 'Parsing event...');

        try {
            let signedEvent;

            // Try to parse as JSON
            if (typeof eventData === 'string') {
                try {
                    signedEvent = JSON.parse(eventData);
                } catch {
                    // Maybe it's a nostr: URI
                    if (eventData.startsWith('nostr:')) {
                        const jsonStr = decodeURIComponent(eventData.replace('nostr:', ''));
                        signedEvent = JSON.parse(jsonStr);
                    } else {
                        throw new Error('Invalid event format');
                    }
                }
            } else {
                signedEvent = eventData;
            }

            // Extract challenge from event if not provided
            if (!challenge) {
                for (const tag of signedEvent.tags || []) {
                    if (tag[0] === 'challenge') {
                        challenge = tag[1];
                        break;
                    }
                }
            }

            if (!challenge) {
                challenge = this.currentChallenge;
            }

            if (!challenge) {
                throw new Error('No challenge found. Please try again.');
            }

            // Verify with server
            this.onStatusChange('verifying', 'Verifying signature...');
            const result = await this.verifyWithServer(challenge, signedEvent);

            this.onStatusChange('success', 'Login successful!');
            this.onSuccess(result);
            return result;

        } catch (error) {
            this.onStatusChange('error', error.message);
            this.onError(error);
            throw error;
        }
    }

    // ==========================================
    // QR Code Generation
    // ==========================================

    /**
     * Generate QR code data for mobile login
     * Returns data suitable for QRCode library
     */
    async generateQRData(type = 'nostrconnect') {
        if (type === 'nostrconnect') {
            // Generate nostrconnect:// URL
            return await this.generateNostrConnectUrl();
        } else if (type === 'event') {
            // Generate event to sign (for apps that support it)
            const challenge = await this.getChallenge();
            const event = this.createAuthEvent(challenge);

            // Create a simple data URL with the event
            const data = {
                type: 'pod21_login',
                event: event,
                callback: `${window.location.origin}${this.verifyEndpoint}`,
                returnUrl: window.location.href
            };

            return JSON.stringify(data);
        }

        throw new Error('Unknown QR type');
    }

    // ==========================================
    // Utility Methods
    // ==========================================

    /**
     * Detect best login method for current device
     */
    detectBestMethod() {
        // Desktop with extension
        if (this.hasExtension()) {
            return 'extension';
        }

        // Android
        if (this.isAndroid()) {
            return 'amber';
        }

        // iOS or other mobile
        if (/iPhone|iPad|iPod/i.test(navigator.userAgent)) {
            return 'qr'; // Show QR for desktop signer apps
        }

        // Desktop without extension
        return 'qr';
    }

    /**
     * Get list of available login methods
     */
    getAvailableMethods() {
        const methods = [];

        if (this.hasExtension()) {
            methods.push({
                id: 'extension',
                name: 'Browser Extension',
                description: 'Sign with Alby, nos2x, or other NIP-07 extension',
                icon: 'extension',
                recommended: true
            });
        }

        methods.push({
            id: 'nostrconnect',
            name: 'Nostr Connect',
            description: 'Connect with nsecBunker or compatible signer',
            icon: 'link'
        });

        if (this.isAndroid()) {
            methods.push({
                id: 'amber',
                name: 'Amber',
                description: 'Sign with Amber Android app',
                icon: 'android',
                recommended: !this.hasExtension()
            });
        }

        methods.push({
            id: 'qr',
            name: 'QR Code',
            description: 'Scan with mobile Nostr app',
            icon: 'qr_code'
        });

        methods.push({
            id: 'paste',
            name: 'Paste Event',
            description: 'Manually paste a signed event',
            icon: 'content_paste'
        });

        return methods;
    }
}

// Export for use
if (typeof module !== 'undefined' && module.exports) {
    module.exports = NostrLogin;
}
