<p align="center">
  <img src="docs/images/logo.svg" alt="PostgreSQL + Patroni monitoring logo" width="160" height="160">
</p>

# PostgreSQL + Patroni monitoring | postgres_exporter

[![Grafana Dashboard PostgreSQL 18](https://img.shields.io/badge/Grafana-25814_PG18-orange?logo=grafana)](https://grafana.com/grafana/dashboards/25814/)
[![Grafana Dashboard PostgreSQL 19](https://img.shields.io/badge/Grafana-26211_PG19-orange?logo=grafana)](https://grafana.com/grafana/dashboards/26211/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

Published on Grafana.com in two editions with the same panels and queries:

* **[PostgreSQL 18 + Patroni — ID 25814](https://grafana.com/grafana/dashboards/25814/)**
* **[PostgreSQL 19 + Patroni — ID 26211](https://grafana.com/grafana/dashboards/26211/)**

[![Promo video preview, click to watch on YouTube](docs/video/preview.gif)](https://youtu.be/bSUgAkffSu4)

[Watch the full video on YouTube](https://youtu.be/bSUgAkffSu4) · [Play or download the 720p MP4](https://github.com/Axiumine/grafana-postgres-patroni/raw/main/docs/video/grafana-postgres-patroni-720p.mp4)

![Screenshots](screenshots/1.png)

[22 screenshots →](screenshots/)

A 137-panel Grafana dashboard for a Patroni-managed PostgreSQL cluster scraped by
[prometheus-community/postgres_exporter](https://github.com/prometheus-community/postgres_exporter)
v0.21.1, plus the field notes from getting there.

Every panel was verified against a live Prometheus before release: each query was executed,
its result inspected, and panels whose metric does not exist in postgres_exporter 0.21.1
were deleted rather than left to draw an empty graph. No panel here is aspirational.

# Requirements

| Component | Version | Notes |
|---|---|---|
| Grafana | 12.2+ | dashboard is in the `dashboard.grafana.app/v2` schema |
| Prometheus | 2.x / 3.x | any |
| postgres_exporter | 0.21.1 | verified on 0.20.1 and 0.21.1; one instance per node; 0.20.0 renamed `replication_slot` → `replication_slots` |
| PostgreSQL | 13+ | verified on 18.7 and 19.0 |
| Patroni | 2.1.0+ | for the Patroni Cluster row; the other 19 rows work without it |
| node_exporter | any | for the Host CPU / Memory row only |

# Install

## From Grafana.com (recommended)

1. Grafana → **Dashboards** → **New** → **Import**
2. Enter dashboard ID **`25814`** (PostgreSQL 18) or **`26211`** (PostgreSQL 19) and click **Load**
3. Select your Prometheus datasource → **Import**

Or import by URL: `https://grafana.com/grafana/dashboards/25814/`

## From this repo

Import `dashboards/postgresql-patroni.json` directly (Dashboards → New → Import → Upload JSON file).

Requires Grafana 12.2+ — the JSON uses the `dashboard.grafana.app/v2` resource schema
(`spec.elements` + `spec.layout`), not the classic `panels[]` model. On an older Grafana,
open it once and use **Export → Export as code → Model: Classic**; the grafana.com
catalogue only accepts the classic model.

## Dashboard variables

Set the four text variables at the top to match your label values:

| Variable | Default | What it is |
|---|---|---|
| `node_job` | `node_exporter` | job name of your node_exporter targets |
| `patroni_job` | `patroni` | job scraping Patroni's `:8008/metrics` |
| `patroni_scope` | `postgres_cluster` | the value of `scope:` in `patroni.yml` |
| `per_db_job` | `postgres_databases` | prefix of the `/probe` jobs, excluded from the main job picker |

The rest (`job`, `instance`, `database`, `tables_job`, `tables_instance`, `node`) populate
themselves from Prometheus.

# PostgreSQL 19

Dashboard **26211** is the PostgreSQL 19 edition; **25814** stays as the PostgreSQL 18 edition. Verified on a live Patroni cluster after an in-place `pg_upgrade` from 18.7 to 19.0, with
postgres_exporter 0.20.1 and again on 0.21.1: all collectors report success and all 201 panel queries
execute. No dashboard change was needed. 19 removed `pg_settings_escape_string_warning` and
replaced `pg_settings_io_workers` with `io_min_workers` / `io_max_workers`; no panel reads the
removed ones. Re-run the check on your own cluster with
[`tools/verify-queries.py`](tools/verify-queries.py). The upgrade procedure and what nearly
broke it are in [`docs/setup-and-troubleshooting.md`](docs/setup-and-troubleshooting.md) §7.

# Exporter setup

## 1. Monitoring role

Run [`examples/grant-monitoring-user.sql`](examples/grant-monitoring-user.sql) on the
Patroni **leader**; it replicates.

```sql
CREATE USER u_monitor WITH PASSWORD 'CHANGEME_monitor_password';
GRANT pg_monitor TO u_monitor;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
```

## 2. postgres_exporter

Copy [`examples/postgres_exporter.service`](examples/postgres_exporter.service) and
[`examples/postgres_exporter.yml`](examples/postgres_exporter.yml).

The single most common failure: **`/metrics` does not read the config file.** The
`auth_modules:` block in `postgres_exporter.yml` feeds only the multi-target `/probe`
endpoint. `/metrics` takes its DSN from `DATA_SOURCE_NAME` in the environment. Without it
the exporter starts, serves `/metrics`, answers scrapes, and reports `pg_up 0` forever —
with no error in its log.

Eleven collectors are off by default and are required by this dashboard:

```
--collector.buffercache_summary  --collector.database_wraparound
--collector.long_running_transactions  --collector.postmaster
--collector.process_idle  --collector.stat_activity_autovacuum
--collector.stat_checkpointer  --collector.stat_statements
--collector.stat_wal_receiver  --collector.statio_user_indexes
--collector.xlog_location
```

# Prometheus config

Full file: [`examples/prometheus.yml`](examples/prometheus.yml).

```yaml
  # 1. postgres_exporter /metrics — one target per PostgreSQL node.
  - job_name: 'PostgreSQL Servers'
    scrape_interval: 5s
    scrape_timeout: 4s
    static_configs:
      - targets: ['pg-node-1:9187', 'pg-node-2:9187', 'pg-node-3:9187']

  # 2. Patroni's own endpoint (Patroni >= 2.1.0). Source of every patroni_* metric.
  - job_name: 'patroni'
    scrape_interval: 5s
    scrape_timeout: 4s
    metrics_path: /metrics
    static_configs:
      - targets: ['pg-node-1:8008', 'pg-node-2:8008', 'pg-node-3:8008']

  # 3. Per-database table/index statistics through the multi-target /probe endpoint.
  - job_name: postgres_databases
    scrape_interval: 30s
    scrape_timeout: 20s
    metrics_path: /probe
    params:
      auth_module: [postgres]
    static_configs:
      - targets: ['127.0.0.1:5432/appdb_1', '127.0.0.1:5432/appdb_2']
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: database
      - target_label: __address__
        replacement: pg-node-1:9187
    metric_relabel_configs:
      - source_labels: [__name__]
        regex: 'pg_stat_user_tables_.*|pg_statio_user_tables_.*|pg_statio_user_indexes_.*'
        action: keep

  # 4. node_exporter, for the Host CPU / Memory row.
  - job_name: node_exporter
    static_configs:
      - targets: ['pg-node-1:9100', 'pg-node-2:9100', 'pg-node-3:9100']
```

The `/probe` job needs its `metric_relabel_configs` keep-list. `/probe` re-runs **every**
enabled collector per target, so ten database targets means ten copies of every
cluster-wide metric. On the reference cluster that was 25 306 samples per cycle, of which
93 % were duplicates, and it silently broke any query not pinned to a `job` label —
`sum(pg_locks_count)` counted every lock eleven times.

# What makes this different

Most PostgreSQL dashboards are written against a metric list that someone assumed. This one
was built the other way round: from `pg_scrape_collector_success` on a running exporter,
which reports exactly the 26 collectors that exist, and from the `/metrics` output itself.

* **Patroni cluster state is included and comes from Patroni, not the exporter.**
  `postgres_exporter` has no concept of a leader, a standby leader or a pending restart.
  Those seven panels read Patroni's own Prometheus endpoint on port 8008 (built in since
  Patroni 2.1.0), which most PostgreSQL dashboards never scrape.
* **Pending-restart nodes are surfaced.** `patroni_pending_restart` tells you a parameter
  change is staged but not live — the failure mode where a `shared_preload_libraries`
  edit silently does nothing until someone restarts the node.
* **Counters use `rate()` / `increase()`, never `delta()` or `deriv()`.** `delta()` on a
  counter does not compensate for resets, so it reports a large negative spike every time
  the exporter or Postgres restarts.
* **Every hit-ratio denominator is clamped.** `hit / (hit + read)` returns NaN on an idle
  database, which Grafana renders as "No data" and people read as "monitoring is broken".
* **A standby reports restartpoints, not checkpoints.** Both are shown, separately.
* **Per-table and per-index metrics are scoped correctly.** They exist only on the
  `/probe` job's target, so they use their own `$tables_job` / `$tables_instance`
  variables instead of the cluster-wide `$instance` — otherwise those 25 panels blank out
  the moment you select a standby.

# What's in it

137 panels in 20 rows. The first six are expanded on load; the rest are collapsed, so the
dashboard opens fast and you drill into what you need.

| Panels | Row |
|---|---|
| 7 | Patroni Cluster — members, leader, pending restart, cluster lock, paused, DCS failsafe, role over time |
| 15 | Instance Information & Settings |
| 5 | Critical Alerts — connection pool & performance |
| 6 | Connection Analysis & Idle Age |
| 6 | Checkpoints (including standby restartpoints) |
| 4 | WAL |
| 10 | Vacuum & Bloat Pressure |
| 2 | Vacuum Horizon Blockers |
| 4 | Query Performance |
| 3 | Recent Query Pressure, last 5m |
| 16 | Database Activity & I/O |
| 5 | Locks & Blocking |
| 6 | Replication |
| 13 | Table Statistics |
| 2 | Database Size & Growth |
| 5 | Index Performance & Unused Indexes |
| 2 | On-CPU Backend Pressure |
| 6 | Buffer Cache |
| 8 | Host CPU / Memory |
| 12 | Exporter Self-Monitoring |

## Panels that are empty on a healthy cluster

Some panels are supposed to be empty, and this is deliberate — they are the ones you want
to notice when they stop being empty:

* lock waits and blocked sessions,
* on-CPU backend counts,
* WAL receiver panels, which only populate on a standby,
* autovacuum-in-progress panels, when autovacuum is not currently running.

A panel that is empty because its metric does not exist is a bug. A panel that is empty
because nothing is wrong is a feature. This dashboard has none of the first kind.

# Field notes

[`docs/setup-and-troubleshooting.md`](docs/setup-and-troubleshooting.md) is the full log:
the `pg_up 0` root cause, the collector flags and the grants each one needs, enabling
`pg_stat_statements` across a Patroni cluster without triggering a failover, the Prometheus
scrape configuration, the `/probe` duplication problem and its fix, and what was changed in
the dashboard rebuild.

It is written as a record of real failures rather than as a manual, which makes it more
useful than it looks — most of it is things that are not in any documentation.

# A note on the examples

Every credential in this repository is a placeholder (`CHANGEME_*`). Every host name, IP
address and database name is a placeholder (`pg-node-1`, `10.0.0.x`, `appdb_1`). Replace
them; do not commit the real ones.

# License

Apache-2.0 — see [LICENSE](LICENSE).

## Attribution

This dashboard began as a rebuild of
[**PostgreSQL Monitoring Dashboard, grafana.com ID 24298**](https://grafana.com/grafana/dashboards/24298)
by **nbari**, which is built for a different exporter,
[nbari/pg_exporter](https://github.com/nbari/pg_exporter) (Rust, BSD-3-Clause).

Against prometheus-community/postgres_exporter 0.20.1, 136 of that dashboard's 180 metric
names do not exist and 111 of its 158 panels draw nothing — not a defect in the original,
just two exporters with different metric namespaces. The layout, the row structure and
several panel ideas are nbari's; the queries are not. If you run nbari's exporter, use
nbari's dashboard — it is the right one for that exporter, and it is better than this one
at monitoring what that exporter measures.

The upstream dashboard is BSD-3-Clause, which imposes no share-alike requirement, so this
derivative is distributed under Apache-2.0 with attribution preserved above.
