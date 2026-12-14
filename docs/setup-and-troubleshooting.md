# Field notes — making postgres_exporter actually report

These are the working notes from bringing a 3-node PostgreSQL 18.6 / Patroni 4.1.0 cluster
from *"every panel is empty"* to a fully populated dashboard. Every claim here was checked
against postgres_exporter **v0.20.1** source and against a live Prometheus, not against
documentation.

Read it as a log of real failures and their fixes, not as a polished manual. If you are
setting up `postgres_exporter` for the first time, §1 and §2 are the parts you want.

> Host names, IP addresses and database names have been replaced with placeholders
> (`pg-node-1`, `10.0.0.x`, `appdb_1`). Every password in this document is a placeholder —
> `CHANGEME_*` — not a real credential.

## Root cause

`pg_up == 0` on `pg-node-1:9187`, `pg-node-2:9187`, `pg-node-3:9187`. The exporter is running and is being
scraped, but it has **no data source**, so it never connects to PostgreSQL. `/metrics`
therefore only contains `go_*`, `process_*`, `promhttp_*` and `pg_exporter_*` — which is
exactly why the only panels that ever drew a line were the three built on `process_*`
(they were measuring the exporter process itself, not the database).

The `auth_modules:` block in `/etc/postgres_exporter/postgres_exporter.yml` does **not**
configure `/metrics`. In `cmd/postgres_exporter/main.go` the config file is only passed to
the multi-target `/probe` handler; `/metrics` takes its DSN from `exporter.GetDataSources()`
(`exporter/datasource.go:122`), which reads the environment:

```
DATA_SOURCE_NAME                      (preferred, comma-separated for multiple targets)
DATA_SOURCE_URI + DATA_SOURCE_USER + DATA_SOURCE_PASS
DATA_SOURCE_URI_FILE / DATA_SOURCE_USER_FILE / DATA_SOURCE_PASS_FILE
```

None of these is set, so the exporter starts with zero data sources.

## 1. Give the exporter a DSN  (run on pg-node-1, pg-node-2 and pg-node-3)

```bash
sudo install -o prometheus -g prometheus -m 0600 /dev/null \
    /etc/postgres_exporter/postgres_exporter.env

sudo tee /etc/postgres_exporter/postgres_exporter.env >/dev/null <<'EOF'
DATA_SOURCE_NAME="postgresql://u_monitor:CHANGEME_monitor_password@127.0.0.1:5432/postgres?sslmode=disable"
EOF

sudo chown prometheus:prometheus /etc/postgres_exporter/postgres_exporter.env
sudo chmod 0600 /etc/postgres_exporter/postgres_exporter.env
```

Point the DSN at `127.0.0.1:5432` (the local PostgreSQL), **not** at pgBouncer and not at
the DDNS name — each exporter must report the node it runs on, otherwise all three
exporters describe the leader and the replica panels go blank on failover.

## 2. Update the systemd unit  (on pg-node-1, pg-node-2 and pg-node-3)

v0.20.1 registers **26 collectors**: 15 on by default, 11 off. Only the 11 that are off
need a flag — the other 15 are already running and repeating them adds nothing.

`/etc/systemd/system/postgres_exporter.service`

```ini
[Service]
User=prometheus
Group=prometheus
EnvironmentFile=/etc/postgres_exporter/postgres_exporter.env
ExecStart=/usr/local/bin/postgres_exporter \
  --collector.buffercache_summary \
  --collector.database_wraparound \
  --collector.long_running_transactions \
  --collector.postmaster \
  --collector.process_idle \
  --collector.stat_activity_autovacuum \
  --collector.stat_checkpointer \
  --collector.stat_statements \
  --collector.stat_wal_receiver \
  --collector.statio_user_indexes \
  --collector.xlog_location \
  --collection-timeout=3s \
  --log.level=info \
  --web.listen-address=:9187 \
  --web.telemetry-path=/metrics \
  --config.file=/etc/postgres_exporter/postgres_exporter.yml
```

Those 11 are the whole `defaultDisabled` set. Everything else is already collecting.

The 15 already on, for reference — do **not** pass them: `database`, `locks`,
`replication`, `replication_slots`, `roles`, `settings`, `stat_activity`, `stat_archiver`,
`stat_bgwriter`, `stat_database`, `stat_progress_vacuum`, `stat_replication`,
`stat_user_tables`, `statio_user_tables`, `wal`.

To switch one of those **off**, use the negative form — that is the only reason to name a
default-enabled collector on the command line:

```
--no-collector.stat_user_tables
```

### 2a. The 11 collectors that were off

| flag | metrics | prerequisite |
|---|---|---|
| `buffercache_summary` | `pg_buffercache_summary_*` — used/unused/dirty/pinned shared buffers | `CREATE EXTENSION pg_buffercache` (v1.6 is available on disk, not installed) |
| `database_wraparound` | `pg_database_wraparound_*` — xid/multixid age per database | none |
| `long_running_transactions` | `pg_long_running_transactions_*` — count and oldest age | none |
| `postmaster` | `pg_postmaster_start_time_seconds` | none — feeds the **Start Time** tile |
| `process_idle` | `pg_process_idle_seconds_*` — idle-backend histogram by application | none |
| `stat_activity_autovacuum` | `pg_stat_activity_autovacuum_timestamp_seconds` | none |
| `stat_checkpointer` | `pg_stat_checkpointer_*` | PG17+ — feeds **Checkpoint Stats** and half of **Buffers** |
| `stat_statements` | `pg_stat_statements_*` — calls, seconds, rows per queryid | §3 |
| `stat_wal_receiver` | `pg_stat_wal_receiver_*` | replicas only; silent on the leader, not an error |
| `statio_user_indexes` | `pg_statio_user_indexes_*` — per-index block I/O | per-database, see §5 |
| `xlog_location` | `pg_xlog_location_bytes` | none |

Other flags in the list:

* `EnvironmentFile=` — supplies `DATA_SOURCE_NAME` from §1.
* `--collection-timeout=3s` — default is `1m`, which is longer than any sane
  `scrape_timeout`; Prometheus would give up first and you would get a gap with no error in
  the exporter log. Keep it under the job's `scrape_timeout` (4 s in §4b) so the exporter
  is the one that reports the failure. The slowest collector measured across the three
  nodes is 62 ms, so 3 s is ~48x headroom.
* `--log.level=info` — raise it from `warn` while you switch 11 collectors on. A collector
  that cannot run (missing extension, missing privilege) logs at info/error and is skipped;
  the scrape still succeeds, so a silent gap in Grafana is the only other symptom. Drop back
  to `warn` once the metrics are flowing.
* `--config.file` — keep it. It configures nothing on `/metrics`, but §5 uses the `/probe`
  endpoint, which is its only consumer.

### 2b. Grants and extensions these need

Only `buffercache_summary` and `stat_statements` have a prerequisite. `u_monitor` is
already a member of `pg_monitor`, which carries `pg_read_all_stats`, so no stats grant is
needed — but on this cluster the `public` schema is locked down, which breaks both. See
2b-2.

**Run every statement below on pg-node-1 — the Patroni leader (`pg-node-1`) — as the
superuser `postgres`.** `CREATE EXTENSION`, `GRANT` and `ALTER ROLE … SET` are all
WAL-logged catalog changes, so streaming replication copies them to pg-node-2 and pg-node-3 by itself.
None of them can run on a standby; standbys are read-only.

Extension availability was checked on all three nodes — `pg_buffercache 1.6`,
`pg_stat_statements 1.12` and `timescaledb 2.30.1` are present everywhere, so nothing will
fail to load after a restart.

#### 2b-1. pg_buffercache

No restart, no `shared_preload_libraries` entry — an ordinary extension.

```bash
sudo -u postgres psql -d postgres -c 'CREATE EXTENSION IF NOT EXISTS pg_buffercache;'
sudo -u postgres psql -d postgres -c '\dx pg_buffercache'
```

The collector calls `pg_buffercache_summary()` and is gated on PostgreSQL >= 16
(`collector/pg_buffercache_summary.go:96`); 18.6 passes.

#### 2b-2. The trap: USAGE on schema `public` is revoked

After creating the extension, this still fails:

```
$ psql -h 127.0.0.1 -U u_monitor -d postgres -c 'SELECT * FROM pg_buffercache_summary();'
ERROR:  function pg_buffercache_summary() does not exist
```

That message is misleading. The function exists and `u_monitor` already has `EXECUTE` on
it — PostgreSQL **silently skips schemas you lack `USAGE` on** during name resolution and
then reports the name as non-existent. Qualifying the call exposes the real cause:

```
$ psql ... -c 'SELECT * FROM public.pg_buffercache_summary();'
ERROR:  permission denied for schema public
```

Diagnose it directly:

```sql
SELECT nspacl FROM pg_namespace WHERE nspname = 'public';
-- {pg_database_owner=UC/pg_database_owner}     <- no U for PUBLIC
SELECT has_schema_privilege('u_monitor', 'public', 'USAGE');
-- f
```

Fix, once, on pg-node-1:

```bash
sudo -u postgres psql -d postgres -c 'GRANT USAGE ON SCHEMA public TO pg_monitor;'
```

Grant it to the `pg_monitor` **role**, not to `u_monitor` — any future monitoring role
inherits it. (`pg_stat_statements` is an *extension*, not a role; there is no second grant
to run for it. This one grant covers every extension that lands in `public`.)

Schema `USAGE` only permits name lookup. Reading a table still requires `SELECT` on that
table, and `pg_monitor` does not grant that, so this is not a data-exposure change.

Verify:

```bash
PGPASSWORD='CHANGEME_monitor_password' psql -h 127.0.0.1 -U u_monitor -d postgres \
  -c 'SELECT * FROM pg_buffercache_summary();'
```

```
 buffers_used | buffers_unused | buffers_dirty | buffers_pinned | usagecount_avg
--------------+----------------+---------------+----------------+----------------
         2314 |         502518 |             1 |              0 |           3.54
```

Schema ACLs are **per database**. Measured on pg-node-1:

| database | u_monitor has USAGE on `public` |
|---|---|
| `postgres` | **no** — the DSN database, needs the grant |
| `appdb_2` | **no** — needs it too if you add the §5 `/probe` job |
| `appdb_6` | yes |
| `appdb_1` | yes |
| `appdb_4` | yes |
| `appdb_7` | yes |

#### 2b-3. Alternative: keep the extensions out of `public`

Only if you would rather not grant anything on `public`. `pg_buffercache` is relocatable
(`pg_extension.extrelocatable = t`), so it can be moved after the fact. Same host, same
user — pg-node-1, as `postgres` — and repeated in every database the exporter connects to,
because schemas and extensions are per-database:

```bash
sudo -u postgres psql -d postgres <<'SQL'
CREATE SCHEMA IF NOT EXISTS monitoring;
GRANT USAGE ON SCHEMA monitoring TO pg_monitor;
ALTER EXTENSION pg_buffercache SET SCHEMA monitoring;
ALTER ROLE u_monitor IN DATABASE postgres SET search_path = monitoring, public, pg_catalog;
SQL
```

`IN DATABASE postgres` matters: without it, `ALTER ROLE … SET` applies to that role in
**every** database on the cluster.

`search_path` is read when a connection is opened, so
`sudo systemctl restart postgres_exporter` afterwards — the exporter's existing
connections keep the old one. And `pg_stat_statements` is not relocatable the same way, so
it would need `CREATE EXTENSION pg_stat_statements SCHEMA monitoring;` at creation time
rather than a later move.

This is an either/or with 2b-2. Doing both is harmless but pointless.

#### 2b-4. pg_stat_statements — restart first, then create

This one is loaded from shared memory, so **`CREATE EXTENSION` itself fails until
`shared_preload_libraries` has been applied by a full restart.** Running anything against
it beforehand gives:

```
ERROR:  pg_stat_statements must be loaded via "shared_preload_libraries"
```

That is not a wrong command, it is the wrong moment. Order is: §3c rolling restart →
`CREATE EXTENSION` → query.

```bash
# 1. finish §3c first, then confirm the running value on every node:
for h in pg-node-1 pg-node-2 pg-node-3; do
  PGPASSWORD='CHANGEME_monitor_password' psql -h $h -U u_monitor -d postgres -X -t -A \
    -c "SELECT setting, pending_restart FROM pg_settings
        WHERE name='shared_preload_libraries';"
done
# expect: timescaledb,pg_stat_statements | f     on all three

# 2. then, on pg-node-1 only
sudo -u postgres psql -d postgres -c 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements;'
sudo -u postgres psql -d postgres -c '\dx pg_stat_statements'

# 3. then the read test
PGPASSWORD='CHANGEME_monitor_password' psql -h 127.0.0.1 -U u_monitor -d postgres -X -t -A \
  -c 'SELECT count(*) FROM pg_stat_statements;'
```

The `GRANT USAGE ON SCHEMA public TO pg_monitor` from 2b-2 already covers the view this
creates.

### 2c. Apply and check

```bash
sudo systemctl daemon-reload
sudo systemctl restart postgres_exporter

curl -s localhost:9187/metrics | grep '^pg_up'                    # expect 1
curl -s localhost:9187/metrics | grep -c '^pg_'                   # expect several hundred
curl -s localhost:9187/metrics | grep -c '^pg_exporter_.*error'   # investigate anything > 0
journalctl -u postgres_exporter -n 50 --no-pager                  # collector errors land here
```

Per-collector health is exposed by the new collector path as
`pg_scrape_collector_success{collector="..."}` and
`pg_scrape_collector_duration_seconds{collector="..."}` (`collector/collector.go:47-58`).
After a few minutes, anything still failing shows up as:

```
pg_scrape_collector_success == 0
```

## 3. pg_stat_statements  (on the cluster, via Patroni)

### 3a. Cluster identity — this is what the failed restarts tripped on

Read live from `http://pg-node-1:8008/cluster` and `http://pg-node-1:8008/metrics`:

| Patroni member | host | IP | role right now |
|---|---|---|---|
| `pg-node-1` | pg-node-1 | 10.0.0.11 | leader |
| `pg-node-2` | pg-node-2 | 10.0.0.12 | replica (async) |
| `pg-node-3` | pg-node-3 | 10.0.0.13 | sync_standby |

The scope is **`postgres_cluster`**, and the members are named **`pg-node-1/2/3`**, not
`pg-node-1/pg-node-2/pg-node-3`. `patronictl restart` takes the scope as its first argument and *member*
names after it, so `restart patroni-cluster pg-node-2` looks up a scope that does not exist,
finds no members, and prints:

```
+ Cluster: patroni-cluster (uninitialized) ...
Error: No any among provided members
```

`edit-config` succeeded in the same shell because it reads the scope from
`/etc/patroni/patroni.yml` rather than from the command line.

### 3b. The config change already landed

No need to re-run `edit-config`. The DCS now holds:

```yaml
synchronous_mode: true
synchronous_node_count: 1
postgresql:
  parameters:
    synchronous_commit: remote_apply
    shared_preload_libraries: timescaledb,pg_stat_statements
```

and all three members report `pending_restart: true` with
`pending_restart_reason: shared_preload_libraries: timescaledb -> timescaledb,pg_stat_statements`.
On pg-node-1, `pg_settings.pending_restart` for `shared_preload_libraries` is `t` while the
running value is still `timescaledb`.

Worth knowing before you restart: pg-node-2 and pg-node-3 are running with `shared_preload_libraries`
**empty** — only pg-node-1 ever had `timescaledb` loaded. The restart is the first time the
standbys will load it, so it is the first time a missing library could stop them from
starting. Checked: `timescaledb 2.30.1`, `pg_stat_statements 1.12` and `pg_buffercache 1.6`
are all present in `pg_available_extensions` on all three nodes, so this is safe. `shared_preload_libraries` needs a full restart; a
reload will not pick it up. Keeping `timescaledb` first in the list is correct.

### 3c. Rolling restart — order matters

The cluster runs `synchronous_mode: true` with `synchronous_node_count: 1` and
`synchronous_commit: remote_apply`, so exactly one standby is synchronous at any time and
commits on the leader wait for it. Restart in this order:

```bash
PCTL="/opt/patroni/venv/bin/patronictl -c /etc/patroni/patroni.yml"

# 1. async replica — no impact on writes
$PCTL restart postgres_cluster pg-node-2 --force
$PCTL list postgres_cluster          # wait until pg-node-2 is 'streaming' again

# 2. sync standby — Patroni first hands the sync role to pg-node-2
$PCTL restart postgres_cluster pg-node-3 --force
$PCTL list postgres_cluster

# 3. leader, last
$PCTL restart postgres_cluster pg-node-1 --force
```

Two things worth knowing before you run step 2 and step 3:

* **Step 2** takes down the current synchronous standby. Patroni promotes `pg-node-2`
  to synchronous first, but with `remote_apply` commits on the leader can block for up to
  `loop_wait` (10 s) during that handover. Do not start step 2 until `pg-node-2` is back
  to `streaming`, or you will have no healthy standby to hand the sync role to.
* **Step 3 does not cause a failover.** `patronictl restart` on the leader restarts
  PostgreSQL in place and Patroni keeps holding the leader lock, as long as the node comes
  back within `master_start_timeout`. Writes are simply unavailable for the few seconds the
  restart takes. (An earlier version of this document claimed it triggers a failover — it
  does not. `patronictl switchover` is what moves the leader role.)

Verify all three cleared the flag:

```bash
$PCTL list postgres_cluster          # 'Pending restart' column must be empty
curl -s http://pg-node-1:8008/metrics | grep '^patroni_pending_restart'   # expect 0
```

### 3d. Create the extension

Only after 3c reports `pending_restart` cleared on all three nodes. The full sequence,
with the failure modes, is in **§2b-4** — do not run `CREATE EXTENSION pg_stat_statements`
before the restart, it errors with
`pg_stat_statements must be loaded via "shared_preload_libraries"`.

In short: on pg-node-1 (leader) as `postgres`, in the DSN database. It replicates to the
standbys. `u_monitor` is in `pg_monitor`, so it reads every row rather than just its own
queries, and the `public` schema grant from §2b-2 already covers the new view.

`--collector.stat_statements` is already in the §2 unit file.

## 4. Prometheus — runs on a separate host

Prometheus is **not** on the database nodes. Live facts, read from its own API:

| item | value |
|---|---|
| address | `10.0.0.20:9090` (host `prometheus`) |
| version | 3.14.0 |
| config file | `/etc/prometheus/prometheus.yml` |
| TSDB | `/srv/prometheus/data`, retention 15d |
| HTTP reload | **disabled** (`--web.enable-lifecycle=false`) |
| config auto-reload | disabled (`--config.auto-reload=false`) |
| existing jobs | `prometheus`, `node_exporter` (11 targets), `PostgreSQL Servers` (pg-node-1/2/3:9187), `MongoDB Servers` (pg-node-1/2/3:9216), `etcd` (etcd-1/11/12.internal.example:2379) |
| global | `scrape_interval: 2s`, `scrape_timeout: 2s` |

Everything in this section is edited **on 10.0.0.20**, not on pg-node-1/pg-node-2/pg-node-3.

### 4a. Scrape Patroni

Every node already exposes 23 `patroni_*` gauges on `:8008/metrics` (cluster role, xlog
location, replication state, DCS reachability) and nothing scrapes them today.

```yaml
  - job_name: patroni
    scrape_interval: 5s
    scrape_timeout: 4s
    metrics_path: /metrics
    static_configs:
      - targets: ['pg-node-1:8008', 'pg-node-2:8008', 'pg-node-3:8008']
```

This is what lets you alert on "no leader" and on replica lag from Patroni's own view
rather than inferring it from `pg_replication_lag_seconds`.

5 s here is about detection latency, not resolution. Patroni refreshes its own view once
per `loop_wait`, which is 10 s on this cluster, so scraping faster than 10 s does not
produce new information — it only shortens the gap between Patroni noticing a role change
and Prometheus seeing it. The endpoint is served from Patroni's in-memory state and costs
nothing on the database side, so 5 s is free. Going below that is pointless until you
lower `loop_wait`.

### 4b. Set the PostgreSQL job to 5s

```yaml
  - job_name: PostgreSQL Servers
    scrape_interval: 5s
    scrape_timeout: 4s
    static_configs:
      - targets: ['pg-node-1:9187', 'pg-node-2:9187', 'pg-node-3:9187']
```

An earlier version of this document said 15 s. That was written while the exporter still
had no DSN and the per-scrape cost could only be estimated from individual query timings.
The exporter is live now, all 26 collectors are on and every extension is in place, so the
cost is measured rather than guessed:

| measurement | pg-node-1 | pg-node-2 | pg-node-3 |
|---|---|---|---|
| `scrape_duration_seconds`, Prometheus' own view | 57.2 ms | 85.7 ms | 62.7 ms |
| slowest single collector | 50.9 ms (`database`) | 61.7 ms (`database`) | 49.6 ms (`database`) |
| sum of all 26 collector durations | 0.676 s | 0.663 s | 0.615 s |
| `pg_scrape_collector_success` | 26/26 | 26/26 | 26/26 |
| samples per scrape | 1274 | 1281 | 1371 |

The 26 collectors run concurrently, which is why the wall-clock scrape (57–86 ms) is an
order of magnitude below the sum of the individual collector durations (~0.65 s). Both
numbers matter, for different reasons.

**Wall-clock decides the timeout.** 86 ms worst case against `scrape_timeout: 4s` is 46×
headroom. Nothing about 5 s is tight.

**The sum decides the load on PostgreSQL.** Each scrape puts ~0.65 s of cumulative query
work on the node, spread over up to 26 concurrent backends:

| interval | monitoring load per node | Prometheus samples/s added |
|---|---|---|
| 15s | 4.3% of one core | 262 |
| 5s | 13% of one core | 785 |
| 2s | 33% of one core | 1963 |

13 % of one core is an acceptable price for 5 s resolution. 33 % is not — and at 2 s the
worst measured scrape (86 ms) plus query-plan variance starts to compete with the interval
itself, so overlapping scrapes pile `u_monitor` backends into `pg_stat_activity`.
**Do not let the PostgreSQL job inherit the global 2 s.** The explicit override above is
what prevents that.

Prometheus itself does not care either way. It currently appends 25 207 samples/s across
21 targets and holds 23.7 GB of blocks for 15 d retention — about 0.73 bytes per stored
sample. Moving this job from 15 s to 5 s adds 523 samples/s, +2 % on the append rate and
roughly **490 MB** of disk over the retention window. The Prometheus host has 86.7 GB free
on `/`, so disk is not the constraint here. PostgreSQL is.

After you reload Prometheus, change the scrape interval in Grafana too: **Connections →
Data sources → Prometheus → Interval behaviour → Scrape interval → `5s`**. Grafana derives
`$__rate_interval` from that field, not from the server. Every rate panel on the dashboard
uses `$__rate_interval`; if the field still says 15 s, the queries keep asking for 1 m
windows and you get 5 s scraping with 15 s-smoothed graphs.

If you want one job faster than the rest, `pg_up`, `pg_stat_activity_count` and
`pg_locks_count` are the three that benefit from sub-5 s resolution — the rest
(`pg_settings_*`, `pg_database_size_bytes`, wraparound ages) move on the scale of minutes
to hours and are being oversampled even at 5 s. Splitting them into a second job with a
tighter interval and a `metric_relabel_configs` keep-list is possible, but it is a real
complication for three metrics. 5 s across the board is the better trade.

### 4c. Apply

`curl -X POST .../-/reload` will **not** work here — the lifecycle API is off. Use SIGHUP:

```bash
# on 10.0.0.20
sudo promtool check config /etc/prometheus/prometheus.yml
sudo systemctl reload prometheus        # if the unit has no ExecReload:
                                        # sudo kill -HUP "$(pidof prometheus)"
```

Verify from anywhere on the LAN:

```bash
curl -sG http://10.0.0.20:9090/api/v1/query --data-urlencode 'query=up{job="patroni"}'
curl -sG http://10.0.0.20:9090/api/v1/query --data-urlencode 'query=pg_up'
# pg_up must be 1 on pg-node-1:9187, pg-node-2:9187, pg-node-3:9187 once §1 and §2 are done
```

## 5. Table-level stats for every database

Enabling all the flags is not by itself enough to "read all stats", for two reasons found
on pg-node-1.

### 5a. Most collectors are cluster-wide, three are not

`pg_stat_database`, `pg_stat_activity`, `pg_locks`, `pg_settings`, `pg_stat_replication`,
`pg_replication_slots`, `pg_stat_bgwriter`, `pg_stat_checkpointer`, `pg_stat_archiver`,
`pg_stat_statements`, `pg_buffercache`, `pg_database`, `pg_roles` are shared across the
instance — one connection to any database sees all of it.

These three read per-database catalogs and only ever describe the database in the DSN:

* `stat_user_tables` → `pg_stat_user_tables_*`
* `statio_user_tables` → `pg_statio_user_tables_*`
* `statio_user_indexes` → `pg_statio_user_indexes_idx_blks_{hit,read}_total`

The §1 DSN points at `postgres`, which has **0 user tables** — so those three collectors
would produce nothing at all. Multiple comma-separated DSNs do not help:
`cmd/postgres_exporter/main.go:124-127` takes `dsns[0]` and drops the rest
(`// TODO(@sysadmind): Remove this with multi-target support`). `--auto-discover-databases`
does not help either — it is deprecated and only feeds the legacy code path, which in
v0.20.1 emits just `pg_static`, `pg_up` and `pg_stat_database_conflicts_*`.

### 5b. u_monitor cannot connect to half the databases

Measured on pg-node-1 — `u_monitor` is refused `CONNECT` on 5 of the 11 connectable databases:

| database | user tables | indexes | u_monitor CONNECT |
|---|---|---|---|
| `postgres` | 0 | 0 | yes (current DSN target) |
| `appdb_6` | 35 | 84 | yes |
| `appdb_1` | 0 | 0 | yes |
| `appdb_4` | 22 | 39 | yes |
| `appdb_7` | 31 | 99 | yes |
| `appdb_2` | 15 | 32 | yes |
| `appdb_3` | ? | ? | **denied** |
| `appdb_5` | ? | ? | **denied** |
| `appdb_dev` | ? | ? | **denied** |
| `appdb_staging` | ? | ? | **denied** |
| `appdb_8` | ? | ? | **denied** |

Run on **pg-node-1** (the leader). `pg_database` is a shared catalog, so one statement covers
the whole cluster — do not repeat it on pg-node-2/pg-node-3. The connection is local peer auth as the
`postgres` OS user, the same way you ran the `GRANT USAGE` in §2b-2:

```bash
sudo -u postgres psql -d postgres -c "GRANT CONNECT ON DATABASE appdb_3, appdb_5, appdb_dev, appdb_staging, appdb_8 TO u_monitor;"
```

Note the double quotes around the SQL — the database list contains no shell
metacharacters, but keep the quoting consistent with the other commands in this document.

Verify, still as `postgres`:

```bash
sudo -u postgres psql -d postgres -qAtc "SELECT datname, has_database_privilege('u_monitor', datname, 'CONNECT') FROM pg_database WHERE datallowconn ORDER BY 1;"
```

All 12 rows must read `t`. Then confirm from the monitoring role's own side, which is what
the exporter actually does:

```bash
for db in appdb_3 appdb_5 appdb_dev appdb_staging appdb_8; do
  echo -n "$db: "
  PGPASSWORD='CHANGEME_monitor_password' psql -h 127.0.0.1 -U u_monitor -d "$db" -qAtc "SELECT count(*) FROM pg_stat_user_tables;" 2>&1 | tail -1
done
```

A count means the database is reachable and the stats are readable. `permission denied for
schema public` means that database revoked `USAGE` the same way `appdb_2` did — fix it
per §2b-2, substituting the database name:

```bash
sudo -u postgres psql -d <dbname> -c "GRANT USAGE ON SCHEMA public TO pg_monitor;"
```

`pg_monitor` covers reading the stats; it does not grant `CONNECT`. No TimescaleDB
hypertables exist in any reachable database (the extension is preloaded but never
created), so there is no chunk-cardinality problem to worry about here — the largest
database contributes 99 index series.

### 5c. Scrape the remaining databases through /probe

`/probe` is the supported multi-target path and the only consumer of
`postgres_exporter.yml`, so your existing `auth_modules:` block finally does something.
The target may carry a database name: `dsnFromString` accepts `host:port/dbname` and
prefixes the scheme itself (`config/dsn.go:67-85`).

Add on **10.0.0.20**, alongside the other jobs:

```yaml
  - job_name: postgres_databases
    scrape_interval: 30s
    scrape_timeout: 20s
    metrics_path: /probe
    params:
      auth_module: [postgres]
    static_configs:
      - targets:
          - 127.0.0.1:5432/appdb_6
          - 127.0.0.1:5432/appdb_1
          - 127.0.0.1:5432/appdb_4
          - 127.0.0.1:5432/appdb_7
          - 127.0.0.1:5432/appdb_2
          - 127.0.0.1:5432/appdb_3
          - 127.0.0.1:5432/appdb_5
          - 127.0.0.1:5432/appdb_dev
          - 127.0.0.1:5432/appdb_staging
          - 127.0.0.1:5432/appdb_8
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: database
      - target_label: __address__
        replacement: pg-node-1:9187
```

`127.0.0.1:5432` is resolved by the **exporter**, not by Prometheus, so this probes pg-node-1's
local PostgreSQL.

#### 5c-1. Covering pg-node-2 and pg-node-3

"Duplicate the block" means copy the entire `- job_name:` entry and change exactly two
things: the `job_name` (it must be unique in the file) and the `replacement:` at the
bottom (it selects which exporter does the probing). The `targets:` list stays
`127.0.0.1:5432/...` — those are resolved inside the exporter you sent the request to, so
the same literal means pg-node-2's local PostgreSQL once `__address__` points at `pg-node-2:9187`.

For pg-node-2, append this as a separate job next to `postgres_databases`:

```yaml
  - job_name: postgres_databases_db2
    scrape_interval: 30s
    scrape_timeout: 20s
    metrics_path: /probe
    params:
      auth_module: [postgres]
    static_configs:
      - targets:
          - 127.0.0.1:5432/appdb_6
          - 127.0.0.1:5432/appdb_1
          - 127.0.0.1:5432/appdb_4
          - 127.0.0.1:5432/appdb_7
          - 127.0.0.1:5432/appdb_2
          - 127.0.0.1:5432/appdb_3
          - 127.0.0.1:5432/appdb_5
          - 127.0.0.1:5432/appdb_dev
          - 127.0.0.1:5432/appdb_staging
          - 127.0.0.1:5432/appdb_8
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: database
      - target_label: __address__
        replacement: pg-node-2:9187
```

pg-node-3 is the same file again with `job_name: postgres_databases_db3` and
`replacement: pg-node-3:9187`.

Diff against the pg-node-1 block — only these two lines change:

| line | pg-node-1 job | pg-node-2 job |
|---|---|---|
| `job_name:` | `postgres_databases` | `postgres_databases_db2` |
| `replacement:` | `pg-node-1:9187` | `pg-node-2:9187` |

The series stay distinguishable because the last `relabel_configs` rule rewrites
`__address__`, and `instance` is derived from it — so pg-node-1's rows arrive as
`instance="pg-node-1:9187"` and pg-node-2's as `instance="pg-node-2:9187"`, with `database` identical on
both. The `datname` and `$instance` variables on the dashboard already filter on
`instance`, so nothing needs changing there.

Verify each block the same way as pg-node-1, just pointing the curl at the other exporter:

```bash
curl -s 'http://pg-node-2:9187/probe?auth_module=postgres&target=127.0.0.1:5432/appdb_7' \
  | grep -c '^pg_statio_user_indexes'
```

One caveat on the standbys. PostgreSQL does **not** replicate the cumulative statistics
views — each node keeps its own. `pg_stat_user_tables` on pg-node-2 and pg-node-3 therefore counts
only the reads served by that standby, and every write counter (`n_tup_ins`, `n_tup_upd`,
`n_tup_del`, `autovacuum_count`) sits at 0 there permanently. Useful for seeing which
replica is actually serving read traffic; misleading if you read it as table activity.
`pg_statio_user_tables` and `pg_statio_user_indexes` are the ones worth having per-node,
because buffer-cache hit ratios genuinely differ between leader and standbys.

#### 5c-2. Required: drop the duplicated cluster metrics

The job as written above has a defect, and it is measurable on your running system now
that you have applied it. `/probe` does not run only the three per-database collectors —
it runs **every enabled collector** against each target. So `pg_locks_count`,
`pg_stat_activity_count`, `pg_settings_*`, `pg_database_size_bytes`, `pg_stat_statements_*`
and the rest are re-emitted once per probed database, identical each time except for the
`database` label.

Measured on your Prometheus:

| metric | series on `PostgreSQL Servers` | series on `postgres_databases` |
|---|---|---|
| `pg_stat_user_tables_n_live_tup` | 0 | 356 |
| `pg_statio_user_tables_heap_blocks_hit` | 0 | 356 |
| `pg_statio_user_indexes_idx_blks_hit_total` | 0 | 1086 |
| `pg_locks_count` | 351 | 1170 |
| `pg_stat_activity_count` | 240 | 800 |
| `pg_stat_statements_calls_total` | 180 | 400 |
| `pg_roles_connection_limit` | 114 | 380 |
| `pg_stat_database_numbackends` | 39 | 130 |
| `pg_database_size_bytes` | 39 | 130 |
| `pg_scrape_collector_success` | 78 | 260 |

The probe job emits **25 306 samples per cycle**, of which only 1 798 — the first three
rows — are data you cannot get from the main job. 93 % is duplicate. It pushed the TSDB
from 55 575 to 82 581 head series, a 49 % increase in cardinality, for 7 % more
information.

It also silently breaks any query that does not pin a `job` label: `sum(pg_locks_count)`
now counts each lock eleven times.

Add a keep-list to the probe job so only the three per-database families survive:

```yaml
    metric_relabel_configs:
      - source_labels: [__name__]
        regex: 'pg_stat_user_tables_.*|pg_statio_user_tables_.*|pg_statio_user_indexes_.*'
        action: keep
```

**Where it goes:** in `/etc/prometheus/prometheus.yml` on 10.0.0.20, **inside** the
`- job_name: postgres_databases` entry you added in §5c — as the last key of that job,
directly after the `relabel_configs:` list. It is a sibling of `relabel_configs:`, not a
member of it, so it takes the same 4-space indent as `static_configs:` and
`relabel_configs:` while its list items take 6.

Order matters only in the sense that `relabel_configs` acts on the target before the
scrape and `metric_relabel_configs` acts on the samples that come back; both may appear in
either order in the file, but keeping the keep-list last reads in the order things happen.

The whole job, with the block in place:

```yaml
  - job_name: postgres_databases
    scrape_interval: 30s
    scrape_timeout: 20s
    metrics_path: /probe
    params:
      auth_module: [postgres]
    static_configs:
      - targets:
          - 127.0.0.1:5432/appdb_6
          - 127.0.0.1:5432/appdb_1
          - 127.0.0.1:5432/appdb_4
          - 127.0.0.1:5432/appdb_7
          - 127.0.0.1:5432/appdb_2
          - 127.0.0.1:5432/appdb_3
          - 127.0.0.1:5432/appdb_5
          - 127.0.0.1:5432/appdb_dev
          - 127.0.0.1:5432/appdb_staging
          - 127.0.0.1:5432/appdb_8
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

Do **not** put it under `global:` or at the top level of the file — there it is either a
parse error or, worse, applies to every job and deletes almost every metric you have.

Then reload as in §4c and confirm the duplicates are gone:

```bash
# on 10.0.0.20
sudo promtool check config /etc/prometheus/prometheus.yml
sudo systemctl reload prometheus

# from anywhere on the LAN, ~1 minute later
curl -sG http://10.0.0.20:9090/api/v1/query \
  --data-urlencode 'query=count({job="postgres_databases"}) by (__name__)' | head -c 400
# only pg_stat_user_tables_*, pg_statio_user_tables_*, pg_statio_user_indexes_* must remain

curl -sG http://10.0.0.20:9090/api/v1/query \
  --data-urlencode 'query=sum(pg_locks_count{instance="pg-node-1:9187"})'
# must drop from 11x the real value back to the real value
```

`metric_relabel_configs` runs before ingestion but after the scrape, so `up`,
`scrape_duration_seconds` and `scrape_samples_scraped` are unaffected — Prometheus adds
those itself and they stay available for alerting on a failed probe. Add the same block to
the `postgres_databases_db2` and `postgres_databases_db3` jobs if you created them.

That takes the probe job from 844 samples/s to ~60, drops roughly 25 000 series, and saves
about 740 MB over the 15 d retention window.

Cost after the keep-list: one new connection per database per scrape. At 30 s and 10
databases that is 20 connections/minute per node — 60/minute with all three blocks in
place. Keep an eye on `max_connections`, which is 100 on this cluster.

Check it before wiring it up:

```bash
curl -s 'http://pg-node-1:9187/probe?auth_module=postgres&target=127.0.0.1:5432/appdb_7' \
  | grep -c '^pg_statio_user_indexes'     # expect 99 on appdb_7, 0 on postgres
```

## 6. The dashboard rebuild

`dashboards/postgresql-patroni.json` started life as grafana.com dashboard 24298, built for **nbari/pg_exporter**, a different
project with a different metric namespace. Against prometheus-community/postgres_exporter 0.20.1,
136 of its 180 metric names did not exist and 111 of its 158 panels drew nothing.

It has been rebuilt in place — every panel now queries a metric this cluster really exports. The
untouched original is **not** kept in this directory; if you ever want to compare against it, pull it
back from grafana.com, which is where it came from:

```bash
curl -s https://grafana.com/api/dashboards/24298/revisions/11/download \
  -o '/tmp/24298.nbari-original.json'
```

Revision 11 (2026-07-15) is the current published one; `curl -s
https://grafana.com/api/dashboards/24298 | jq .revision` tells you if a newer one exists.

* **137 panels in 20 rows.** 61 panels and 3 whole rows (TLS/SSL, Sequence Exhaustion, SLRU) were
  removed — `pg_ssl_*`, `pg_sequence_used_ratio` and `pg_stat_slru_*` have no equivalent in this
  exporter. 73 panels were re-pointed at the real metric, 40 are new, 21 were already correct.
* **New `Patroni Cluster` row, first on the page**, built on the `patroni` job from §4a:
  a Cluster Members table (member, role, pending restart, PG state, timeline, DCS last seen), a
  **Nodes Pending Restart** stat that goes red the moment any member needs a restart, plus Current
  Leader, Cluster Lock Status, Cluster Paused, DCS Failsafe Mode and a Role Over Time timeline.
* **Rows renamed to collector flags that exist.** postgres_exporter has no `--collector.stat`,
  `--collector.index`, `--collector.statements`, `--collector.system`, `--collector.stat_io` or
  `--collector.tls`; the titles now name the real ones out of the 26 this build ships.
* Row `I/O by backend type` (`pg_stat_io_*`, absent) became **Buffer Cache**, on
  `pg_buffercache_summary_*`. Row `Host CPU / Memory` (`pg_system_*`, absent) was rebuilt on
  **node_exporter**. Row `Exporter Self-Monitoring` was rebuilt on `pg_scrape_collector_success`,
  `pg_scrape_collector_duration_seconds` and the exporter's own `process_*` / build-info metrics.
* Added because this cluster exports them and nothing was showing them: standby **restartpoints**
  (a standby does restartpoints, not checkpoints, so the checkpoint panels read 0 there), manual vs
  automatic **vacuum/analyze counts**, and **TOAST** cache hit ratio.
* Auto-refresh is 10 s and the refresh menu starts at 5 s, to match the 5 s scrape of §4b.

Six variables drive it:

|variable|default|needs|
|---|---|---|
|`$job`|`PostgreSQL Servers`|the exporter job of §4b|
|`$instance`|`pg-node-1:9187`|which node the cluster-wide panels describe|
|`$database`|All|`datname` values on `$instance`|
|`$tables_job`|`postgres_databases`|the `/probe` job of §5c — without it every per-table and per-index panel is empty|
|`$tables_instance`|`pg-node-1:9187`|the `/probe` job's own target. It is a separate variable on purpose: per-table metrics exist **only** on the probe target, so reusing `$instance` blanked every table panel whenever you selected pg-node-2 or pg-node-3|
|`$node`|All `db*:9100`|node_exporter on the database hosts|

Import it over the existing dashboard: **Dashboards → New → Import → Upload JSON file**. It keeps
its identity (`metadata.name: pg_exporter_monitoring`), so it replaces the old copy instead of
adding a second one.

### 6a. What is still empty, and why

On an idle cluster 16 expressions legitimately return nothing: the lock-wait panels, the on-CPU
backend panels, "Tables Since Last Automatic Maintenance" (autovacuum has not fired yet) and the
WAL-receiver panels (those only exist on a standby — select pg-node-2 or pg-node-3 in `$instance`). Those are
correct queries with no data, not broken panels.

## 7. Upgrading the cluster to PostgreSQL 19

Done in place with `pg_upgrade` on a 3-node Patroni cluster (leader `pg-node-2`, about 1 GB of data,
62 databases): 31 s for the upgrade itself, a few minutes of downtime in total. postgres_exporter
0.20.1 and this dashboard needed **no changes**: all 26 collectors keep reporting success and all 201
panel queries execute, checked with [`tools/verify-queries.py`](../tools/verify-queries.py) against the
live Prometheus before and after.

### 7a. Settings that disappear or change in 19

`pg_settings_escape_string_warning` is gone, and `pg_settings_io_workers` is replaced by
`pg_settings_io_min_workers` and `pg_settings_io_max_workers`. Nothing in this dashboard reads the
removed ones. 19 also adds the `autovacuum_*_score_weight` settings and `autovacuum_max_parallel_workers`.

### 7b. Order of operations that worked

1. Install the 19 packages **next to** 18 on every node. Set `create_main_cluster = false` in
   `/etc/postgresql-common/createcluster.d/` first, so apt does not create a second cluster.
2. Take a fresh full pgBackRest backup and save `patronictl show-config` to a file.
3. Rehearse on a scratch copy: `pgbackrest restore` into a temporary directory (let it reach consistency and
   promote), then `pg_upgrade --check`. This is where the real blocker showed up (7c).
4. Stop Patroni on the standbys, then on the leader. Run `pg_upgrade` on the leader in copy mode (not
   `--link`), so the 18 data directory stays intact as a rollback.
5. Point `data_dir`, `bin_dir` and `config_dir` in `patroni.yml` at 19, run `patronictl remove`, and start
   Patroni on the leader. The system identifier changed, so the cluster must be re-registered in the DCS.
6. Re-apply the saved DCS config with `patronictl edit-config --replace`, then `patronictl restart --pending`.
7. Start Patroni on the standbys. They rebuild with `pg_basebackup`.
8. `ALTER EXTENSION ... UPDATE` (the `update_extensions.sql` that pg_upgrade writes), then
   `vacuumdb --all --analyze-in-stages --missing-stats-only`.
9. pgBackRest: change `pg1-path`, run `stanza-upgrade`, `check`, and take a new full backup.

### 7c. What nearly broke it

* **Invalid databases block `pg_upgrade`.** A database whose `DROP DATABASE` was interrupted has
  `datconnlimit = -2`, and `pg_upgrade --check` stops with "All non-template0 databases must allow
  connections". Find them with `SELECT datname FROM pg_database WHERE datconnlimit = -2` and drop them first.
  Anything that creates and drops databases in a loop (test harnesses) makes this likely.
* **`patronictl edit-config` after the DCS wipe.** `patronictl remove` deletes the dynamic configuration
  too. The leader comes back with the `bootstrap.dcs` defaults: no `shared_preload_libraries`, so
  `pg_stat_statements` errors in the exporter log until the saved config is re-applied.
* **`stanza-upgrade` fails with "unable to acquire lock ... main-archive-1.lock"** while an async
  `archive-push` is still running against the old stanza. Retry it; do not leave `pgbackrest stop` active, because
  `stanza-upgrade` then fails with "stop file exists for stanza".
* **A recovery from a backup does not promote by itself.** For the rehearsal, `recovery_target = 'immediate'`
  and `recovery_target_action = 'promote'` return before promotion finishes. Wait for `pg_is_in_recovery()`
  to turn false before stopping it, or `pg_upgrade` refuses: "shut down while in recovery mode".
* **TimescaleDB.** Release 2.32.3 builds for PostgreSQL 15-18 only; 19 support exists only on the
  development branch. If you preload it, build a pinned commit, rehearse it, and raise `max_worker_processes`
  (it logs "no available background worker slots" at 8).

## 8. postgres_exporter 0.21

0.21.1 (0.21.0 has the same code, 0.21.1 only fixes container publishing) replaced 0.20.1 on all three nodes, one at a time, keeping the old binary next to the new one for rollback. The collector set is the same 26, all report success, and all 201 panel queries execute without error, checked with [`tools/verify-queries.py`](../tools/verify-queries.py) before and after. With this setup no metric was removed and no label changed. New: `pg_database_wraparound_age_datfrozenxid` and `pg_database_wraparound_age_datminmxid`, plus `failover`, `synced` and `inactive_since` on `pg_replication_slots_*`.

### 8a. The one dashboard change

The two `pg_database_wraparound_age_*_seconds` metrics hold transaction counts, not seconds. 0.21 adds unit-correct gauges and keeps the `_seconds` names as deprecated aliases with the same values. The "Freeze Age / Wraparound Pressure" panel now reads the new names, falls back to the old ones with `or` (so it still works on 0.20.x), and shows the values as plain numbers instead of a duration.

### 8b. What to know before upgrading

* Non-negative 64-bit counters wrap at 2^53. A counter above that value shows one false `rate()` spike on the first scrape after the upgrade. No metric here comes anywhere near it. `--no-wrap-large-counters` keeps the old conversion.
* `DATA_SOURCE_NAME`, `DATA_SOURCE_USER` and `DATA_SOURCE_PASS` are not deprecated. The `DATA_SOURCE_URI*` and `PG_EXPORTER_*` variables are, and will be removed in 0.22.0.
* `--web.max-requests` defaults to 40 per endpoint. A `/probe` job covering many databases could hit it; `0` removes the limit.
* A collector that fails part way through a scrape now drops all of its metrics instead of exposing the partial set.
* `/probe` runs every collector against every database, so collectors whose extension is missing in a database (`pg_buffercache`, `pg_stat_statements`) log an error per probe. The keep-list in `metric_relabel_configs` already discards their output.
