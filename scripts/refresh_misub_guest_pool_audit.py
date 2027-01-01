"""Isolated, private EasyProxy audit for one guest candidate batch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


class GuestRefreshError(RuntimeError):
    """Only fixed messages and non-sensitive counters may be logged by the CLI."""


def run_container_audit_batch(
    candidate_uris: list[str],
    *,
    audit_script: Path,
    image: str,
    docker_network_name: str,
    scenario_timeout_seconds: int,
    audit_id: str,
) -> list[str]:
    if not candidate_uris:
        return []
    temp_dir = tempfile.TemporaryDirectory(prefix="easyproxy-guest-audit-", ignore_cleanup_errors=True)
    work = Path(temp_dir.name)
    try:
        candidates_file = work / "candidates.private.txt"
        fd = os.open(candidates_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(candidate_uris) + "\n")

        summary_path = work / "summary.private.json"
        command = [
            sys.executable,
            str(audit_script),
            "--audit-id",
            audit_id,
            "--output-path",
            str(summary_path),
            "--artifact-dir",
            str(work / "artifacts"),
            "--docker-network-name",
            docker_network_name,
            "--scenario-timeout-seconds",
            str(scenario_timeout_seconds),
            "--confirm-unproven",
            "--minimum-available-nodes",
            "0",
            "--require-stable-node-proxies",
            "0",
        ]
        if image.strip():
            command.extend(["--image", image.strip()])
        else:
            command.append("--build-if-missing")

        env = dict(os.environ)
        env["EASYPROXY_AUDIT_PROXY_URIS_FILE"] = str(candidates_file)
        completed = subprocess.run(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=scenario_timeout_seconds + 180,
            check=False,
        )
        if summary_path.is_file():
            payload = json.loads(summary_path.read_text(encoding="utf-8"))
            if payload.get("audit_id") != audit_id:
                raise GuestRefreshError("guest audit identity mismatch")
            if completed.returncode == 0:
                uris = payload["nodes"]["stable_available_uris"]
                if (payload.get("error") or payload["compat_probe"].get("ok") is not True
                        or not isinstance(uris, list) or not all(isinstance(u, str) and u.strip() for u in uris)):
                    raise GuestRefreshError("invalid guest audit evidence")
                return uris
            nodes = payload.get("nodes") or {}
            if (completed.returncode == 1 and payload.get("failure_stage") == "validation"
                    and payload.get("error") == "proxy lease output failed across all shared probe targets"
                    and type(nodes.get("total_nodes")) is int and nodes["total_nodes"] > 0
                    and nodes.get("stable_available_count") == 0 and (payload.get("pool_probe") or {}).get("attempts")):
                return []
        raise GuestRefreshError(f"guest audit container failed (rc={completed.returncode})")
    finally:
        try:
            temp_dir.cleanup()
        except OSError:
            pass
