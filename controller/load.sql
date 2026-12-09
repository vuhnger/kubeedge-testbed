CREATE OR REPLACE TEMP MACRO read_collector(files) AS TABLE
SELECT * FROM read_json(files, format = 'newline_delimited', columns = {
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

CREATE TABLE IF NOT EXISTS collector AS FROM read_collector(getvariable('collector_files')) LIMIT 0;

BEGIN;
DELETE FROM collector WHERE run = getvariable('run');
INSERT INTO collector FROM read_collector(getvariable('collector_files'));
COMMIT;

SELECT node, count(*) AS records, min(ts) AS first, max(ts) AS last
FROM collector
WHERE run = getvariable('run')
GROUP BY node
ORDER BY node;
