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

ALTER TABLE node_sample
    ADD COLUMN IF NOT EXISTS storage_path TEXT,
    ADD COLUMN IF NOT EXISTS storage_total_bytes BIGINT,
    ADD COLUMN IF NOT EXISTS storage_free_bytes BIGINT;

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

ALTER TABLE experiment_run
    ADD COLUMN IF NOT EXISTS arm TEXT NOT NULL DEFAULT 'edgemesh',
    ADD COLUMN IF NOT EXISTS traffic_kind TEXT NOT NULL DEFAULT 'mgen',
    ADD COLUMN IF NOT EXISTS protocol TEXT;

ALTER TABLE run_window
    ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'partition',
    ADD COLUMN IF NOT EXISTS recovery_observed BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS probe_sample (
    run_id                    TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node                      TEXT NOT NULL,
    sequence                  INTEGER NOT NULL,
    sent_at                   TIMESTAMPTZ NOT NULL,
    monotonic_millis          BIGINT NOT NULL,
    transport                 TEXT NOT NULL,
    target_name               TEXT,
    target_port               INTEGER,
    dns_server                TEXT,
    dns_addresses             TEXT[],
    dns_latency_millis        DOUBLE PRECISION,
    dns_error_class           TEXT,
    connect_address           TEXT,
    connect_latency_millis    DOUBLE PRECISION,
    connect_error_class       TEXT,
    response_latency_millis   DOUBLE PRECISION,
    response_error_class      TEXT,
    responder_pod             TEXT,
    responder_ip              TEXT,
    responder_node            TEXT,
    total_latency_millis      DOUBLE PRECISION,
    outcome                   TEXT,
    failed_phase              TEXT,
    PRIMARY KEY (run_id, node, sequence)
);

CREATE INDEX IF NOT EXISTS probe_sample_run_time ON probe_sample (run_id, sent_at);
CREATE INDEX IF NOT EXISTS probe_sample_run_outcome ON probe_sample (run_id, outcome);

CREATE TABLE IF NOT EXISTS state_sample (
    run_id             TEXT NOT NULL REFERENCES experiment_run (run_id) ON DELETE CASCADE,
    node               TEXT NOT NULL,
    layer              TEXT NOT NULL,
    observed_at        TIMESTAMPTZ NOT NULL,
    monotonic_millis   BIGINT NOT NULL,
    latency_millis     DOUBLE PRECISION,
    error_class        TEXT,
    environment        TEXT,
    service_namespace  TEXT,
    service_name       TEXT,
    service_port       INTEGER,
    version            TEXT,
    item_count         INTEGER,
    truncated          BOOLEAN,
    PRIMARY KEY (run_id, node, layer, observed_at)
);

CREATE INDEX IF NOT EXISTS state_sample_run_time ON state_sample (run_id, observed_at);
CREATE INDEX IF NOT EXISTS state_sample_run_layer ON state_sample (run_id, layer);

CREATE TABLE IF NOT EXISTS dns_answer (
    run_id       TEXT NOT NULL,
    node         TEXT NOT NULL,
    layer        TEXT NOT NULL,
    observed_at  TIMESTAMPTZ NOT NULL,
    ordinal      INTEGER NOT NULL,
    address      TEXT,
    PRIMARY KEY (run_id, node, layer, observed_at, ordinal),
    FOREIGN KEY (run_id, node, layer, observed_at)
        REFERENCES state_sample (run_id, node, layer, observed_at) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS endpoint_address (
    run_id         TEXT NOT NULL,
    node           TEXT NOT NULL,
    layer          TEXT NOT NULL,
    observed_at    TIMESTAMPTZ NOT NULL,
    ordinal        INTEGER NOT NULL,
    address        TEXT,
    pod            TEXT,
    endpoint_node  TEXT,
    ready          BOOLEAN,
    PRIMARY KEY (run_id, node, layer, observed_at, ordinal),
    FOREIGN KEY (run_id, node, layer, observed_at)
        REFERENCES state_sample (run_id, node, layer, observed_at) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mesh_peer (
    run_id           TEXT NOT NULL,
    node             TEXT NOT NULL,
    layer            TEXT NOT NULL,
    observed_at      TIMESTAMPTZ NOT NULL,
    ordinal          INTEGER NOT NULL,
    peer             TEXT,
    peer_port        INTEGER,
    direction        TEXT,
    tx_queue_bytes   BIGINT,
    rx_queue_bytes   BIGINT,
    retransmits      INTEGER,
    PRIMARY KEY (run_id, node, layer, observed_at, ordinal),
    FOREIGN KEY (run_id, node, layer, observed_at)
        REFERENCES state_sample (run_id, node, layer, observed_at) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS conntrack_entry (
    run_id                     TEXT NOT NULL,
    node                       TEXT NOT NULL,
    layer                      TEXT NOT NULL,
    observed_at                TIMESTAMPTZ NOT NULL,
    ordinal                    INTEGER NOT NULL,
    protocol                   TEXT,
    state                      TEXT,
    timeout_seconds            INTEGER,
    original_source            TEXT,
    original_source_port       INTEGER,
    original_destination       TEXT,
    original_destination_port  INTEGER,
    reply_source               TEXT,
    reply_source_port          INTEGER,
    reply_destination          TEXT,
    reply_destination_port     INTEGER,
    unreplied                  BOOLEAN,
    assured                    BOOLEAN,
    PRIMARY KEY (run_id, node, layer, observed_at, ordinal),
    FOREIGN KEY (run_id, node, layer, observed_at)
        REFERENCES state_sample (run_id, node, layer, observed_at) ON DELETE CASCADE
);
