"""Bootstrap local HTTP proxy endpoints from existing MiSub sources for URnetwork guest collection."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import random
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Iterator
import urllib.parse

import requests
import yaml

from easyproxy_source_audit_probe import management_headers, stop_container, wait_management_ready
from easyproxy_source_audit_support import (
    build_config,
    docker_image_exists,
    get_free_port,
    get_free_port_range_start,
    load_policy,
)


PROFILE_ID = "aggregator-global"
MAX_BOOTSTRAP_NODES = 50


def fetch_manifest_bootstrap_uris(pages_origin: str, manifest_token: str, limit: int = MAX_BOOTSTRAP_NODES) -> list[str]:
    origin = pages_origin.rstrip("/")
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme != "https" or not parsed.netloc or not manifest_token:
        return []
    session = requests.Session()
    session.trust_env = False
    try:
        resp = session.get(
            f"{origin}/api/manifest/{PROFILE_ID}",
            headers={
                "Origin": f"{parsed.scheme}://{parsed.netloc}",
                "Authorization": f"Bearer {manifest_token}",
                "Cache-Control": "no-cache",
            },
            timeout=25,
            allow_redirects=False,
        )
        if resp.status_code != 200:
            return []
        sources = (resp.json() or {}).get("sources") or []
        runtime_uris: list[str] = []
        other_uris: list[str] = []
        seen: set[str] = set()
        for row in sources:
            if not isinstance(row, dict) or row.get("kind") != "proxy_uri" or row.get("enabled") is False:
                continue
            uri = str(row.get("input") or "").strip()
            if not uri or uri in seen:
                continue
            seen.add(uri)
            if str(row.get("id") or "").startswith("proxy_runtime_node_"):
                runtime_uris.append(uri)
            else:
                other_uris.append(uri)
        random.shuffle(runtime_uris)
        random.shuffle(other_uris)
        return (runtime_uris + other_uris)[: max(1, limit)]
    except Exception:
        return []
    finally:
        session.close()


@contextmanager
def bootstrap_collect_proxies(
    *,
    pages_origin: str,
    manifest_token: str,
    image: str,
    explicit_proxy: str = "",
) -> Iterator[list[str]]:
    """Yield upstream HTTP proxy URLs for URnetwork signup rotation, cleaning up any helper container."""
    if explicit_proxy.strip():
        print(json.dumps({"stage": "guest-bootstrap", "result": "configured"}), flush=True)
        yield [explicit_proxy.strip()]
        return

    seed_uris = fetch_manifest_bootstrap_uris(pages_origin, manifest_token)
    effective_image = image.strip()
    if not seed_uris or not effective_image or not shutil.which("docker") or not docker_image_exists(effective_image):
        result = "no_manifest_seeds" if not seed_uris else "helper_unavailable"
        print(json.dumps({"stage": "guest-bootstrap", "result": result}), flush=True)
        yield [""]
        return

    temp_dir = tempfile.TemporaryDirectory(prefix="easyproxy-guest-bootstrap-", ignore_cleanup_errors=True)
    work = Path(temp_dir.name)
    config_path = work / "config.yaml"
    data_dir = work / "data"
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    container_name = f"easyproxy-guest-bootstrap-{secrets.token_hex(6)}"

    def start() -> tuple[list[str], str]:
        policy = load_policy()
        mgmt_port = get_free_port()
        pool_port = get_free_port()
        multi_port_base = get_free_port_range_start(36000 + random.randint(0, 15) * 100, len(seed_uris) + 2)
        mgmt_password = secrets.token_urlsafe(32)
        cfg = build_config(
            policy,
            manifest_url="",
            manifest_token="",
            management_password=mgmt_password,
            subscriptions=[],
            proxy_uris=seed_uris,
            fallback_subscriptions=[],
            detour_source_refs=[],
            connectors=[],
            multi_port_base=multi_port_base,
        )
        cfg["subscription_refresh"]["enabled"] = False
        use_host_net = sys.platform.startswith("linux")
        if use_host_net:
            cfg["listener"]["address"] = "127.0.0.1"
            cfg["listener"]["port"] = pool_port
            cfg["multi_port"]["address"] = "127.0.0.1"
            cfg["management"]["listen"] = f"127.0.0.1:{mgmt_port}"

        fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))

        docker_cmd = [
            "docker", "run", "-d", "--name", container_name,
            "--env", "EASY_PROXY_RUN_AS_ROOT=1",
            "-v", f"{data_dir.resolve()}:/var/lib/easyproxy",
            "-v", f"{config_path.resolve()}:/var/lib/easyproxy/config/config.yaml",
        ]
        if use_host_net:
            docker_cmd.extend(["--network", "host"])
        else:
            multi_end = multi_port_base + len(seed_uris) - 1
            docker_cmd.extend([
                "-p", f"127.0.0.1:{mgmt_port}:29888",
                "-p", f"127.0.0.1:{multi_port_base}-{multi_end}:{multi_port_base}-{multi_end}",
            ])
        docker_cmd.append(effective_image)

        started = subprocess.run(docker_cmd, capture_output=True, text=True, timeout=30, check=False)
        if started.returncode != 0:
            return [""], "startup_failed"

        base_url = f"http://127.0.0.1:{mgmt_port}"
        wait_management_ready(base_url, 25, mgmt_password, container_name=container_name)
        proxy_urls: list[str] = []
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            resp = requests.get(f"{base_url}/api/nodes", headers=management_headers(mgmt_password), timeout=10)
            if resp.status_code == 200:
                raw_nodes = (resp.json() or {}).get("nodes") or []
                if raw_nodes:
                    ordered = sorted(raw_nodes, key=lambda n: (0 if n.get("available") is True else 1))
                    proxy_urls = [
                        f"http://127.0.0.1:{int(n['port'])}"
                        for n in ordered
                        if int(n.get("port") or 0) > 0 and not n.get("blacklisted")
                    ]
                    if proxy_urls:
                        break
            time.sleep(1.5)
        return [""] + proxy_urls, "ready" if proxy_urls else "no_listeners"

    try:
        try:
            proxies, result = start()
        except Exception:
            proxies, result = [""], "setup_error"
        print(json.dumps({"stage": "guest-bootstrap", "result": result}), flush=True)
        # Only setup may fall back. Never intercept an audit/collection exception
        # thrown into the generator by the caller, or yield a second time.
        yield proxies
    finally:
        stop_container(container_name)
        config_path.unlink(missing_ok=True)
        try:
            temp_dir.cleanup()
        except OSError:
            pass
