#!/usr/bin/env python3
"""Replenish 25 HTTPS (enable_wg=False) + 25 WireGuard (enable_wg=True) audited guest nodes and sync to MiSub."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.parse

import requests


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from easyproxy_guest_bootstrap import bootstrap_collect_proxies  # noqa: E402
from urnetwork_guest_collect import GuestCandidate, GuestProxyRotator, collect_candidates_batch  # noqa: E402


PROFILE_ID = "aggregator-global"
GUEST_PREFIX = "proxy_guest_node"
GUEST_MANAGED_BY = "easyproxy_guest_sources"
GUEST_GROUP = "Managed Guest Proxies"
CONTROL_KEY = "_sba/control-v1.json"


def _uri_identity(uri: str) -> str:
    parsed = urllib.parse.urlsplit(uri.strip())
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    canonical_query = urllib.parse.urlencode(sorted(query))
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, canonical_query, ""))


def _is_guest_id(source_id: str) -> bool:
    return re.fullmatch(r"proxy_guest_node_\d+", str(source_id or "").strip()) is not None


def build_guest_source(uri: str, index: int, audit_id: str) -> dict[str, Any]:
    source_id = f"{GUEST_PREFIX}_{index}"
    fragment = urllib.parse.unquote(urllib.parse.urlsplit(uri).fragment).strip()
    display_name = fragment or source_id
    mode_label = "WireGuard" if uri.lower().startswith("wireguard://") else "HTTPS"
    return {
        "id": source_id,
        "kind": "proxy_uri",
        "name": display_name,
        "enabled": True,
        "group": GUEST_GROUP,
        "notes": f"Verified by EasyProxy guest audit ({mode_label}).",
        "input": uri,
        "url": uri,
        "probe_status": "verified",
        "detected_kind": "proxy_uri",
        "last_probe_at": audit_id,
        "probe_message": "Verified by shared EasyProxy runtime audit.",
        "probe_input": uri,
        "options": {
            "managed_by": GUEST_MANAGED_BY,
            "source_role": "guest_effective_proxy",
            "sync_managed": True,
        },
    }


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
            if completed.returncode == 0:
                uris = ((payload.get("nodes") or {}).get("stable_available_uris")) or []
                return [str(u).strip() for u in uris if str(u).strip()]
            if payload.get("failure_stage") in ("validation", "lease-probe", "pool-probe"):
                return []
        raise RuntimeError(f"guest audit container failed (rc={completed.returncode})")
    finally:
        try:
            temp_dir.cleanup()
        except OSError:
            pass


def replenish_verified_guest_pools(
    *,
    std_target: int = 25,
    wg_target: int = 25,
    max_rounds: int = 8,
    overfetch_ratio: float = 1.35,
    country_codes: list[str] | None = None,
    strong_privacy_required: bool = False,
    proxy: str = "",
    rotator: GuestProxyRotator | None = None,
    collect_fn: Any = collect_candidates_batch,
    audit_fn: Any = None,
) -> tuple[list[str], list[str], dict[str, int]]:
    """Loop collect -> real container audit -> discard bad -> replenish until std_target + wg_target are met."""
    if std_target < 0 or wg_target < 0 or (std_target == 0 and wg_target == 0):
        raise ValueError("targets must be non-negative and not both zero")
    if audit_fn is None:
        raise ValueError("audit_fn is required")

    if rotator is None and collect_fn is collect_candidates_batch:
        rotator = GuestProxyRotator([proxy.strip()])

    std_verified: list[str] = []
    wg_verified: list[str] = []
    seen_collect_keys: set[str] = set()
    seen_verified_identities: set[str] = set()
    stats = {"rounds": 0, "std_collected": 0, "wg_collected": 0, "discarded": 0, "wg_fallback_to_std": 0}
    effective_std_target = std_target
    effective_wg_target = wg_target

    for round_idx in range(1, max_rounds + 1):
        if rotator is not None and rotator.wg_unavailable_on_free_tier and len(wg_verified) < effective_wg_target:
            shifted = effective_wg_target - len(wg_verified)
            effective_std_target += shifted
            effective_wg_target = len(wg_verified)
            stats["wg_fallback_to_std"] += shifted

        need_std = max(0, effective_std_target - len(std_verified))
        need_wg = max(0, effective_wg_target - len(wg_verified))
        if need_std == 0 and need_wg == 0:
            break

        stats["rounds"] = round_idx
        batch_candidates: list[GuestCandidate] = []
        extra_kwargs: dict[str, Any] = {"rotator": rotator} if rotator is not None else {}

        if need_wg > 0:
            ask_wg = max(5, math.ceil(need_wg * overfetch_ratio))
            got_wg = collect_fn(
                count=ask_wg,
                enable_wg=True,
                strong_privacy_required=strong_privacy_required,
                country_codes=country_codes,
                proxy=proxy,
                seen_keys=seen_collect_keys,
                sequence_offset=stats["wg_collected"],
                **extra_kwargs,
            )
            for item in got_wg:
                seen_collect_keys.add(item.dedupe_key)
                if item.enable_wg:
                    stats["wg_collected"] += 1
                else:
                    stats["std_collected"] += 1
            batch_candidates.extend(got_wg)

            if rotator is not None and rotator.wg_unavailable_on_free_tier and len(wg_verified) < effective_wg_target:
                shifted = effective_wg_target - len(wg_verified)
                effective_std_target += shifted
                effective_wg_target = len(wg_verified)
                stats["wg_fallback_to_std"] += shifted
                need_std = max(0, effective_std_target - len(std_verified))

        if need_std > 0:
            ask_std = max(5, math.ceil(need_std * overfetch_ratio))
            got_std = collect_fn(
                count=ask_std,
                enable_wg=False,
                strong_privacy_required=strong_privacy_required,
                country_codes=country_codes,
                proxy=proxy,
                seen_keys=seen_collect_keys,
                sequence_offset=stats["std_collected"],
                **extra_kwargs,
            )
            for item in got_std:
                seen_collect_keys.add(item.dedupe_key)
            stats["std_collected"] += len(got_std)
            batch_candidates.extend(got_std)

        if not batch_candidates:
            if rotator is not None and not rotator.has_available_capacity():
                break
            continue

        candidate_by_identity = {_uri_identity(c.uri): c for c in batch_candidates}
        passing_uris = audit_fn([c.uri for c in batch_candidates], round_idx)
        passed_identities: set[str] = set()

        for raw_uri in passing_uris:
            ident = _uri_identity(raw_uri)
            passed_identities.add(ident)
            if ident in seen_verified_identities:
                continue
            original = candidate_by_identity.get(ident)
            final_uri = original.uri if original is not None else raw_uri
            is_wg = final_uri.lower().startswith("wireguard://")
            if is_wg and len(wg_verified) < effective_wg_target:
                wg_verified.append(final_uri)
                seen_verified_identities.add(ident)
            elif not is_wg and len(std_verified) < effective_std_target:
                std_verified.append(final_uri)
                seen_verified_identities.add(ident)

        stats["discarded"] += sum(1 for ident in candidate_by_identity if ident not in passed_identities)

    return std_verified, wg_verified, stats


def wait_for_sba_writer_idle(
    *,
    account_id: str,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    wait_seconds: int = 180,
) -> str:
    """Read R2 _sba/control-v1.json to confirm writer is idle and return active sourceSha."""
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name="auto",
        config=Config(retries={"max_attempts": 2, "mode": "standard"}, connect_timeout=10, read_timeout=30),
    )
    deadline = time.monotonic() + max(0, wait_seconds)
    try:
        while True:
            resp = client.get_object(Bucket=bucket, Key=CONTROL_KEY)
            body = json.loads(resp["Body"].read().decode("utf-8"))
            if body.get("retired") is True:
                raise RuntimeError("SBA instance is retired")
            active = body.get("active") or {}
            source_sha = str(active.get("sourceSha") or "").strip()
            if not re.fullmatch(r"[a-f0-9]{40}", source_sha):
                raise RuntimeError("SBA control state has no committed active sourceSha")
            if body.get("writer") is None:
                return source_sha
            if time.monotonic() >= deadline:
                raise RuntimeError("SBA writer is currently held by another lifecycle operation; aborting guest sync")
            time.sleep(15)
    finally:
        client.close()


def compute_guest_sync_payload(
    *,
    before: dict[str, list[dict[str, Any]]],
    verified_uris: list[str],
    source_sha: str,
    audit_id: str,
    operation_id: str | None = None,
) -> dict[str, Any]:
    op_id = operation_id or secrets.token_hex(16)
    old_subs = before["subscriptions"]
    old_profiles = before["profiles"]

    guest_rows = [build_guest_source(uri, idx, audit_id) for idx, uri in enumerate(verified_uris, start=1)]
    old_sub_map = {row["id"]: row for row in old_subs if _is_guest_id(row.get("id", ""))}
    new_sub_map = {row["id"]: row for row in guest_rows}
    sub_diff = {
        "added": [row for row in guest_rows if row["id"] not in old_sub_map],
        "updated": [row for row in guest_rows if row["id"] in old_sub_map and row != old_sub_map[row["id"]]],
        "removed": [sid for sid in old_sub_map if sid not in new_sub_map],
    }

    existing_idx = next(
        (i for i, row in enumerate(old_profiles) if row.get("customId") == PROFILE_ID or row.get("id") in (PROFILE_ID, "aggregator_global")),
        -1,
    )
    guest_ids = [row["id"] for row in guest_rows]
    if existing_idx >= 0:
        target_profile = copy.deepcopy(old_profiles[existing_idx])
        if target_profile.get("enabled", True) is not True:
            raise RuntimeError("aggregator-global profile is disabled")
        preserved_non_guest = [sid for sid in (target_profile.get("manualNodes") or []) if not _is_guest_id(sid)]
        merged_manual: list[str] = []
        for sid in preserved_non_guest + guest_ids:
            if sid and sid not in merged_manual:
                merged_manual.append(sid)
        target_profile["manualNodes"] = merged_manual
        target_profile["subscriptions"] = []
        profile_diff = {"added": [], "updated": [target_profile], "removed": []}
    else:
        target_profile = {
            "id": "aggregator_global",
            "customId": PROFILE_ID,
            "name": "Aggregator Global",
            "enabled": True,
            "isPublic": False,
            "expiresAt": "",
            "subscriptions": [],
            "manualNodes": guest_ids,
            "options": {
                "managed_by": "easyproxy_runtime_profile",
                "sync_managed": True,
                "source_role": "runtime_effective_profile",
            },
        }
        profile_diff = {"added": [target_profile], "updated": [], "removed": []}

    return {
        "operationId": op_id,
        "sourceSha": source_sha,
        "before": {"subscriptions": old_subs, "profiles": old_profiles},
        "diff": {"subscriptions": sub_diff, "profiles": profile_diff},
    }


def sync_verified_guest_nodes_to_misub(
    *,
    pages_origin: str,
    admin_password: str,
    manifest_token: str,
    source_sha: str,
    verified_uris: list[str],
    audit_id: str,
    max_cas_attempts: int = 3,
) -> dict[str, Any]:
    origin = pages_origin.rstrip("/")
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("pages_origin must be an HTTPS origin")

    session = requests.Session()
    session.trust_env = False
    headers = {"Origin": f"{parsed.scheme}://{parsed.netloc}", "Cache-Control": "no-cache"}
    try:
        login_resp = session.post(f"{origin}/api/login", json={"password": admin_password}, headers=headers, timeout=30, allow_redirects=False)
        if login_resp.status_code != 200 or login_resp.json().get("success") is not True:
            raise RuntimeError(f"MiSub login failed (HTTP {login_resp.status_code})")

        for attempt in range(1, max_cas_attempts + 1):
            export_resp = session.post(
                f"{origin}/api/backup/export",
                json={"scope": "dataAndSettings"},
                headers=headers,
                timeout=60,
                allow_redirects=False,
            )
            export_resp.raise_for_status()
            export_data = ((export_resp.json() or {}).get("exportData") or {}).get("data") or {}
            before = {
                "subscriptions": list(export_data.get("subscriptions") or []),
                "profiles": list(export_data.get("profiles") or []),
            }
            payload = compute_guest_sync_payload(
                before=before,
                verified_uris=verified_uris,
                source_sha=source_sha,
                audit_id=audit_id,
            )
            save_resp = session.post(
                f"{origin}/api/sba/guest-sync",
                json=payload,
                headers=headers,
                timeout=60,
                allow_redirects=False,
            )
            if save_resp.status_code == 409 and attempt < max_cas_attempts:
                time.sleep(2 * attempt)
                continue
            if save_resp.status_code != 200 or (save_resp.json() or {}).get("success") is not True:
                raise RuntimeError(f"MiSub guest-sync failed (HTTP {save_resp.status_code})")
            break

        manifest_resp = session.get(
            f"{origin}/api/manifest/{PROFILE_ID}",
            headers={**headers, "Authorization": f"Bearer {manifest_token}"},
            timeout=45,
            allow_redirects=False,
        )
        manifest_resp.raise_for_status()
        manifest = manifest_resp.json() or {}
        if manifest.get("success") is not True:
            raise RuntimeError("MiSub manifest verification failed")
        sources = manifest.get("sources") or []
        guest_in_manifest = [row for row in sources if _is_guest_id(row.get("id", ""))]
        agg_in_manifest = [row for row in sources if str(row.get("id", "")).startswith("proxy_runtime_node_")]
        conn_in_manifest = [row for row in sources if row.get("kind") == "connector"]
        if len(guest_in_manifest) != len(verified_uris):
            manifest_inputs = {str(row.get("input") or "") for row in sources}
            if not all(uri in manifest_inputs for uri in verified_uris):
                raise RuntimeError(
                    f"manifest guest count mismatch: expected {len(verified_uris)}, observed {len(guest_in_manifest)}"
                )
        return {
            "guest_nodes": len(guest_in_manifest),
            "agg_runtime_nodes": len(agg_in_manifest),
            "connectors": len(conn_in_manifest),
            "total_manifest_sources": len(sources),
        }
    finally:
        session.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Harvest, audit, and sync 25 HTTPS + 25 WireGuard URnetwork guest nodes into MiSub.")
    parser.add_argument("--std-target", type=int, default=25, help="Target verified nodes with FORCE_ENABLE_WG=False")
    parser.add_argument("--wg-target", type=int, default=25, help="Target verified nodes with FORCE_ENABLE_WG=True")
    parser.add_argument("--max-rounds", type=int, default=8, help="Maximum replenish + container audit rounds")
    parser.add_argument("--country-codes", default="", help="Optional comma-separated country codes, e.g. US,JP,SG,DE")
    parser.add_argument("--strong-privacy", action="store_true")
    parser.add_argument("--allow-partial", action="store_true", help="Sync verified nodes even if 25+25 target was not fully reached")
    parser.add_argument("--image", default="", help="Prebuilt EasyProxy Docker image with wireguard support")
    parser.add_argument("--docker-network-name", default="")
    parser.add_argument("--scenario-timeout-seconds", type=int, default=240)
    parser.add_argument("--pages-origin", default="")
    parser.add_argument("--source-sha", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    sba_config_raw = os.environ.get("EASYPROXY_SBA_CONFIG", "").strip()
    sba_config = json.loads(sba_config_raw) if sba_config_raw else {}

    pages_name = str(sba_config.get("pagesName") or "").strip()
    pages_origin = args.pages_origin.strip() or (f"https://{pages_name}.pages.dev" if pages_name else os.environ.get("MISUB_PUBLIC_URL", "").strip())
    if not pages_origin:
        raise RuntimeError("pages_origin / EASYPROXY_SBA_CONFIG.pagesName is required")

    admin_password = os.environ.get("EASYPROXY_MISUB_ADMIN_PASSWORD") or os.environ.get("MISUB_ADMIN_PASSWORD") or ""
    manifest_token = os.environ.get("EASYPROXY_MANIFEST_TOKEN") or os.environ.get("MISUB_MANIFEST_TOKEN") or ""
    if not admin_password or not manifest_token:
        raise RuntimeError("MiSub admin password and manifest token are required in environment")

    source_sha = args.source_sha.strip()
    r2_ak = os.environ.get("EASYPROXY_R2_ACCESS_KEY_ID", "").strip()
    r2_sk = os.environ.get("EASYPROXY_R2_SECRET_ACCESS_KEY", "").strip()
    account_id = str(sba_config.get("accountId") or os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    bucket_name = str(sba_config.get("bucketName") or "").strip()

    if account_id and bucket_name and r2_ak and r2_sk:
        active_sha = wait_for_sba_writer_idle(
            account_id=account_id,
            bucket=bucket_name,
            access_key_id=r2_ak,
            secret_access_key=r2_sk,
        )
        if source_sha and source_sha != active_sha:
            raise RuntimeError("supplied --source-sha does not match committed SBA active sourceSha")
        source_sha = active_sha

    if not re.fullmatch(r"[a-f0-9]{40}", source_sha):
        raise RuntimeError("exact 40-hex sourceSha is required via SBA R2 control or --source-sha")

    country_codes = [c.strip().upper() for c in args.country_codes.split(",") if c.strip()] or None
    upstream_proxy = os.environ.get("EASYPROXY_GUEST_COLLECT_PROXY", "").strip()
    run_tag = time.strftime("%Y%m%d-%H%M%S")
    audit_script = REPO_ROOT / "scripts" / "easyproxy_source_audit.py"

    def _audit_batch(uris: list[str], round_idx: int) -> list[str]:
        return run_container_audit_batch(
            uris,
            audit_script=audit_script,
            image=args.image,
            docker_network_name=args.docker_network_name,
            scenario_timeout_seconds=args.scenario_timeout_seconds,
            audit_id=f"guest-{run_tag}-r{round_idx}",
        )

    with bootstrap_collect_proxies(
        pages_origin=pages_origin,
        manifest_token=manifest_token,
        image=args.image,
        explicit_proxy=upstream_proxy,
    ) as seed_proxies:
        rotator = GuestProxyRotator(seed_proxies)
        std_verified, wg_verified, stats = replenish_verified_guest_pools(
            std_target=args.std_target,
            wg_target=args.wg_target,
            max_rounds=args.max_rounds,
            country_codes=country_codes,
            strong_privacy_required=args.strong_privacy,
            proxy=upstream_proxy,
            rotator=rotator,
            audit_fn=_audit_batch,
        )

    total_target = args.std_target + args.wg_target
    if stats.get("wg_fallback_to_std", 0) > 0:
        incomplete = len(std_verified) + len(wg_verified) < total_target
    else:
        incomplete = len(std_verified) < args.std_target or len(wg_verified) < args.wg_target
    if incomplete and not args.allow_partial:
        raise RuntimeError(
            f"replenishment did not reach full target within {stats['rounds']} rounds: "
            f"std={len(std_verified)}/{args.std_target}, wg={len(wg_verified)}/{args.wg_target}"
        )

    combined = std_verified + wg_verified
    if not combined:
        raise RuntimeError("0 verified guest nodes available; refusing to overwrite existing guest pool")

    # Re-verify SBA writer is still idle right before touching MiSub D1.
    if account_id and bucket_name and r2_ak and r2_sk:
        latest_sha = wait_for_sba_writer_idle(
            account_id=account_id,
            bucket=bucket_name,
            access_key_id=r2_ak,
            secret_access_key=r2_sk,
        )
        if latest_sha != source_sha:
            raise RuntimeError("SBA active release changed during guest audit; aborting stale sync")

    audit_stamp = f"guest-{hashlib.sha256(('|'.join(combined)).encode('utf-8')).hexdigest()[:16]}"
    sync_summary = sync_verified_guest_nodes_to_misub(
        pages_origin=pages_origin,
        admin_password=admin_password,
        manifest_token=manifest_token,
        source_sha=source_sha,
        verified_uris=combined,
        audit_id=audit_stamp,
    )

    safe_report = {
        "ok": True,
        "std_verified": len(std_verified),
        "wg_verified": len(wg_verified),
        "total_guest_verified": len(combined),
        "rounds": stats["rounds"],
        "discarded_candidates": stats["discarded"],
        "wg_fallback_to_std": stats.get("wg_fallback_to_std", 0),
        "manifest": sync_summary,
    }
    print(json.dumps(safe_report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"EASYPROXY_GUEST_REFRESH_FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
