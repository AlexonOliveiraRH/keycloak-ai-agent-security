#!/usr/bin/env python3
"""Merge enableUserWorkload into cluster-monitoring-config YAML.

Reads existing config.yaml content from stdin (may be empty). Writes the
merged config.yaml to stdout. Pure function for unit tests; the apply
script wraps oc get/apply around it.
"""
from __future__ import annotations

import sys

import yaml


def merge_enable_user_workload(existing: str) -> str:
    current = yaml.safe_load(existing) if existing.strip() else {}
    if current is None:
        current = {}
    if not isinstance(current, dict):
        raise ValueError("cluster-monitoring-config config.yaml must be a mapping")
    current = dict(current)
    current["enableUserWorkload"] = True
    return yaml.safe_dump(current, default_flow_style=False, sort_keys=False)


def main() -> int:
    merged = merge_enable_user_workload(sys.stdin.read())
    sys.stdout.write(merged)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)
