#!/usr/bin/env python3
"""Run every PromQL query of the dashboard against a live Prometheus.

Reports, per panel query: error, empty, or number of series. With --compare-at it runs
each query twice (now, and at an earlier timestamp) so a regression after a PostgreSQL
upgrade shows up as "had data before, empty now".

    tools/verify-queries.py --prom http://prometheus.example:9090 \
        --job "PostgreSQL Servers" --instance pg-node-2:9187 \
        --tables-instance pg-node-1:9187 --node "pg-node-1:9100|pg-node-2:9100|pg-node-3:9100" \
        --compare-at -3600
"""
import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def walk(node, panel, out):
    if isinstance(node, dict):
        if node.get("kind") == "DataQuery" and isinstance(node.get("spec"), dict):
            expr = node["spec"].get("expr") or node["spec"].get("query")
            if isinstance(expr, str) and expr.strip():
                out.append((panel, expr))
        for v in node.values():
            walk(v, panel, out)
    elif isinstance(node, list):
        for v in node:
            walk(v, panel, out)


def extract(path):
    spec = json.load(open(path))["spec"]
    out = []
    for key, el in spec["elements"].items():
        if el.get("kind") != "Panel":
            continue
        title = el["spec"].get("title", key)
        data = el["spec"].get("data", {})
        walk(data, f'{el["spec"].get("id")}:{title}', out)
    return out


def subst(expr, vars_):
    def repl(m):
        name = m.group(1) or m.group(2)
        return vars_.get(name, m.group(0))

    return re.sub(r"\$\{(\w+)(?::\w+)?\}|\$(\w+)", repl, expr)


def query(prom, expr, at):
    qs = urllib.parse.urlencode({"query": expr, "time": at})
    try:
        with urllib.request.urlopen(f"{prom}/api/v1/query?{qs}", timeout=60) as r:
            j = json.load(r)
    except urllib.error.HTTPError as e:
        return "error", e.read().decode()[:200]
    except Exception as e:  # noqa: BLE001
        return "error", str(e)[:200]
    if j.get("status") != "success":
        return "error", j.get("error", "")[:200]
    return "ok", len(j["data"]["result"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard", default="dashboards/postgresql-patroni.json")
    ap.add_argument("--prom", required=True)
    ap.add_argument("--job", default="PostgreSQL Servers")
    ap.add_argument("--instance", required=True)
    ap.add_argument("--database", default=".*")
    ap.add_argument("--tables-job", default="postgres_databases")
    ap.add_argument("--tables-instance", default="")
    ap.add_argument("--node", default=".*")
    ap.add_argument("--node-job", default="node_exporter")
    ap.add_argument("--patroni-job", default="patroni")
    ap.add_argument("--patroni-scope", default="postgres_cluster")
    ap.add_argument("--per-db-job", default="postgres_databases")
    ap.add_argument("--compare-at", type=int, default=None, help="seconds offset, e.g. -3600")
    ap.add_argument("--only-problems", action="store_true")
    a = ap.parse_args()

    vars_ = {
        "job": a.job, "instance": a.instance, "database": a.database,
        "tables_job": a.tables_job, "tables_instance": a.tables_instance or a.instance,
        "node": a.node, "node_job": a.node_job, "patroni_job": a.patroni_job,
        "patroni_scope": a.patroni_scope, "per_db_job": a.per_db_job,
        "__rate_interval": "1m", "__interval": "1m", "__range": "1h",
        "__interval_ms": "60000", "__range_s": "3600", "__range_ms": "3600000",
    }
    items = extract(a.dashboard)
    seen = {}
    for panel, expr in items:
        seen.setdefault((panel, expr), None)
    now = time.time()
    jobs = list(seen)

    def run(it):
        panel, expr = it
        e = subst(expr, vars_)
        cur = query(a.prom, e, now)
        old = query(a.prom, e, now + a.compare_at) if a.compare_at else None
        return it, cur, old

    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(run, jobs))

    bad = 0
    for (panel, expr), cur, old in results:
        state = "ERROR" if cur[0] == "error" else ("EMPTY" if cur[1] == 0 else "ok")
        regress = old is not None and state == "EMPTY" and old[0] == "ok" and old[1] > 0
        if state == "ok" and not regress and a.only_problems:
            continue
        flag = "REGRESSION" if regress else state
        extra = f" (before: {old[1]})" if old and old[0] == "ok" else ""
        detail = cur[1] if state == "ERROR" else cur[1]
        print(f"{flag:10} {panel[:60]:60} series={detail}{extra}")
        if state != "ok":
            print(f"           {subst(expr, vars_)[:200]}")
        bad += state == "ERROR" or regress
    print(f"\n{len(results)} queries, {bad} errors/regressions", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
