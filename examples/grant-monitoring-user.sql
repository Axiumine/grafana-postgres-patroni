-- Run as a superuser on the Patroni LEADER only; it replicates to the standbys.

CREATE USER u_monitor WITH PASSWORD 'CHANGEME_monitor_password';
GRANT pg_monitor TO u_monitor;

-- pg_stat_statements needs the extension in every database you want query stats for.
-- shared_preload_libraries = 'pg_stat_statements' must already be set cluster-wide
-- (via patronictl edit-config, followed by a rolling restart).
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- Per-table / per-index statistics are collected per database through the /probe
-- endpoint. u_monitor needs CONNECT on each database you intend to probe:
--   GRANT CONNECT ON DATABASE appdb_1 TO u_monitor;
-- Repeat for every database listed as a /probe target in prometheus.yml.

-- Verify (expect 't' for every database you granted):
--   SELECT datname, has_database_privilege('u_monitor', datname, 'CONNECT')
--   FROM pg_database WHERE datallowconn ORDER BY 1;
