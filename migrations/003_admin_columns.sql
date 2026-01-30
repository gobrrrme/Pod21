-- POD21 Migration: Admin Backend Columns
-- Run with: docker exec pod21-db psql -U pod21 -d pod21 -f /migrations/003_admin_columns.sql

-- =============================================
-- 1. Add columns to providers table
-- =============================================

ALTER TABLE providers ADD COLUMN IF NOT EXISTS is_approved BOOLEAN DEFAULT FALSE;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS total_orders INTEGER DEFAULT 0;

-- =============================================
-- 2. Update existing providers to approved
-- =============================================

UPDATE providers SET is_approved = TRUE WHERE is_approved IS NULL;
UPDATE providers SET is_active = TRUE WHERE is_active IS NULL;

-- =============================================
-- Done
-- =============================================

SELECT 'Migration 003_admin_columns completed successfully' AS status;
