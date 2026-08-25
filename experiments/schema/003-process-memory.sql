CREATE TABLE IF NOT EXISTS process_sample (
    run_id           TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node             TEXT NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    process          TEXT NOT NULL,
    process_count    INTEGER NOT NULL,
    memory_bytes     BIGINT NOT NULL,
    metric           TEXT NOT NULL,
    PRIMARY KEY (run_id, node, observed_at, process)
);

CREATE INDEX IF NOT EXISTS process_sample_run_process ON process_sample (run_id, process);
