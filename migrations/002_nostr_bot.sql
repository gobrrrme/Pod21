-- POD21 Migration: Nostr Bot Support
-- Run with: docker exec pod21-db psql -U pod21 -d pod21 -f /migrations/002_nostr_bot.sql
-- Or copy-paste commands into psql

-- =============================================
-- 1. Add shipping columns to orders table
-- =============================================

ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_name VARCHAR(255);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_street TEXT;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_city VARCHAR(100);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_country VARCHAR(100);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_postal_code VARCHAR(20);
ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_notified BOOLEAN DEFAULT FALSE;
ALTER TABLE orders ADD COLUMN IF NOT EXISTS tracking_url VARCHAR(500);

-- =============================================
-- 2. Create nostr_bot_messages table
-- =============================================

CREATE TABLE IF NOT EXISTS nostr_bot_messages (
    id SERIAL PRIMARY KEY,
    order_id INTEGER REFERENCES orders(id),
    direction VARCHAR(10) NOT NULL,
    recipient_pubkey VARCHAR(64),
    sender_pubkey VARCHAR(64),
    nostr_event_id VARCHAR(64) UNIQUE,
    content_encrypted TEXT,
    content_plain TEXT,
    status VARCHAR(20) DEFAULT 'pending',
    error_message TEXT,
    retry_count INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT NOW(),
    sent_at TIMESTAMP
);

-- =============================================
-- 3. Create indexes
-- =============================================

CREATE INDEX IF NOT EXISTS idx_nostr_message_status ON nostr_bot_messages(status);
CREATE INDEX IF NOT EXISTS idx_nostr_message_order ON nostr_bot_messages(order_id);

-- =============================================
-- Done
-- =============================================

SELECT 'Migration 002_nostr_bot completed successfully' AS status;
