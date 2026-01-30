-- Migration 002: Add Users table and refund columns
-- Run with: docker exec -i pod21-db psql -U pod21 -d pod21 < migrations/002_add_users_and_refunds.sql

-- ============================================
-- 1. Create Users table
-- ============================================
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    nostr_pubkey VARCHAR(64) UNIQUE NOT NULL,
    nostr_npub VARCHAR(100),
    nostr_name VARCHAR(100),
    nostr_picture VARCHAR(500),
    nostr_nip05 VARCHAR(255),
    nostr_about TEXT,
    lightning_address VARCHAR(255),
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW(),
    last_login TIMESTAMP,
    deleted_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_users_pubkey ON users(nostr_pubkey);

-- ============================================
-- 2. Add new payment status enum values
-- ============================================
-- Check if enum values exist before adding
DO $$
BEGIN
    -- Add refund_pending if not exists
    IF NOT EXISTS (
        SELECT 1 FROM pg_enum
        WHERE enumlabel = 'refund_pending'
        AND enumtypid = (SELECT oid FROM pg_type WHERE typname = 'paymentstatusenum')
    ) THEN
        ALTER TYPE paymentstatusenum ADD VALUE 'refund_pending';
    END IF;

    -- Add refunded if not exists
    IF NOT EXISTS (
        SELECT 1 FROM pg_enum
        WHERE enumlabel = 'refunded'
        AND enumtypid = (SELECT oid FROM pg_type WHERE typname = 'paymentstatusenum')
    ) THEN
        ALTER TYPE paymentstatusenum ADD VALUE 'refunded';
    END IF;
END$$;

-- ============================================
-- 3. Add user_id column to orders
-- ============================================
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'orders' AND column_name = 'user_id'
    ) THEN
        ALTER TABLE orders ADD COLUMN user_id INTEGER REFERENCES users(id);
    END IF;
END$$;

-- ============================================
-- 4. Add refund tracking columns to orders
-- ============================================
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'orders' AND column_name = 'refund_amount_sats'
    ) THEN
        ALTER TABLE orders ADD COLUMN refund_amount_sats BIGINT;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'orders' AND column_name = 'btcpay_refund_id'
    ) THEN
        ALTER TABLE orders ADD COLUMN btcpay_refund_id VARCHAR(100);
    END IF;
END$$;

-- ============================================
-- 5. Verify migration
-- ============================================
SELECT 'Migration 002 complete' AS status;
SELECT table_name FROM information_schema.tables WHERE table_name = 'users';
SELECT column_name FROM information_schema.columns WHERE table_name = 'orders' AND column_name IN ('user_id', 'refund_amount_sats', 'btcpay_refund_id');
