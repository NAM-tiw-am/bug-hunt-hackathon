-- F-A-06 (partial): make the audit chain hash keyed (HMAC) instead of plain
-- unkeyed SHA-256. Status: additive (expand only); existing rows keep working.
--
-- Existing rows were hashed with SHA-256 and have no algorithm marker. The new
-- column defaults to 'sha256', so every historical row verifies exactly as
-- before; new rows are written with 'hmac' and recomputed with HMAC-SHA256
-- under a server key derived from JWT_SECRET. Verification reads the per-row
-- algorithm, so both kinds of row coexist in one chain.

ALTER TABLE audit.entries ADD COLUMN IF NOT EXISTS hash_algo VARCHAR(8) NOT NULL DEFAULT 'sha256';