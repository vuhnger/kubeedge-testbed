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
COMMIT;
