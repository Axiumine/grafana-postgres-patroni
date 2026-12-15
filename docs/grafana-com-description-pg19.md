**This is the PostgreSQL 19 edition.** For PostgreSQL 18 use [dashboard 25814](https://grafana.com/grafana/dashboards/25814/).

**[Watch the 1-minute video on YouTube](https://youtu.be/bSUgAkffSu4)**

A 137-panel Grafana dashboard for a Patroni-managed PostgreSQL cluster scraped by prometheus-community/postgres_exporter v0.21.1, plus the field notes from getting there.

Most PostgreSQL dashboards are written against a metric list that someone assumed. This one was built the other way round: from pg_scrape_collector_success on a running exporter, which reports exactly the 26 collectors that exist, and from the /metrics output itself.

## Requirements

| Component | Version | Notes |
|---|---|---|
| Grafana | 12.2+ | dashboard is in the `dashboard.grafana.app/v2` schema, see below |
| Prometheus | 2.x / 3.x | any |
| postgres_exporter | 0.21.1 | verified on 0.20.1 and 0.21.1; one instance per node; 0.20.0 renamed `replication_slot` → `replication_slots` |
| PostgreSQL | 13+ | verified on 19.0. For PostgreSQL 18 use [dashboard 25814](https://grafana.com/grafana/dashboards/25814/) |
| Patroni | 2.1.0+ | for the Patroni Cluster row; the other 19 rows work without it |
| node_exporter | any | for the Host CPU / Memory row only |

## What's in it

137 panels in 20 rows. The first six are expanded on load; the rest are collapsed, so the
dashboard opens fast and you drill into what you need.

| Panels | Row |
|---|---|
| 7 | Patroni Cluster, members, leader, pending restart, cluster lock, paused, DCS failsafe, role over time |
| 15 | Instance Information & Settings |
| 5 | Critical Alerts, connection pool & performance |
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

Some panels are supposed to be empty, and this is deliberate, they are the ones you want to notice when they stop being empty:

* lock waits and blocked sessions,
* on-CPU backend counts,
* WAL receiver panels, which only populate on a standby,
* autovacuum-in-progress panels, when autovacuum is not currently running.

A panel that is empty because its metric does not exist is a bug. A panel that is empty because nothing is wrong is a feature. This dashboard has none of the first kind.

## PostgreSQL 19

Same panels and queries as the [PostgreSQL 18 edition (dashboard 25814)](https://grafana.com/grafana/dashboards/25814/), verified on a live Patroni cluster after an in-place `pg_upgrade` from 18.7 to 19.0, with postgres_exporter 0.20.1 and again on 0.21.1: all collectors report success and all 201 panel queries execute without error. PostgreSQL 19 removed the `escape_string_warning` setting and replaced `io_workers` with `io_min_workers` / `io_max_workers`; no panel reads either of the removed ones.

## Prometheus

Four scrape jobs. Add them under `scrape_configs:` in `/etc/prometheus/prometheus.yml`. The full file is in the GitHub repository, in `examples/prometheus.yml`.

**1. postgres_exporter `/metrics`, one target per PostgreSQL node.** A 5 s interval is safe here: `/metrics` for a single DSN completes in about 50-150 ms.

```yaml
- job_name: 'PostgreSQL Servers'
  scrape_interval: 5s
  scrape_timeout: 4s
  static_configs:
    - targets: ['pg-node-1:9187', 'pg-node-2:9187', 'pg-node-3:9187']
```

**2. Patroni's built-in Prometheus endpoint (Patroni 2.1.0 or newer), port 8008.** Every `patroni_*` metric in the dashboard comes from here. postgres_exporter does not expose cluster role, leader or pending-restart state.

```yaml
- job_name: 'patroni'
  scrape_interval: 5s
  scrape_timeout: 4s
  metrics_path: /metrics
  static_configs:
    - targets: ['pg-node-1:8008', 'pg-node-2:8008', 'pg-node-3:8008']
```

**3. Per-database table and index statistics through the multi-target `/probe` endpoint.** Only three metric families are per-database. Everything else `/probe` returns duplicates what job 1 already scraped, and `metric_relabel_configs` drops it.

```yaml
- job_name: postgres_databases
  scrape_interval: 30s
  scrape_timeout: 20s
  metrics_path: /probe
  params:
    auth_module: [postgres]
  static_configs:
    - targets: ['127.0.0.1:5432/appdb_1', '127.0.0.1:5432/appdb_2', '127.0.0.1:5432/appdb_3']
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
```

**4. node_exporter, for the Host CPU / Memory row.**

```yaml
- job_name: node_exporter
  static_configs:
    - targets: ['pg-node-1:9100', 'pg-node-2:9100', 'pg-node-3:9100']
```

## Credits

This dashboard began as a rebuild of
[**PostgreSQL Monitoring Dashboard, grafana.com ID 24298**](https://grafana.com/grafana/dashboards/24298)
by **nbari**, which is built for a different exporter,
[nbari/pg_exporter](https://github.com/nbari/pg_exporter) (Rust, BSD-3-Clause).

Against prometheus-community/postgres_exporter 0.20.1, 136 of that dashboard's 180 metric names do not exist and 111 of its 158 panels draw nothing, not a defect in the original, just two exporters with different metric namespaces. The layout, the row structure and several panel ideas are nbari's; the queries are not. If you run nbari's exporter, use nbari's dashboard, it is the right one for that exporter, and it is better than this one at monitoring what that exporter measures.

## License

Apache-2.0. 

## More

More at [https://github.com/Axiumine/grafana-postgres-patroni](https://github.com/Axiumine/grafana-postgres-patroni)