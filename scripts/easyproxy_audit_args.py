"""Private stdin transport for the release runner; preserve the public audit CLI."""
import argparse
import json
import sys
import time


# The private validation container publishes only the API and pool. Its node
# listeners must not overlap outbound preferred-IP probe sockets (32768+).
PRIVATE_NODE_PORT_BASE = 12000


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a shared EasyProxy-backed availability audit for subscriptions, proxies, and manifest sources.")
    parser.add_argument("--audit-id", default=f"audit-{time.strftime('%Y%m%d-%H%M%S')}")
    parser.add_argument("--image", default="")
    parser.add_argument("--build-if-missing", action="store_true")
    parser.add_argument("--expected-image-id", default="")
    parser.add_argument("--expected-source-sha", default="")
    parser.add_argument("--config-path", default="")
    parser.add_argument("--sources-stdin", action="store_true")
    parser.add_argument("--manifest-url", default="")
    parser.add_argument("--subscription", action="append", default=[])
    parser.add_argument("--proxy-uri", action="append", default=[])
    parser.add_argument("--fallback-subscription", action="append", default=[])
    parser.add_argument("--detour-source-ref", action="append", default=[])
    parser.add_argument("--require-stable-source-ref", action="append", default=[])
    parser.add_argument("--output-path", default="")
    parser.add_argument("--artifact-dir", default="")
    parser.add_argument("--docker-network-name", default="EasyAiMi")
    parser.add_argument("--dns-server", action="append", default=[])
    parser.add_argument("--scenario-timeout-seconds", type=int, default=0)
    parser.add_argument("--minimum-available-nodes", type=int, default=-1)
    parser.add_argument("--require-manifest-healthy", action="store_true")
    parser.add_argument("--require-fallback-active", action="store_true")
    parser.add_argument("--require-connector-instance-count", type=int, default=0)
    parser.add_argument("--require-stable-node-proxies", type=int, default=1)
    parser.add_argument("--confirm-unproven", action="store_true",
                        help="Recheck direct successes without a successful runtime health check before publication")
    parser.add_argument("--keep-artifacts", action="store_true")
    parser.add_argument("--skip-cleanup", action="store_true")
    parser.add_argument("--maintenance-state-owner", default="")
    args = parser.parse_args()
    if args.sources_stdin:
        load_private_sources(args, json.load(sys.stdin))
    return args


def load_private_sources(args, values):
    fields = {"subscriptions": "subscription", "proxy_uri": "proxy_uri", "fallback_subscription": "fallback_subscription"}
    if (not isinstance(values, dict) or set(values) != set(fields) | {"manifest_url"}
            or not isinstance(values["manifest_url"], str) or args.manifest_url
            or any(getattr(args, dst) or not isinstance(values[src], list)
                   or not all(isinstance(s, str) for s in values[src]) for src, dst in fields.items())):
        raise ValueError("invalid private audit sources")
    for name, target in fields.items():
        setattr(args, target, values[name])
    args.manifest_url = values["manifest_url"]


def private_probe_progress(nodes, stable, pool, best, lease, missing):
    # Only locally computed counters and booleans, never upstream error text.
    print('Runtime probes: nodes=%d stable=%d pool=%d best=%d lease=%d attempts=%d missing_refs=%d checkout_errors=%d' % (
        len(nodes), len(stable), bool(pool['ok']), bool(best['ok']), bool(lease['ok']),
        len(lease['attempts']), len(missing), sum(not a.get('lease_id') for a in lease['attempts'])),
        file=sys.stderr, flush=True)
