-- Bound the previous-bucket lookup as completed jobs accumulate.
CREATE INDEX IF NOT EXISTS ingest_job_source_schedule_idx
    ON ingest_job (source_id, created_at DESC);
