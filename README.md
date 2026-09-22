# PostgreSQL + Patroni monitoring — postgres_exporter 0.20.1

A 137-panel Grafana dashboard for a Patroni-managed PostgreSQL cluster scraped by
[prometheus-community/postgres_exporter](https://github.com/prometheus-community/postgres_exporter)
v0.20.1, plus the field notes from getting there.

Every panel in this dashboard was verified against a live Prometheus before release: each
query was executed, its result inspected, and panels whose metric does not exist in
postgres_exporter 0.20.1 were deleted rather than left to draw an empty graph. No panel
here is aspirational.

<!-- Add a screenshot before publishing: save it as screenshots/dashboard-overview.png
     and replace this comment with:  ![dashboard overview](screenshots/dashboard-overview.png)
     grafana.com's listing wants one too. -->

## What makes this different

Most PostgreSQL dashboards are written against a metric list that someone assumed. This one
was built the other way round: from `pg_scrape_collector_success` on a running exporter,
which reports exactly the 26 collectors that exist, and from the `/metrics` output itself.

Concretely, that means:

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

## Requirements

| Component | Version | Notes |
|---|---|---|
| Grafana | 12.2+ | dashboard is in the `dashboard.grafana.app/v2` schema — see below |
| Prometheus | 2.x / 3.x | any |
| postgres_exporter | 0.20.1 | one instance per node; 0.20.0 renamed `replication_slot` → `replication_slots` |
| PostgreSQL | 13+ | developed against 18.6 |
| Patroni | 2.1.0+ | for the Patroni Cluster row; the other 19 rows work without it |
| node_exporter | any | for the Host CPU / Memory row only |

> **Schema note.** `dashboards/postgresql-patroni.json` uses Grafana's newer
> `dashboard.grafana.app/v2` resource schema (`spec.elements` + `spec.layout`), not the
> classic `panels[]` model. It imports into a recent Grafana as-is. If your Grafana is
> older, or you want to publish a copy to grafana.com, open it once in Grafana and use
> **Export → Export as code → Model: Classic** — the community dashboard catalogue only
> accepts the classic model.

## Install

### 1. Create the monitoring role

See [`examples/grant-monitoring-user.sql`](examples/grant-monitoring-user.sql). Run it on
the Patroni **leader**; it replicates.

### 2. Configure the exporter

Copy [`examples/postgres_exporter.service`](examples/postgres_exporter.service) and
[`examples/postgres_exporter.yml`](examples/postgres_exporter.yml).

The single most common failure: **`/metrics` does not read the config file.** The
`auth_modules:` block in `postgres_exporter.yml` feeds only the multi-target `/probe`
endpoint. `/metrics` takes its DSN from `DATA_SOURCE_NAME` in the environment. Without it
the exporter starts, serves `/metrics`, answers scrapes, and reports `pg_up 0` forever —
with no error in its log.

Eleven collectors are off by default and are required by this dashboard:
`buffercache_summary`, `database_wraparound`, `long_running_transactions`, `postmaster`,
`process_idle`, `stat_activity_autovacuum`, `stat_checkpointer`, `stat_statements`,
`stat_wal_receiver`, `statio_user_indexes`, `xlog_location`.

### 3. Configure Prometheus

See [`examples/prometheus.yml`](examples/prometheus.yml). Three jobs matter:

* the exporter job (default name `PostgreSQL Servers`),
* a `patroni` job against port 8008,
* a `postgres_databases` job using `/probe`, one target per database, for the per-table
  and per-index metrics.

The `/probe` job needs its `metric_relabel_configs` keep-list. `/probe` re-runs **every**
enabled collector per target, so ten database targets means ten copies of every
cluster-wide metric. On the reference cluster that was 25 306 samples per cycle, of which
93 % were duplicates, and it silently broke any query not pinned to a `job` label —
`sum(pg_locks_count)` counted every lock eleven times.

### 4. Import the dashboard

Grafana → Dashboards → New → Import → upload `dashboards/postgresql-patroni.json`.

Then set the four text variables at the top of the dashboard to match your label values:

| Variable | Default | What it is |
|---|---|---|
| `node_job` | `node_exporter` | job name of your node_exporter targets |
| `patroni_job` | `patroni` | job scraping Patroni's `:8008/metrics` |
| `patroni_scope` | `postgres_cluster` | the value of `scope:` in `patroni.yml` |
| `per_db_job` | `postgres_databases` | prefix of the `/probe` jobs, excluded from the main job picker |

The remaining variables (`job`, `instance`, `database`, `tables_job`, `tables_instance`,
`node`) populate themselves from Prometheus.

## What's in it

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

### Panels that are empty on a healthy cluster

Some panels are supposed to be empty, and this is deliberate — they are the ones you want
to notice when they stop being empty:

* lock waits and blocked sessions,
* on-CPU backend counts,
* WAL receiver panels, which only populate on a standby,
* autovacuum-in-progress panels, when autovacuum is not currently running.

A panel that is empty because its metric does not exist is a bug. A panel that is empty
because nothing is wrong is a feature. This dashboard has none of the first kind.

## Field notes

[`docs/setup-and-troubleshooting.md`](docs/setup-and-troubleshooting.md) is the full log:
the `pg_up 0` root cause, the collector flags and the grants each one needs, enabling
`pg_stat_statements` across a Patroni cluster without triggering a failover, the Prometheus
scrape configuration, the `/probe` duplication problem and its fix, and what was changed in
the dashboard rebuild.

It is written as a record of real failures rather than as a manual, which makes it more
useful than it looks — most of it is things that are not in any documentation.

## Credits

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

## License

Apache-2.0. See [LICENSE](LICENSE).

The upstream dashboard is BSD-3-Clause via nbari/pg_exporter, which imposes no
share-alike requirement, so this derivative is distributed under Apache-2.0 with
attribution preserved above.

## A note on the examples

Every credential in this repository is a placeholder (`CHANGEME_*`). Every host name, IP
address and database name is a placeholder (`pg-node-1`, `10.0.0.x`, `appdb_1`). Replace
them; do not commit the real ones.
