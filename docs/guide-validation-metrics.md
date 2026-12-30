# Metrics check

This procedure checks the path application → auto-instrumented traces → OpenTelemetry Collector spanmetrics → Prometheus on the Kind lab (see the [monitoring guide](guide-monitoring.md) for the pipeline). A dashboard that shows historical data does not establish that current requests are exported, so [`tests/verify_metrics.py`](../tests/verify_metrics.py) compares two Prometheus snapshots taken around a known sequence of traffic. It only needs a Prometheus URL, so it works against the lab Prometheus through a port-forward.

## Prerequisites

The lab is up and every workload is Ready. Run only one check at a time, and do not generate other traffic with the same OAuth client meanwhile: counters have no per-run identifier, so growth cannot be attributed to one invocation. Do not restart application pods during the check; a restart starts a new series under a new `service_instance_id`.

Forward Prometheus to the script's default port and the Demo UI to a free one:

```bash
kubectl -n agent-demo port-forward svc/prometheus 9191:9090 &
PROM_PF=$!
kubectl -n agent-demo port-forward svc/demo-ui 18088:8080 &
DEMO_PF=$!
sleep 2
```

## Run

Send warm-up traffic first. A Prometheus with no series is not a zero baseline, and a first appearance of a series is not measured growth:

```bash
for agent in simple mcp; do
  curl -sN -u demo:demo "http://127.0.0.1:18088/api/run?agent=${agent}&scenario=all" | grep -A1 '^event: done' | tail -1
done
sleep 20
```

Take the baseline, repeat the same traffic, wait for export and scrape, take the second snapshot and verify:

```bash
python3 tests/verify_metrics.py snapshot before.json
for agent in simple mcp; do
  curl -sN -u demo:demo "http://127.0.0.1:18088/api/run?agent=${agent}&scenario=all" | grep -A1 '^event: done' | tail -1
done
sleep 20
python3 tests/verify_metrics.py snapshot after.json
python3 tests/verify_metrics.py verify before.json after.json
```

`--prom` selects another Prometheus URL (default `http://localhost:9191`). The `simple` agent exercises the REST API without a model; the `mcp` agent uses the LLM to pick tools, so a run can be `INCONCLUSIVE` if the model does not request them, which makes the check fail for the right reason.

The sequence must produce these increases between the snapshots:

| Counter | Service | Decision |
|---|---|---|
| `agent_auth_requests_total` | `target-api` | authorized |
| `agent_auth_requests_total` | `target-api` | denied |
| `agent_auth_requests_total` | `mcp-server` | authorized |
| `agent_auth_requests_total` | `mcp-server` | denied |
| `agent_scope_violations_total` | `target-api` | (any) |
| `agent_scope_violations_total` | `mcp-server` | (any) |

## Acceptance criteria

`verify` exits 0 and prints `PASS` only when:

1. Every queried series carries a `service_instance_id`.
2. Each service reports from the same instances in both snapshots (no restart in between, and no service missing from the baseline).
3. Every counter in the table advanced strictly above its baseline.

`compare` prints the same table without enforcing anything; its zero exit is not acceptance and must not be used as a gate.

## Investigating a failure

| Condition | Check |
|---|---|
| `has no series in the baseline` | Send warm-up traffic and take the baseline again |
| `changed instance` | A pod restarted during the check; wait for the old series to go stale or rerun |
| `did not increase` | The agent result (exit code, `INCONCLUSIVE`), the 20 s wait, and the exact label values |
| `cannot reach Prometheus` | The port-forward on 9191 is running; `--prom` points at it |
| Missing series after warm-up | Collector logs and the `otel-collector` target in Prometheus (see [troubleshooting](guide-troubleshooting.md#metrics-absent-or-unexpectedly-doubled)) |

Do not drop the instance filter or sum across processes to obtain a passing result. Once the cause is fixed, rerun the complete sequence.

## Cleanup

```bash
kill "$PROM_PF" "$DEMO_PF"
rm -f before.json after.json
```

A pass establishes counter growth for the expected operations on stable application instances. It does not certify dashboard rendering, durable auditing, exclusive per-run attribution, or production readiness.
