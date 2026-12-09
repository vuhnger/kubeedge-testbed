CREATE TABLE starts (host TEXT, time_s INTEGER, hostname TEXT, address TEXT, service TEXT, end_time_s INTEGER);
CREATE TABLE link (host TEXT, time_s INTEGER, uptime_s REAL, peer TEXT, rtt_ms REAL);
CREATE TABLE node (host TEXT, time_s INTEGER, uptime_s REAL, user INTEGER, nice INTEGER, system INTEGER, idle INTEGER, iowait INTEGER, irq INTEGER, softirq INTEGER, steal INTEGER, mem_total_kb INTEGER, mem_available_kb INTEGER, mem_free_kb INTEGER, buffers_kb INTEGER, cached_kb INTEGER, shmem_kb INTEGER, anon_pages_kb INTEGER, slab_reclaimable_kb INTEGER, slab_unreclaimable_kb INTEGER, kernel_stack_kb INTEGER, page_tables_kb INTEGER);
CREATE TABLE process (host TEXT, time_s INTEGER, uptime_s REAL, process TEXT, pid INTEGER, utime INTEGER, stime INTEGER, rss_kb INTEGER);
CREATE TABLE service (host TEXT, time_s INTEGER, uptime_s REAL, http_code INTEGER, time_total_s REAL, version TEXT, node TEXT, web_pid INTEGER, edgecore_pid INTEGER, edgecore_log_bytes INTEGER);
CREATE TABLE wifi (host TEXT, time_s INTEGER, uptime_s REAL, signal_dbm INTEGER, rx_bitrate_mbit REAL, tx_bytes INTEGER, rx_bytes INTEGER, tx_packets INTEGER, rx_packets INTEGER, tx_duration_us INTEGER, rx_duration_us INTEGER, beacon_loss INTEGER, rx_drop_misc INTEGER, connected_time_s INTEGER);

CREATE VIEW footprint AS
SELECT
	host,
	time_s,
	process,
	pid,
	(utime + stime - LAG(utime + stime) OVER sample) / (uptime_s - LAG(uptime_s) OVER sample) AS cpu_percent,
	rss_kb / 1024.0 AS rss_mib
FROM process
WINDOW sample AS (PARTITION BY host, pid ORDER BY time_s);
