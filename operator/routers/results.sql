BEGIN;
CREATE OR REPLACE TABLE attempts AS
SELECT concat(getvariable('uid'), '-', json->>'attempt') AS run,
       (json->>'attempt')::INTEGER AS attempt, json->>'variant' AS variant,
       (json->>'Position')::INTEGER AS original_position, (json->>'Replacement')::INTEGER AS replacement,
       (json->>'end')::TIMESTAMP_NS AS t_end, json->>'stopReason' AS stop_reason,
       json->>'cause' AS cause, getvariable('calibration') AS calibration_only,
       (json->>'cause') IS NULL AND NOT getvariable('calibration') AS valid
FROM read_json_objects(getvariable('journal')) WHERE (json->>'phase') = 'Resting';

CREATE OR REPLACE VIEW cuts AS
SELECT run, payload->>'node' AS node,
       make_timestamp_ns(replace(payload->>'cut', '.', '')::BIGINT) AS t_cut,
       make_timestamp_ns(replace(payload->>'restored', '.', '')::BIGINT) AS t_restored
FROM records WHERE starts_with(source, 'cut-');

CREATE OR REPLACE VIEW switches AS
WITH answers AS (
    SELECT run, client, node, version, sent,
           CASE WHEN latency_ms >= 0 THEN
               try(make_timestamp_ns(epoch_ns(sent) + round(latency_ms * 1000000)::BIGINT))
           END AS reply,
           row_number() OVER (PARTITION BY run, client, node ORDER BY sent, mono_ms, seq) AS ordinal
    FROM requests JOIN timing USING (run) JOIN attempts USING (run)
    WHERE outcome = 'answer' AND sent BETWEEN steady_start AND t_end
), last_old AS (
    SELECT run, client, node, max(ordinal) AS last_v1,
           max(reply) AS latest_known_reply,
           CASE WHEN count(reply) = count(*) THEN max(reply) END AS last_v1_reply
    FROM answers WHERE version = 'v1' GROUP BY ALL
), first_new AS (
    SELECT run, client, node, min(sent) AS t_v2,
           min(sent) FILTER (WHERE sent > last_v1_reply) AS t_v2_after_reply
    FROM answers JOIN last_old USING (run, client, node)
    WHERE version = 'v2' AND ordinal > last_v1 GROUP BY ALL
), pairs AS (
    SELECT c.run, c.client, n.client AS node
    FROM counts c JOIN counts n USING (run)
), bounded AS (
    SELECT run, variant, client, node, valid, t_apply, t_end, t_conv, t_v2,
           (epoch_ns(t_v2) - epoch_ns(t_conv)) / 1000000.0 AS delay_ms,
           client_bound_ms + cloud_bound_ms AS clock_bound_ms,
           last_v1, last_v1_reply, t_v2_after_reply, latest_known_reply
    FROM pairs
    JOIN attempts USING (run)
    JOIN timing USING (run)
    LEFT JOIN convergence USING (run, node)
    LEFT JOIN last_old USING (run, client, node)
    LEFT JOIN first_new USING (run, client, node)
    LEFT JOIN (SELECT run, node AS client, window_bound_ms AS client_bound_ms FROM clock_windows) USING (run, client)
    LEFT JOIN (SELECT run, window_bound_ms AS cloud_bound_ms FROM clock_windows WHERE node = 'cloud') USING (run)
)
SELECT run, variant, client, node, valid, t_apply, t_end, t_conv, t_v2, delay_ms, clock_bound_ms,
       CASE WHEN delay_ms + clock_bound_ms + 1 < 0 THEN 'before'
            WHEN delay_ms - clock_bound_ms > 0 THEN 'after'
            WHEN delay_ms IS NOT NULL AND clock_bound_ms IS NOT NULL THEN 'undecided'
       END AS switch_order,
       last_v1 IS NOT NULL AS has_v1, last_v1_reply, t_v2_after_reply,
       CASE WHEN t_v2 < latest_known_reply THEN true
            WHEN t_v2 IS NOT NULL AND last_v1_reply IS NOT NULL THEN false
       END AS overlapping_reply
FROM bounded;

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

CREATE OR REPLACE VIEW outages AS
WITH marked AS (
    SELECT run, client, seq, sent, outcome,
           count(*) FILTER (outcome = 'answer') OVER (PARTITION BY run, client ORDER BY seq) AS island
    FROM requests JOIN timing USING (run) JOIN attempts USING (run)
    WHERE sent BETWEEN steady_start AND t_end
)
SELECT run, variant, client, min(sent) AS t_first, max(sent) AS t_last,
       (epoch_ns(max(sent)) - epoch_ns(min(sent))) / 1e9 AS seconds, count(*) AS requests,
       count(*) FILTER (outcome = 'timeout') AS timeouts, count(*) FILTER (outcome = 'reset') AS resets,
       count(*) FILTER (outcome = 'refused') AS refused,
       (epoch_ns(min(sent)) - epoch_ns(t_apply)) / 1e9 AS after_apply_s,
       (epoch_ns(min(sent)) - epoch_ns(t_restored)) / 1e9 AS after_restore_s
FROM marked JOIN attempts USING (run) JOIN timing USING (run)
LEFT JOIN (SELECT run, node AS client, t_restored FROM cuts) USING (run, client)
WHERE outcome <> 'answer'
GROUP BY run, variant, client, island, t_apply, t_restored;

CREATE OR REPLACE VIEW stalls AS
WITH dials AS (
    SELECT run, node, logged, steady_start, t_end,
           lag(logged) OVER (PARTITION BY run, node ORDER BY logged, line) AS previous,
           lead(logged) OVER (PARTITION BY run, node ORDER BY logged, line) AS next
    FROM mesh JOIN timing USING (run) JOIN attempts USING (run)
    WHERE event IN ('local', 'tunnel') AND logged BETWEEN steady_start AND t_end
), gaps AS (
    SELECT run, node, logged AS t_from, coalesce(next, t_end) AS t_to, next IS NULL AS open, steady_start,
           CASE WHEN logged - previous > INTERVAL 5 SECOND THEN logged ELSE logged - INTERVAL 1 SECOND END AS t_failed
    FROM dials WHERE coalesce(next, t_end) - logged > INTERVAL 5 SECOND
), failures AS (
    SELECT run, node, logged, target || '/' || pod AS dial FROM mesh WHERE event = 'failed'
)
SELECT gaps.run, attempts.variant, gaps.node, gaps.t_from, gaps.t_to, gaps.open,
       (epoch_ns(gaps.t_to) - epoch_ns(gaps.t_from)) / 1e9 AS seconds,
       string_agg(failures.dial, ' ' ORDER BY failures.logged) AS failed_dials,
       (epoch_ns(gaps.t_from) - epoch_ns(cuts.t_restored)) / 1e9 AS after_restore_s
FROM gaps JOIN attempts USING (run) LEFT JOIN cuts USING (run, node)
LEFT JOIN failures
    ON failures.run = gaps.run AND failures.node = gaps.node
    AND failures.logged > gaps.t_failed AND failures.logged <= gaps.t_to
    AND failures.logged >= gaps.steady_start
GROUP BY gaps.run, attempts.variant, gaps.node, gaps.t_from, gaps.t_to, gaps.open, cuts.t_restored;
COMMIT;
