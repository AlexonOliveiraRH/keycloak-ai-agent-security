#!/usr/bin/env python3
"""End-to-end check for the observability extension.

Why this exists as a separate tool: the counters live inside the service
processes, not in Prometheus. Restarting a pod starts a fresh series under a
new service_instance_id, and the previous series lingers until it goes stale -
so summing by service_name alone silently merges two runs. A Prometheus with
no series is also not a baseline; it only means nothing has been scraped yet.

So the check keeps service_instance_id, and acceptance requires that the same
instances are present before and after, and that the expected counters
actually advanced.

Usage, with Prometheus reachable at --prom (default http://localhost:9191):

    python3 tests/verify_metrics.py snapshot before.json
    ... run the scenarios ...
    python3 tests/verify_metrics.py snapshot after.json
    python3 tests/verify_metrics.py verify before.json after.json

`verify` exits 0 only if every expectation below is met. `compare` prints the
same table without enforcing anything, for when you are exploring.

The default expectations match the sequence documented in the monitoring
guides: the REST simulator and the MCP agent each run `with-auth` and
`scope-violation` against the secured services.
"""

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

QUERIES = {
    "requests": "sum by (service_name,service_instance_id,decision) "
                "(agent_auth_requests_total)",
    "violations": "sum by (service_name,service_instance_id) "
                  "(agent_scope_violations_total)",
}

# (metric, service, decision) that must strictly increase between snapshots.
EXPECTED_INCREASES = [
    ("requests", "target-api", "authorized"),
    ("requests", "target-api", "denied"),
    ("requests", "mcp-server", "authorized"),
    ("requests", "mcp-server", "denied"),
    ("violations", "target-api", "-"),
    ("violations", "mcp-server", "-"),
]


def query(prom, promql):
    url = f"{prom}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            return json.load(resp)["data"]["result"]
    except (urllib.error.URLError, OSError) as exc:
        sys.exit(f"ERROR: cannot reach Prometheus at {prom}: {exc}")


def take_snapshot(prom):
    out = {}
    for name, promql in QUERIES.items():
        rows = {}
        for item in query(prom, promql):
            metric = item["metric"]
            key = "|".join([metric.get("service_name", "?"),
                            metric.get("service_instance_id", "?"),
                            metric.get("decision", "-")])
            rows[key] = float(item["value"][1])
        out[name] = rows
    return out


def render(before, after):
    """Print the per-instance delta table. Returns the list of problems."""
    problems = []
    for name in QUERIES:
        b, a = before.get(name, {}), after.get(name, {})
        print(f"\n  [{name}]")
        if not a:
            problems.append(f"{name}: the 'after' snapshot has no series")
            print("    (nenhuma serie)")
            continue
        # Group by service. A new instance id only means a restart when that
        # service already had a different one; a service absent from the
        # baseline simply never reported before, which is a missing warm-up.
        def by_service(rows):
            out = {}
            for key in rows:
                svc, inst, _ = key.split("|")
                out.setdefault(svc, set()).add(inst)
            return out

        b_svc, a_svc = by_service(b), by_service(a)
        for svc in sorted(set(b_svc) | set(a_svc)):
            before_ids, after_ids = b_svc.get(svc, set()), a_svc.get(svc, set())
            if before_ids and after_ids and before_ids != after_ids:
                problems.append(
                    f"{name}: {svc} changed instance "
                    f"({sorted(i[:8] for i in before_ids)} -> "
                    f"{sorted(i[:8] for i in after_ids)}) - a pod restarted "
                    f"mid-run, so the counters cannot be compared")
            elif not before_ids and after_ids:
                problems.append(
                    f"{name}: {svc} has no series in the baseline - send "
                    f"warm-up traffic to it and re-take the baseline, "
                    f"otherwise its first run looks like a restart")
            elif before_ids and not after_ids:
                problems.append(
                    f"{name}: {svc} stopped reporting between the snapshots")
        for key in sorted(a):
            svc, inst, dec = key.split("|")
            delta = a[key] - b.get(key, 0.0)
            new = "" if key in b else "  (new series)"
            print(f"    {svc:12} {inst[:8]:10} {dec:14} "
                  f"{b.get(key, 0):6.0f} -> {a[key]:6.0f}  "
                  f"delta {delta:+.0f}{new}")
    return problems


def check_expectations(before, after):
    """Require that the documented sequence actually moved the counters."""
    problems = []
    for metric, service, decision in EXPECTED_INCREASES:
        b, a = before.get(metric, {}), after.get(metric, {})
        matched = [k for k in a
                   if k.split("|")[0] == service and k.split("|")[2] == decision]
        if not matched:
            problems.append(
                f"{metric}: no series for {service}/{decision} - that part of "
                f"the sequence did not reach the collector")
            continue
        advanced = any(a[k] - b.get(k, 0.0) > 0 for k in matched)
        if not advanced:
            problems.append(
                f"{metric}: {service}/{decision} did not increase - the "
                f"snapshots may bracket no traffic at all")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["snapshot", "compare", "verify"])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--prom", default="http://localhost:9191")
    args = ap.parse_args()

    if args.mode == "snapshot":
        snap = take_snapshot(args.prom)
        with open(args.files[0], "w") as handle:
            json.dump(snap, handle)
        total = sum(len(v) for v in snap.values())
        print(f"  snapshot written to {args.files[0]} ({total} series)")
        return 0

    if len(args.files) != 2:
        sys.exit("ERROR: compare/verify need a before and an after snapshot")
    with open(args.files[0]) as handle:
        before = json.load(handle)
    with open(args.files[1]) as handle:
        after = json.load(handle)

    problems = render(before, after)
    if args.mode == "compare":
        return 0

    problems += check_expectations(before, after)
    print()
    if problems:
        print("  FAILED:")
        for item in problems:
            print(f"    - {item}")
        return 1
    print("  PASS: same instances throughout, and every expected counter "
          "advanced.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
