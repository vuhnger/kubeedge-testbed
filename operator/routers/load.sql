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
	fs: 'STRUCT(root STRUCT(total_b BIGINT, free_b BIGINT), logs STRUCT(total_b BIGINT, free_b BIGINT))',
	self: 'STRUCT(utime BIGINT, stime BIGINT, rss_kb BIGINT)'
});

BEGIN;
CREATE TABLE IF NOT EXISTS collector AS FROM verified LIMIT 0;

SET VARIABLE changed = (
	SELECT EXISTS (
		WITH stored AS (FROM collector WHERE run = getvariable('run'))
		(FROM verified EXCEPT ALL FROM stored)
		UNION ALL
		(FROM stored EXCEPT ALL FROM verified)
	)
);

DELETE FROM collector WHERE run = getvariable('run') AND getvariable('changed');
INSERT INTO collector FROM verified WHERE getvariable('changed');
COMMIT;
