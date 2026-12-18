BEGIN;
CREATE TABLE IF NOT EXISTS mesh_lines(run VARCHAR, node VARCHAR, line BIGINT, text VARCHAR);
DELETE FROM mesh_lines WHERE run = getvariable('run');
INSERT INTO mesh_lines
SELECT getvariable('run'), regexp_extract(filename, 'edgemesh-([^/]+)\.log$', 1), generate_subscripts(lines, 1), unnest(lines)
FROM (SELECT filename, string_split(rtrim(content, chr(10)), chr(10)) AS lines FROM read_text(getvariable('mesh_files')) WHERE content <> '');

CREATE OR REPLACE VIEW mesh AS
SELECT * FROM (
    SELECT run, node, line, regexp_extract(text, '^(\S+) ', 1)::TIMESTAMP_NS AS logged,
           CASE WHEN text LIKE '%] Dial legacy network between %' THEN 'local'
                WHEN text LIKE '%] Dial libp2p network between %' THEN 'tunnel'
                WHEN text LIKE '%"Dial failed"%' THEN 'failed'
                WHEN text LIKE '%"Couldn''t find an endpoint for service"%' THEN 'missing'
                WHEN text LIKE '%Setting endpoints%' THEN 'endpoints' END AS event,
           coalesce(nullif(regexp_extract(text, 'between (\S+) - \{', 1), ''), nullif(regexp_extract(text, 'endpoint:="[^:"]*:([^:"]+):', 1), '')) AS pod,
           coalesce(nullif(regexp_extract(text, ' - \{\w+ (\S+) ', 1), ''), nullif(regexp_extract(text, 'endpoint:="([^:"]+):', 1), '')) AS target,
           nullif(regexp_extract(text, ' (?:servicePortName|service)="([^"]*)"', 1), '') AS service,
           nullif(regexp_extract(text, ' endpoints=(\[[^\]]*\])', 1), '') AS endpoints,
           nullif(regexp_extract(text, ' err="([^"]*)"', 1), '') AS error
    FROM mesh_lines
) WHERE event IS NOT NULL;
COMMIT;
