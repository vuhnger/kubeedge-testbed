CREATE OR REPLACE TEMP TABLE verified AS
SELECT * FROM read_json(getvariable('collector_files'), format = 'newline_delimited', columns = {
	run: 'VARCHAR',
	node: 'VARCHAR',
	seq: 'BIGINT',
	ts: 'TIMESTAMP_MS',
	mono_ms: 'BIGINT',
	cpu: 'STRUCT(cores INTEGER, clk_tck INTEGER, "user" BIGINT, nice BIGINT, system BIGINT, idle BIGINT, iowait BIGINT, irq BIGINT, softirq BIGINT, steal BIGINT)',
	mem: 'STRUCT(total_kb BIGINT, avail_kb BIGINT)',
	proc: 'STRUCT(name VARCHAR, pid INTEGER, "start" BIGINT, utime BIGINT, stime BIGINT, rss_kb BIGINT)[]',
	oom_kill: 'BIGINT',
	disk: 'STRUCT(dev VARCHAR, sect_r BIGINT, sect_w BIGINT)',
	fs: 'STRUCT(root STRUCT(total_b BIGINT, free_b BIGINT), logs STRUCT(total_b BIGINT, free_b BIGINT), tmp STRUCT(total_b BIGINT, free_b BIGINT))',
	self: 'STRUCT(utime BIGINT, stime BIGINT, rss_kb BIGINT)'
});

SELECT error('invalid collector sample')
WHERE NOT EXISTS (FROM verified)
   OR EXISTS (
	SELECT 1 FROM verified
	WHERE run IS DISTINCT FROM getvariable('run')
	   OR node IS NULL OR seq IS NULL OR ts IS NULL OR mono_ms IS NULL
   );

BEGIN;
CREATE TABLE IF NOT EXISTS collector AS FROM verified LIMIT 0;

CREATE OR REPLACE TEMP TABLE changed_keys AS
WITH stored AS (
	SELECT * FROM collector WHERE run = getvariable('run')
), differences AS (
	(FROM verified EXCEPT ALL FROM stored)
	UNION ALL
	(FROM stored EXCEPT ALL FROM verified)
)
SELECT DISTINCT run, node, seq FROM differences;

DELETE FROM collector AS stored
USING changed_keys AS changed
WHERE stored.run = getvariable('run')
  AND stored.run = changed.run
  AND stored.node IS NOT DISTINCT FROM changed.node
  AND stored.seq IS NOT DISTINCT FROM changed.seq;

INSERT INTO collector
SELECT verified.* FROM verified
SEMI JOIN changed_keys AS changed
  ON verified.run = changed.run
 AND verified.node IS NOT DISTINCT FROM changed.node
 AND verified.seq IS NOT DISTINCT FROM changed.seq;
COMMIT;
