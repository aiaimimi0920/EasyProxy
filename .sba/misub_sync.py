"""同一套件许可内单次保存审计节点和 ECH 入口；仅允许只读核验，不重试、不调用 Cron。"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
from pathlib import Path
import re
from urllib.parse import unquote_plus, urlsplit

import requests

from aggregator_publish import Candidate, PublicArtifacts, validated_audit
from cloudflare_http import decode_object, secure_session
from coordination import Coordinator, Permit
from deadline import ExecutionDeadline


PROFILE = "aggregator-global"
RUNTIME_PREFIX = "proxy_runtime_node"
GUEST_PREFIX = "proxy_guest_node"
ECH_PREFIX = "conn_ech_workers_pref"
MAX_BYTES = 16 * 1024 * 1024


class MiSubError(RuntimeError):
    """Only safe error codes leave the adapter."""


class LostResponse(MiSubError):
    """Only transport ambiguity, not a redirect, conflict or server rejection."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise MiSubError("EASYPROXY_SBA_MISUB_" + code)


def credential(value) -> bool:
    return (isinstance(value, str) and 0 < len(value.encode("utf-8")) <= 512
            and value != "verification-not-applicable" and all(ord(char) >= 32 and ord(char) != 127 for char in value))


class MiSubAPI:
    def __init__(self, project: str, admin_password: str, manifest_token: str):
        require(isinstance(project, str) and re.fullmatch(r"[a-z][a-z0-9-]{1,57}[a-z0-9]", project) is not None, "IDENTITY")
        require(credential(admin_password) and credential(manifest_token), "CREDENTIALS")
        # Management secrets never follow mutable custom DNS. The upstream CSRF
        # middleware accepts the request's own origin, independently of public URLs.
        self.origin = "https://" + project + ".pages.dev"
        self.session = secure_session()
        self.manifest_token = manifest_token
        try:
            require(self.request("POST", "/api/login", {"password": admin_password}).get("success") is True, "LOGIN_UNKNOWN")
        except Exception:
            self.session.close()
            raise

    def request(self, method: str, path: str, body=None) -> dict:
        require((method, path) in {("POST", "/api/login"), ("POST", "/api/backup/export"),
                                  ("POST", "/api/sba/managed-sync"), ("POST", "/api/sba/guest-sync"),
                                  ("GET", "/api/settings"), ("GET", "/api/manifest/" + PROFILE)}, "PATH")
        headers = {"Origin": self.origin, "Cache-Control": "no-cache"}
        if path.startswith("/api/manifest/"):
            headers["Authorization"] = "Bearer " + self.manifest_token
        try:
            with self.session.request(method, self.origin + path, json=body, headers=headers,
                                      timeout=(10, 60), allow_redirects=False, stream=True) as response:
                if path == "/api/login" and response.status_code in (401, 403):
                    require(False, "LOGIN_DENIED")
                if path == "/api/sba/guest-sync" and response.status_code == 409:
                    require(False, "CONCURRENT_EDIT")
                require(response.status_code == 200, "REQUEST_UNKNOWN")
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    require(len(raw) <= MAX_BYTES, "RESPONSE_UNKNOWN")
                value = decode_object(bytes(raw), require)
                require(value.get("success") is not False, "REQUEST_UNKNOWN")
                return value
        except ExecutionDeadline:
            raise
        except (requests.RequestException, OSError):
            error = LostResponse if path == "/api/sba/managed-sync" else MiSubError
            raise error("EASYPROXY_SBA_MISUB_REQUEST_UNKNOWN") from None

    def snapshot(self) -> dict:
        # The approved upstream export handler only reads business collections.
        # /api/data is deliberately forbidden: it may migrate IDs/tokens and run scheduled tasks.
        response = self.request("POST", "/api/backup/export", {"scope": "dataAndSettings"})
        value = response.get("exportData")
        require(response.get("success") is True and type(value) is dict and value.get("version") == 1
                and value.get("app") == "MiSub" and value.get("type") == "misub-backup"
                and value.get("scope") == "dataAndSettings" and type(value.get("source")) is dict
                and value["source"].get("storageType") == "d1" and type(value.get("data")) is dict, "SNAPSHOT")
        data = value["data"]
        require(set(data) == {"subscriptions", "profiles", "settings", "ruleTemplates"}
                and type(data["settings"]) is dict and type(data["ruleTemplates"]) is list, "SNAPSHOT")
        for key in ("subscriptions", "profiles"):
            rows = data[key]
            require(type(rows) is list and all(type(row) is dict and isinstance(row.get("id"), str) and row["id"] for row in rows)
                    and len({row["id"] for row in rows}) == len(rows), "SNAPSHOT")
        return data

    def close(self):
        self.session.close()


def _module(root: Path, name: str):
    path = root / "scripts" / (name + ".py")
    require(path.is_file() and not path.is_symlink() and path.resolve(strict=True) == path, "SOURCE")
    spec = importlib.util.spec_from_file_location("sba_" + name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _managed(row: dict) -> bool:
    return re.fullmatch(r"(?:proxy_runtime_node|conn_ech_workers_pref)_\d+", row["id"]) is not None


def _guest_verified_ids(sources: list[dict], existing_profile: dict | None, runtime_uris: set[str]) -> list[str]:
    valid = {
        row["id"]: row
        for row in sources
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and re.fullmatch(r"proxy_guest_node_\d+", row["id"]) is not None
        and row.get("kind") == "proxy_uri"
        and row.get("enabled") is True
        and row.get("probe_status") == "verified"
        and row.get("detected_kind") == "proxy_uri"
        and isinstance(row.get("input"), str)
        and row["input"]
        and row.get("input") == row.get("url")
        and row["input"] not in runtime_uris
        and (row.get("options") or {}).get("managed_by") == "easyproxy_guest_sources"
    }
    if not valid:
        return []
    ordered: list[str] = []
    seen_inputs = set(runtime_uris)
    for sid in (existing_profile or {}).get("manualNodes") or []:
        if sid in valid and valid[sid]["input"] not in seen_inputs:
            ordered.append(sid)
            seen_inputs.add(valid[sid]["input"])
    for sid in sorted(valid, key=lambda key: int(key.rsplit("_", 1)[1])):
        if valid[sid]["input"] not in seen_inputs:
            ordered.append(sid)
            seen_inputs.add(valid[sid]["input"])
    return ordered


def _fresh_guest(row: dict, generated_at: str) -> bool:
    # Use the same manifest instant as Pages, even when the quota checks span the cutoff.
    stamp = row.get("last_probe_at")
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
        return False
    try:
        verified = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    try:
        generated = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        require(abs(datetime.now(timezone.utc) - generated) <= timedelta(minutes=5), "MANIFEST_UNKNOWN")
    except (AttributeError, TypeError, ValueError):
        raise MiSubError("EASYPROXY_SBA_MISUB_MANIFEST_UNKNOWN") from None
    return (row.get("probe_input") == row.get("input") and row.get("probe_status") == "verified"
            and row.get("detected_kind") == "proxy_uri" and row.get("url") == row.get("input")
            and timedelta(0) <= generated - verified < timedelta(hours=24))


def quota_filtered_expected(expected: dict, baseline: dict, manifest: dict) -> dict:
    """按生产 manifest 的同一时刻复核 Guest 时效和带来源标记的 Runtime 配额。"""
    guarded = {row["id"]: row for row in baseline["subscriptions"] if row.get("kind") == "subscription"
               and (row.get("options") or {}).get("trafficQuota", {}).get("enabled") is True}
    statuses = manifest.get("traffic_quota", [] if not guarded else None)
    require(type(statuses) is list and len(statuses) == len(guarded)
            and {row.get("id") for row in statuses if type(row) is dict} == set(guarded), "QUOTA_UNKNOWN")
    allowed = {hashlib.sha256(row["id"].encode("utf-8")).hexdigest(): row.get("enabled") is True
               for row in baseline["subscriptions"] if row.get("kind") == "subscription" and row["id"] not in guarded}
    for row in statuses:
        require(type(row.get("effectiveEnabled")) is bool and row.get("status") in
                ("available", "exhausted", "unknown", "manual-disabled"), "QUOTA_UNKNOWN")
        require(row["effectiveEnabled"] == (row["status"] == "available"), "QUOTA_UNKNOWN")
        allowed[hashlib.sha256(row["id"].encode("utf-8")).hexdigest()] = row["effectiveEnabled"]
    def retained(row):
        if (row.get("kind") == "proxy_uri" and re.fullmatch(r"proxy_guest_node_[0-9]+", row["id"])
                and (row.get("options") or {}).get("managed_by") == "easyproxy_guest_sources"):
            return _fresh_guest(row, manifest.get("generated_at"))
        if row.get("kind") != "proxy_uri" or re.fullmatch(r"proxy_runtime_node_\d+", row["id"]) is None or (
                row.get("options") or {}).get("managed_by") != "easyproxy_runtime_sources":
            return True
        name = unquote_plus(urlsplit(row.get("input", "")).fragment)
        match = re.match(r"^\[epq:([a-f0-9]{64}(?:,[a-f0-9]{64})*)\]", name)
        return not match or all(allowed.get(key) is True for key in match[1].split(","))
    return {identity: row for identity, row in expected.items() if retained(row)}


def _diff(before: list[dict], after: list[dict]) -> dict:
    old, new = {row["id"]: row for row in before}, {row["id"]: row for row in after}
    return {"added": [row for row in after if row["id"] not in old],
            "updated": [row for row in after if row["id"] in old and row != old[row["id"]]],
            "removed": [row["id"] for row in before if row["id"] not in new]}


def desired_state(root: Path, baseline: dict, uris: list[str], ech_origin: str, ech_token: str, audit_id: str) -> dict:
    runtime, ech = (_module(root, name) for name in ("sync-misub-runtime-sources", "sync-misub-ech-profile"))
    sources, profiles = baseline["subscriptions"], baseline["profiles"]
    retained = [copy.deepcopy(row) for row in sources if not _managed(row)]
    connector_sources = [row for row in sources if row["id"].startswith(ECH_PREFIX + "_")]
    _, existing_ips = ech.normalize_existing_sources(connector_sources, ECH_PREFIX)
    connectors = ech.build_sources(ech_origin, ech_token, existing_ips, "http", ECH_PREFIX,
                                   "ECH Worker Preferred", "ECH Connectors", "Preferred Cloudflare entry IP")
    nodes = [runtime.build_runtime_source(uri, f"{RUNTIME_PREFIX}_{index}", "Managed Runtime Proxies",
                                         "Managed by the approved EasyProxy source audit.", audit_id)
             for index, uri in enumerate(uris, 1)]
    index, old = runtime.find_profile(profiles, [PROFILE])
    require(old is None or old.get("enabled", True) is True, "PROFILE_DISABLED")
    profile = copy.deepcopy(old or {})
    # Preserve user fields, public visibility, expiry, verified guest nodes and non-managed connectors.
    guest_node_ids = _guest_verified_ids(retained, old, set(uris))
    other_connectors = runtime.resolve_connector_node_ids(settings=baseline["settings"], existing_profile=old, sources=retained)
    manual_nodes = runtime.normalize_string_array([row["id"] for row in nodes] + guest_node_ids + [row["id"] for row in connectors] + other_connectors)
    profile.update(id=(old or {}).get("id", PROFILE.replace("-", "_")), customId=PROFILE,
                   name=(old or {}).get("name", "Aggregator Global"), enabled=True, subscriptions=[],
                   manualNodes=manual_nodes,
                   isPublic=(old or {}).get("isPublic", False), expiresAt=(old or {}).get("expiresAt", ""))
    profile["options"] = {**(profile.get("options") or {}), "managed_by": "easyproxy_runtime_profile",
                          "sync_managed": True, "source_role": "runtime_effective_profile"}
    result = copy.deepcopy(baseline)
    result["subscriptions"] = retained + nodes + connectors
    if index < 0:
        result["profiles"].append(profile)
    else:
        result["profiles"][index] = profile
    require(len({row["id"] for row in result["subscriptions"]}) == len(result["subscriptions"]), "IDENTITY")
    return result


def _preserved(baseline: dict, expected: dict, actual: dict):
    require(expected["settings"] == actual["settings"] and expected["ruleTemplates"] == actual["ruleTemplates"], "DATA_DRIFT_UNKNOWN")
    for key in ("subscriptions", "profiles"):
        wanted, observed = {row["id"]: row for row in expected[key]}, {row["id"]: row for row in actual[key]}
        require(set(wanted) == set(observed), "DATA_DRIFT_UNKNOWN")
        for identity, row in wanted.items():
            # Upstream assigns sortIndex and normalizes source/profile defaults.
            # Existing unmanaged rows must otherwise remain byte-for-byte equivalent.
            seen = observed[identity]
            require(all(seen.get(field) == value for field, value in row.items() if field != "sortIndex"), "DATA_DRIFT_UNKNOWN")
        for row in baseline[key]:
            if key == "subscriptions" and not _managed(row) or key == "profiles" and row == wanted.get(row["id"]):
                require(observed.get(row["id"]) == row, "DATA_DRIFT_UNKNOWN")


def check_settings(api):
    settings = api.request("GET", "/api/settings")
    require(not (settings.get("BotToken") and settings.get("ChatID")), "NOTIFICATIONS_ENABLED")
    sync = settings.get("aggregatorSync") or {}
    require(type(sync) is dict and (not sync.get("enabled") or sync.get("runOnCron") is False), "CRON_WRITER_ENABLED")


def check_manifest(api, baseline, desired, *, preview=False):
    value = api.request("GET", "/api/manifest/" + PROFILE)
    require(value.get("success") is True and type(value.get("profile")) is dict
            and value["profile"].get("customId") == PROFILE and type(value.get("sources")) is list, "MANIFEST_UNKNOWN")
    sources = value["sources"]
    expected_ids = next(row for row in desired["profiles"] if row.get("customId") == PROFILE)["manualNodes"]
    expected = {row["id"]: row for row in desired["subscriptions"] if row["id"] in expected_ids and row.get("enabled", True)}
    if not preview:
        expected = quota_filtered_expected(expected, baseline, value)
    require(len(sources) == len(expected) and {row.get("id") for row in sources} == set(expected), "MANIFEST_UNKNOWN")
    for row in sources:
        target = expected[row["id"]]
        require(row.get("kind") == target.get("kind") and row.get("input") == target.get("input"), "MANIFEST_UNKNOWN")
        if target.get("kind") == "connector":
            options = row.get("options") or {}
            config = row.get("connector_config") or options.get("connector_config") or {}
            require(config == target.get("connector_config", target.get("options", {}).get("connector_config")), "MANIFEST_UNKNOWN")
    return sources


def sync_misub(owner: Coordinator, permit: Permit, candidate: Candidate, audit, public: PublicArtifacts,
                root: Path, inventory: list[dict], *, admin_password: str, manifest_token: str, ech_token: str,
                recovery_snapshot: str | None = None, business=None) -> dict:
    from coordination import inventory_digest
    require(permit.action in ("deploy", "update", "preview", "refresh") and inventory_digest(inventory) == owner.inventory_digest, "IDENTITY")
    uris, _ = validated_audit(owner, permit, candidate, audit, root, public)
    require(credential(ech_token), "CREDENTIALS")
    projects = [row for row in inventory if row["kind"] == "pages"]
    workers = [row for row in inventory if row["kind"] == "worker"]
    require(len(projects) == len(workers) == 1 and projects[0]["id"] == projects[0]["name"]
            and workers[0]["id"] == workers[0]["name"], "IDENTITY")
    ech_origin = public.origin.removesuffix("/aggregator")
    domains = [row for row in inventory if row["kind"] == "domain" and row["name"] == workers[0]["name"]]
    require((len(domains) == 1 and ech_origin == domains[0]["id"]) if domains else
            ech_origin.startswith("https://" + workers[0]["name"] + "."), "IDENTITY")
    api = MiSubAPI(projects[0]["name"], admin_password, manifest_token)
    try:
        baseline = api.snapshot()
        if recovery_snapshot is not None:
            from coordination import _encode
            require(hashlib.sha256(_encode(baseline)).hexdigest() == recovery_snapshot, 'CONCURRENT_EDIT')
        check_settings(api)
        desired = desired_state(root, baseline, uris, ech_origin, ech_token, "sba-" + permit.operation_id)
        require(api.snapshot() == baseline, "CONCURRENT_EDIT")
        owner.assert_owned(permit)
        owner.claim_stage(permit, "misub-managed-sync")
        changes = {"diff": {"subscriptions": _diff(baseline["subscriptions"], desired["subscriptions"]),
                            "profiles": _diff(baseline["profiles"], desired["profiles"])}}
        profile_diff = changes["diff"]["profiles"]
        if not profile_diff["added"] and not profile_diff["updated"]:
            profile_diff["updated"] = [next(row for row in desired["profiles"] if row.get("customId") == PROFILE)]
        changes.update(operationId=permit.operation_id, sourceSha=owner.assert_owned(permit)["writer"]["candidate"]["sourceSha"],
                       before={key: baseline[key] for key in ("subscriptions", "profiles")})
        lost = False
        try:
            saved = api.request("POST", "/api/sba/managed-sync", changes)
            require(saved.get("success") is True, "SAVE_UNKNOWN")
        except LostResponse:
            if business is None or any(row.get("last_probe_at") == "sba-" + permit.operation_id
                                       for row in baseline["subscriptions"]):
                raise
            owner.assert_owned(permit)
            lost = True
        actual = api.snapshot()
        _preserved(baseline, desired, actual)
        sources = check_manifest(api, baseline, desired, preview=permit.action == "preview")
        if business is not None:
            business.observe(actual, sources)
        if lost:
            require(api.snapshot() == actual and any(row.get("last_probe_at") == "sba-" + permit.operation_id
                                                      for row in actual["subscriptions"] if _managed(row)), "SAVE_UNKNOWN")
            business.confirm_publication(owner, permit)
            from refresh_metrics import recorded
            recorded("misub-reconciled")
        owner.assert_owned(permit)
        return {"checks": {"misub-refreshed": True}, "profileId": PROFILE, "runtimeNodes": len(uris),
                "connectorNodes": sum(row.get("kind") == "connector" for row in sources)}
    finally:
        api.close()  # No rollback, Cron invocation, unlock or second save after UNKNOWN.
