CREATE TABLE IF NOT EXISTS experiment_run (
    run_id           TEXT PRIMARY KEY,
    plan             TEXT NOT NULL,
    environment      TEXT NOT NULL,
    started_at       TIMESTAMPTZ NOT NULL,
    finished_at      TIMESTAMPTZ,
    git_revision     TEXT,
    edge_image_tag   TEXT
);

CREATE TABLE IF NOT EXISTS run_window (
    run_id           TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    repetition       INTEGER NOT NULL,
    target_node      TEXT NOT NULL,
    impaired_at      TIMESTAMPTZ NOT NULL,
    recovered_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, repetition, target_node, impaired_at)
);

CREATE TABLE IF NOT EXISTS flow_sample (
    run_id           TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node             TEXT NOT NULL,
    event            TEXT NOT NULL,
    flow             INTEGER NOT NULL,
    sequence         BIGINT,
    occurred_at      TIMESTAMPTZ NOT NULL,
    size_bytes       INTEGER,
    protocol         TEXT,
    destination      TEXT
);

CREATE INDEX IF NOT EXISTS flow_sample_run_time ON flow_sample (run_id, occurred_at);
CREATE INDEX IF NOT EXISTS flow_sample_run_event ON flow_sample (run_id, event);

CREATE TABLE IF NOT EXISTS node_sample (
    run_id                  TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node                    TEXT NOT NULL,
    observed_at             TIMESTAMPTZ NOT NULL,
    cpu_busy_jiffies        BIGINT NOT NULL,
    cpu_total_jiffies       BIGINT NOT NULL,
    memory_total_bytes      BIGINT NOT NULL,
    memory_available_bytes  BIGINT NOT NULL,
    PRIMARY KEY (run_id, node, observed_at)
);

CREATE TABLE IF NOT EXISTS interface_sample (
    run_id           TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node             TEXT NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    interface        TEXT NOT NULL,
    received_bytes   BIGINT NOT NULL,
    received_packets BIGINT NOT NULL,
    received_drops   BIGINT NOT NULL,
    sent_bytes       BIGINT NOT NULL,
    sent_packets     BIGINT NOT NULL,
    sent_drops       BIGINT NOT NULL,
    PRIMARY KEY (run_id, node, observed_at, interface)
);
