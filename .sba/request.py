"""SpringBok v3 的只读应用边界：严格 JSON、实例/版本/预览清单与动作秘密选择。"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from coordination import SHA, VERSION
from fresh_pristine_config import configuration_matches
from sealed_box import secret_value, single_line_secret
from repair_context import CONTEXT_FIELDS, PARENT_ERROR, PARENT_RELEASE, REPAIR_ID, GITHUB_CONTEXT, GITHUB_PARENT_RELEASE
from repair_context import PAGES_CONTEXT, PAGES_PARENT_RELEASE, ASSETS_CONTEXT, ASSETS_PARENT_RELEASE
from repair_context import GENERATION_CONTEXT, GENERATION_PARENT_RELEASE
from repair_context import PAGES_DIAGNOSTIC_CONTEXT, PAGES_DIAGNOSTIC_PARENT_RELEASE
from repair_context import GENERATION_OUTPUTS_CONTEXT, GENERATION_OUTPUTS_PARENT_RELEASE
from repair_context import PAGES_ASSET_PROTOCOL_CONTEXT, PAGES_ASSET_PROTOCOL_PARENT_RELEASE
from repair_context import FRESH_PRISTINE_CONTEXT, FRESH_PRISTINE_PARENT_RELEASE
from repair_context import FRESH_DOMAIN_CONTEXT, FRESH_DOMAIN_PARENT_RELEASE
from repair_context import MIGRATION_CONTEXT, MIGRATION_PARENT_RELEASE
from repair_context import PROMOTION_CONTEXT, PROMOTION_PARENT_RELEASE
from repair_context import EDGE_CONTEXT, EDGE_PARENT_RELEASE
from repair_context import PROMOTION_COPY_CONTEXT, PROMOTION_COPY_PARENT_RELEASE
from repair_context import WRITER_IDLE_CONTEXT, WRITER_IDLE_PARENT_RELEASE
from repair_context import AUDIT_TIMEOUT_CONTEXT, AUDIT_TIMEOUT_PARENT_RELEASE
from repair_context import GENERATION_CONFIG_IDLE_CONTEXT, GENERATION_CONFIG_IDLE_PARENT_RELEASE
from repair_context import RUNTIME_IDLE_CONTEXT, RUNTIME_IDLE_PARENT_RELEASE
from repair_context import SYNC_CONTEXT, SYNC_PARENT_RELEASE
from suite_config import ConfigurationError, SuiteConfig, parse_configuration


APPLICATION_ID = "easyproxy-cloud"
ACTIONS = {"deploy", "update", "verify", "preview", "destroy-preview", "repair", "recover"}
FIELDS = {"schemaVersion", "taskId", "action", "repository", "sourceSha", "applicationId", "applicationVersion",
          "environment", "configuration", "previous"}
SECRETS = {"EASYPROXY_CLOUDFLARE_API_TOKEN", "EASYPROXY_GITHUB_TOKEN", "EASYPROXY_R2_ACCESS_KEY_ID",
           "EASYPROXY_R2_SECRET_ACCESS_KEY", "EASYPROXY_MISUB_ADMIN_PASSWORD", "EASYPROXY_MISUB_COOKIE_SECRET",
           "EASYPROXY_MANIFEST_TOKEN", "EASYPROXY_ECH_TOKEN", "EASYPROXY_BACKUP_PASSPHRASE",
           "EASYPROXY_AGGREGATOR_SHARED_TOKEN", "EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64"}
LARGE_SECRETS = frozenset({"EASYPROXY_BACKUP_PASSPHRASE", "EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64"})


class RequestError(RuntimeError):
    pass


def require(value):
    if not value:
        raise RequestError("EASYPROXY_SBA_REQUEST_REJECTED")


def exact(value, keys: set):
    require(type(value) is dict and set(value) == keys)


def matches(pattern, value) -> bool:
    return type(value) is str and re.fullmatch(pattern, value) is not None


def unique(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value)
        value[key] = item
    return value


def release(value):
    exact(value, {"sourceSha", "applicationVersion"})
    require(matches(SHA, value["sourceSha"]) and matches(VERSION, value["applicationVersion"]))


def config_inventory(value, config: SuiteConfig):
    require(type(value) is list and len(value) == len(config.platform_inventory))
    for row in value:
        exact(row, {"key", "kind", "accountId", "remoteId", "name"})
        require(all(type(item) is str for item in row.values()))
    require(sorted(value, key=lambda row: row["key"]) == sorted(config.platform_inventory, key=lambda row: row["key"]))


def task(value):
    require(matches(r"dc-[a-f0-9]{32}", value))


def repair_context(value, config):
    context = value["context"]
    exact(context, CONTEXT_FIELDS)
    task(context["parentTaskId"])
    require(config.repository == "aiaimimi0920/easyproxy" and context["parentTaskId"] != value["taskId"])
    if value["applicationVersion"] == "1.1.2" or context["repairId"] == SYNC_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == SYNC_CONTEXT
                and value["previous"] == SYNC_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.1.2")
        return
    if context["repairId"] == RUNTIME_IDLE_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == RUNTIME_IDLE_CONTEXT
                and value["previous"] == RUNTIME_IDLE_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.1.1")
        return
    if context["repairId"] == GENERATION_CONFIG_IDLE_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == GENERATION_CONFIG_IDLE_CONTEXT
                and value["previous"] == GENERATION_CONFIG_IDLE_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.0.31")
        return
    if context['repairId'] == AUDIT_TIMEOUT_CONTEXT['repairId']:
        require(type(context['parentRunId']) is int and context == AUDIT_TIMEOUT_CONTEXT
                and value['previous'] == AUDIT_TIMEOUT_PARENT_RELEASE and configuration_matches(config)
                and value['applicationVersion'] == '1.0.27')
        return
    if context['repairId'] == WRITER_IDLE_CONTEXT['repairId']:
        require(type(context['parentRunId']) is int and context == WRITER_IDLE_CONTEXT
                and value['previous'] == WRITER_IDLE_PARENT_RELEASE and configuration_matches(config)
                and value['applicationVersion'] == '1.0.23')
        return
    if context['repairId'] == PROMOTION_COPY_CONTEXT['repairId']:
        require(type(context['parentRunId']) is int and context == PROMOTION_COPY_CONTEXT
                and value['previous'] == PROMOTION_COPY_PARENT_RELEASE and configuration_matches(config)
                and value['applicationVersion'] == '1.0.18')
        return
    if context['repairId'] == EDGE_CONTEXT['repairId']:
        require(type(context['parentRunId']) is int and context == EDGE_CONTEXT
                and value['previous'] == EDGE_PARENT_RELEASE and configuration_matches(config)
                and value['applicationVersion'] == '1.0.17')
        return
    if context["repairId"] == PROMOTION_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == PROMOTION_CONTEXT
                and value["previous"] == PROMOTION_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.0.16")
        return
    if context["repairId"] == MIGRATION_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == MIGRATION_CONTEXT
                and value["previous"] == MIGRATION_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.0.15")
        return
    if context["repairId"] == FRESH_DOMAIN_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == FRESH_DOMAIN_CONTEXT
                and value["previous"] == FRESH_DOMAIN_PARENT_RELEASE and configuration_matches(config)
                and value["applicationVersion"] == "1.0.13")
        return
    if context["repairId"] == FRESH_PRISTINE_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == FRESH_PRISTINE_CONTEXT
                and value["previous"] == FRESH_PRISTINE_PARENT_RELEASE and configuration_matches(config))
        return
    if context["repairId"] == GITHUB_CONTEXT["repairId"]:
        require(context == GITHUB_CONTEXT and value["previous"] == GITHUB_PARENT_RELEASE)
        return
    if context["repairId"] == PAGES_CONTEXT["repairId"]:
        require(context == PAGES_CONTEXT and value["previous"] == PAGES_PARENT_RELEASE)
        return
    if context["repairId"] == ASSETS_CONTEXT["repairId"]:
        require(context == ASSETS_CONTEXT and value["previous"] == ASSETS_PARENT_RELEASE)
        return
    if context["repairId"] == GENERATION_CONTEXT["repairId"]:
        require(context == GENERATION_CONTEXT and value["previous"] == GENERATION_PARENT_RELEASE)
        return
    if context["repairId"] == PAGES_DIAGNOSTIC_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == PAGES_DIAGNOSTIC_CONTEXT
                and value["previous"] == PAGES_DIAGNOSTIC_PARENT_RELEASE)
        return
    if context["repairId"] == GENERATION_OUTPUTS_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == GENERATION_OUTPUTS_CONTEXT
                and value["previous"] == GENERATION_OUTPUTS_PARENT_RELEASE)
        return
    if context["repairId"] == PAGES_ASSET_PROTOCOL_CONTEXT["repairId"]:
        require(type(context["parentRunId"]) is int and context == PAGES_ASSET_PROTOCOL_CONTEXT
                and value["previous"] == PAGES_ASSET_PROTOCOL_PARENT_RELEASE)
        return
    require(value["previous"] == PARENT_RELEASE
            and context["repairId"] == REPAIR_ID and context["errorCode"] == PARENT_ERROR
            and context["parentTaskId"] != value["taskId"]
            and type(context["parentRunId"]) is int and context["parentRunId"] > 0
            and matches(r"[a-f0-9]{64}", context["requestDigest"])
            and matches(r"[a-f0-9]{64}", context["resultDigest"]))


def preview_context(value: dict, config: SuiteConfig):
    context = value["context"]
    if value["action"] == "preview":
        exact(context, {"source", "resources", "urls"})
        source = context["source"]
        exact(source, {"instanceId", "taskId", "sourceSha", "applicationVersion", "environment", "configuration",
                       "resources", "resultDigest"})
        task(source["instanceId"])
        task(source["taskId"])
        require(matches(r"[a-f0-9]{64}", source["resultDigest"])
                and {key: source[key] for key in ("sourceSha", "applicationVersion")} == value["previous"]
                and source["environment"] != config.environment)
        original = parse_configuration(source["configuration"], repository=config.repository, environment=source["environment"])
        require(original.account_id == config.account_id)
        config_inventory(source["resources"], original)
        config_inventory(context["resources"], config)
        original_ids = {(row["accountId"], row["kind"], row["remoteId"]) for row in original.platform_inventory}
        require(not any((row["accountId"], row["kind"], row["remoteId"]) in original_ids for row in config.platform_inventory))
        require(type(context["urls"]) is list and len(context["urls"]) == 2
                and all(type(url) is str for url in context["urls"])
                and set(context["urls"]) == {config.worker_origin, config.pages_origin})
    else:
        exact(context, {"instanceId", "previewTaskId", "resultDigest", "resources"})
        task(context["instanceId"])
        task(context["previewTaskId"])
        require(matches(r"[a-f0-9]{64}", context["resultDigest"]))
        config_inventory(context["resources"], config)


@dataclass(frozen=True)
class ApplicationRequest:
    task_id: str
    action: str
    source_sha: str
    application_version: str
    config: SuiteConfig
    previous: dict | None
    context: dict | None

    @property
    def candidate(self) -> dict:
        return {"sourceSha": self.source_sha, "applicationVersion": self.application_version}

    def credentials(self, environment: dict) -> dict:
        # Verify deliberately never reads placeholders or creates write/admin clients.
        if self.action == "verify":
            return {}
        values = {name: environment.get(name) for name in SECRETS}
        require(all((secret_value if name in LARGE_SECRETS else single_line_secret)(value) for name, value in values.items()))
        return values


def confirmation_context(value, config):
    c = value["context"]
    digests = {"requestDigest", "resultDigest", "journalDigest", "inventoryDigest", "evidenceDigest", "lockDigest"}
    exact(c, digests | {"mode", "instanceId", "parentTaskId", "parentRunId", "stage", "completed", "versions"})
    for identifier in (value["taskId"], c["parentTaskId"], c["instanceId"]):
        task(identifier)
    require(len({value["taskId"], c["parentTaskId"], c["instanceId"]}) == 3 and c["mode"] == "recover"
            and type(c["parentRunId"]) is int and 0 < c["parentRunId"] < 2**53
            and all(matches(r"[a-f0-9]{64}", c[k]) for k in digests))
    steps = ("rebind-and-refresh", "publish-edge-code")
    require((c["completed"] == [] and c["stage"] in steps) or
            (c["completed"] in [[s] for s in steps] and c["stage"] in ("finalize-recovery", "sdk-verify")))
    rows = c["versions"]
    require(type(rows) is list and len(rows) == len(config.platform_inventory))
    for row in rows:
        exact(row, {"key", "versionDigest"})
        require(matches(r"[a-f0-9]{64}", row["versionDigest"]))
    require({row["key"] for row in rows} == {row["key"] for row in config.platform_inventory})


def parse_request(raw: bytes, *, application_version: str) -> ApplicationRequest:
    require(type(raw) is bytes and 0 < len(raw) <= 49152 and matches(VERSION, application_version))
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=lambda _: require(False))
        require(type(value) is dict and type(value.get("action")) is str and value["action"] in ACTIONS)
        preview = value["action"] in ("preview", "destroy-preview")
        exact(value, FIELDS | ({"context"} if preview or value["action"] in ("repair", "recover") else set()))
        require(type(value["schemaVersion"]) is int and value["schemaVersion"] == 3
                and matches(r"[a-z][a-z0-9-]{1,62}", value["taskId"])
                and value["applicationId"] == APPLICATION_ID and value["applicationVersion"] == application_version
                and matches(SHA, value["sourceSha"]))
        config = parse_configuration(value["configuration"], repository=value["repository"], environment=value["environment"])
        candidate = {"sourceSha": value["sourceSha"], "applicationVersion": value["applicationVersion"]}
        if value["action"] == "deploy":
            require(value["previous"] is None)
        else:
            release(value["previous"])
            if value["action"] in ("update", "preview", "repair"):
                require(candidate["sourceSha"] != value["previous"]["sourceSha"] and
                        tuple(map(int, application_version.split("."))) >
                        tuple(map(int, value["previous"]["applicationVersion"].split("."))))
            else:
                require(candidate == value["previous"])
        if preview:
            preview_context(value, config)
        if value["action"] == "repair":
            repair_context(value, config)
        if value["action"] == "recover":
            confirmation_context(value, config)
        return ApplicationRequest(value["taskId"], value["action"], value["sourceSha"], application_version, config,
                                  value["previous"], value.get("context"))
    except (ValueError, TypeError, UnicodeError, RecursionError, KeyError, ConfigurationError):
        raise RequestError("EASYPROXY_SBA_REQUEST_REJECTED") from None
