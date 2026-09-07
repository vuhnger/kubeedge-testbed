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
