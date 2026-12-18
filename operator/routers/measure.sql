BEGIN;
CREATE TABLE IF NOT EXISTS records(run VARCHAR, source VARCHAR, line BIGINT, payload JSON);
DELETE FROM records WHERE run = getvariable('run');
INSERT INTO records
SELECT getvariable('run'), parse_filename(filename, true), ordinality, json
FROM read_ndjson_objects(getvariable('files'), filename = true) WITH ORDINALITY;
INSERT INTO records
SELECT getvariable('run'), parse_filename(filename, true), generate_subscripts(lines, 1), to_json(unnest(lines))
FROM (SELECT filename, string_split(rtrim(content, chr(10)), chr(10)) AS lines FROM read_text(getvariable('meshes')) WHERE content <> '');

CREATE TABLE IF NOT EXISTS run_files(run VARCHAR, name VARCHAR, payload JSON);
DELETE FROM run_files WHERE run = getvariable('run');
INSERT INTO run_files
SELECT getvariable('run'), parse_filename(filename, true), CAST(content AS JSON)
FROM read_text(getvariable('snapshots'));

CREATE OR REPLACE VIEW api AS
SELECT run, source, line, (payload->>'at')::TIMESTAMP_NS AS observed,
       payload->>'type' AS event_type, payload->>'resourceVersion' AS resource_version,
       payload->'object' AS object
FROM records WHERE source IN ('pods', 'nodes', 'events');

CREATE OR REPLACE VIEW requests AS
SELECT run, payload->>'client' AS client, (payload->>'seq')::BIGINT AS seq,
       (payload->>'sent')::TIMESTAMP_NS AS sent, (payload->>'due')::TIMESTAMP_NS AS due,
       (payload->>'mono_ms')::BIGINT AS mono_ms, payload->>'outcome' AS outcome,
       (payload->>'lag_ms')::DOUBLE AS lag_ms, (payload->>'latency_ms')::DOUBLE AS latency_ms,
       payload->>'version' AS version, payload->>'node' AS node, payload->>'error' AS error
FROM records WHERE starts_with(source, 'client-') AND (payload->>'final') IS NULL;

CREATE OR REPLACE VIEW mesh AS
SELECT run, substr(source, 10) AS node, line, regexp_extract(text, '^(\S+) ', 1)::TIMESTAMP_NS AS logged,
       CASE WHEN text LIKE '%] Dial legacy network between %' THEN 'local'
            WHEN text LIKE '%] Dial libp2p network between %' THEN 'tunnel'
            WHEN text LIKE '%"Dial failed"%' THEN 'failed'
            WHEN text LIKE '%"Couldn''t find an endpoint for service"%' THEN 'missing'
            WHEN text LIKE '%Setting endpoints%' THEN 'endpoints' END AS event,
       coalesce(nullif(regexp_extract(text, 'between (\S+) - \{', 1), ''), nullif(regexp_extract(text, 'endpoint:="[^:"]*:([^:"]+):', 1), '')) AS pod,
       coalesce(nullif(regexp_extract(text, ' - \{\w+ (\S+) ', 1), ''), nullif(regexp_extract(text, 'endpoint:="([^:"]+):', 1), '')) AS target,
       nullif(regexp_extract(text, ' (?:servicePortName|service)="([^"]*)"', 1), '') AS service,
       nullif(regexp_extract(text, ' endpoints=(\[[^\]]*\])', 1), '') AS endpoints,
       nullif(regexp_extract(text, ' err="([^"]*)"', 1), '') AS error,
       text
FROM (SELECT run, source, line, payload->>'$' AS text FROM records WHERE starts_with(source, 'edgemesh-'));

CREATE OR REPLACE VIEW counts AS
SELECT run, payload->>'client' AS client, (payload->>'slots')::BIGINT AS slots,
       (payload->>'completed')::BIGINT AS completed, (payload->>'missed')::BIGINT AS missed,
       (payload->>'dropped')::BIGINT AS dropped
FROM records WHERE (payload->>'final') = 'true';

CREATE OR REPLACE VIEW clocks AS
SELECT run, name, host.key AS node, (payload->>'MaxCombinedMS')::DOUBLE AS max_combined_ms,
       (payload->>'MaxWindowCombinedMS')::DOUBLE AS max_window_combined_ms, (host.value->>'Start')::TIMESTAMP_NS AS started,
       (host.value->>'Finish')::TIMESTAMP_NS AS finished, host.value->>'Source' AS source,
       (host.value->>'BoundMS')::DOUBLE AS bound_ms, (host.value->>'OffsetMS')::DOUBLE AS offset_ms,
       host.value->>'Boot' AS boot, host.value->>'Daemon' AS daemon, host.value->>'Raw' AS raw
FROM run_files, json_each(payload, '$.Hosts') AS host WHERE starts_with(name, 'clock-');

CREATE OR REPLACE VIEW clock_windows AS
SELECT run, bound.key AS node, bound.value::DOUBLE AS window_bound_ms
FROM run_files, json_each(payload, '$.WindowBoundMS') AS bound WHERE name = 'clock-after';

CREATE OR REPLACE VIEW timing AS
SELECT run,
       max(CASE WHEN name = 'steady' THEN (payload->>'$')::TIMESTAMP_NS END) AS steady_start,
       max(CASE WHEN name = 'apply' THEN (payload->>'apply_sent')::TIMESTAMP_NS END) AS apply_sent,
       max(CASE WHEN name = 'apply' THEN (payload->>'t_apply')::TIMESTAMP_NS END) AS t_apply
FROM run_files GROUP BY run;

CREATE OR REPLACE VIEW convergence AS
SELECT run, node.key AS node,
       (payload->>'$.together')::TIMESTAMP_NS AS together,
       (payload->>('$.first."' || node.key || '"'))::TIMESTAMP_NS AS t_conv,
       node.value::BOOLEAN AS final
FROM run_files, json_each(payload, '$.final') AS node WHERE name = 'convergence';
COMMIT;
