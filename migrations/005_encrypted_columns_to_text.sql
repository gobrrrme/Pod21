-- Migration 005: Increase column sizes for encrypted data
-- Encrypted data (Fernet + base64) is much longer than plain text
-- These columns store encrypted PII and need TEXT type

-- Alter shipping columns to TEXT for encrypted data
ALTER TABLE orders ALTER COLUMN customer_email TYPE TEXT;
ALTER TABLE orders ALTER COLUMN shipping_name TYPE TEXT;
ALTER TABLE orders ALTER COLUMN shipping_city TYPE TEXT;
ALTER TABLE orders ALTER COLUMN shipping_postal_code TYPE TEXT;
-- shipping_street is already TEXT

-- Note: shipping_country remains VARCHAR(100) as it's not encrypted (used for filtering)
