ALTER TABLE node_sample
    ADD COLUMN IF NOT EXISTS storage_path TEXT,
    ADD COLUMN IF NOT EXISTS storage_total_bytes BIGINT,
    ADD COLUMN IF NOT EXISTS storage_free_bytes BIGINT;
