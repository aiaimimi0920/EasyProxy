"""批准根的应用编排入口；verify 分支先返回，永不读取写凭据。"""
from __future__ import annotations

from pathlib import Path
from dataclasses import replace
import time

from aggregator_build import SEED_SECRETS, build_aggregator
from audit_image import build_image, build_runtime
from deploy import deploy_suite
from destroy_preview import destroy_preview
from diagnostics import phase
from fresh_pristine_repair import assert_fresh_pristine
from generation_sources import load_previous_inputs
from subscription_sources import load_registered_subscriptions
from migration_prepare import prepare_migration
from preview import preview_suite
from pristine_repair import assert_pristine
from refresh_context import require
from request import ApplicationRequest
from repair_context import REPAIR_ID, GITHUB_REPAIR_ID, PAGES_REPAIR_ID, ASSETS_REPAIR_ID
from repair_context import GENERATION_REPAIR_ID, PAGES_DIAGNOSTIC_REPAIR_ID
from repair_context import GENERATION_OUTPUTS_REPAIR_ID, PAGES_ASSET_PROTOCOL_REPAIR_ID
from repair_context import FRESH_PRISTINE_REPAIR_ID
from repair_context import FRESH_DOMAIN_REPAIR_ID
from repair_context import MIGRATION_REPAIR_ID, MIGRATION_ACTIVE_RELEASE, PROMOTION_REPAIR_ID
from repair_context import EDGE_REPAIR_ID
from repair_context import PROMOTION_COPY_REPAIR_ID
from sealed_box import build_sealer
from sources import inspect_checkout
from toolchain import build_cli, prepare_linux_tools
from verify_public import verify_public
from writer_idle_repair import assert_writer_idle
from audit_repair import assert_audit_timeout_baseline
from generation_config_idle_repair import assert_generation_config_idle
from repair_context import WRITER_IDLE_REPAIR_ID, WRITER_IDLE_ACTIVE_RELEASE
from repair_context import AUDIT_TIMEOUT_REPAIR_ID, AUDIT_TIMEOUT_ACTIVE_RELEASE
from repair_context import GENERATION_CONFIG_IDLE_REPAIR_ID, GENERATION_CONFIG_IDLE_ACTIVE_RELEASE
from repair_context import RUNTIME_IDLE_CONTEXT, RUNTIME_IDLE_ACTIVE_RELEASE
from repair_context import SYNC_REPAIR_ID
from sync_repair import inspect_inputs


def execute(request: ApplicationRequest, root: Path, output: Path, *, environment) -> dict:
    require(type(request) is ApplicationRequest)
    with phase("SOURCE"):
        inspect_checkout(root, request.config.repository, request.source_sha)
    if request.action == "verify":
        # In particular do not call ApplicationRequest.credentials on the
        # platform's verification-not-applicable placeholders.
        with phase("VERIFY"):
            verified = verify_public(request.config, request.candidate, root)
        return {"checks": verified["checks"]}
    with phase("CREDENTIALS"):
        values = request.credentials(environment)
    if request.action == "recover":
        from terminal_confirmation import confirm_update
        with phase("VERIFY"):
            return {"checks": confirm_update(request, values, root)}
    edge_inputs = {}
    if request.action in ("deploy", "update") and "EP_PREPARED_SHA256" in environment:
        from prepared_edge import read_prepared
        edge_inputs = read_prepared(environment, request.action)
    if request.action == "destroy-preview":
        with phase("DESTROY_PREVIEW"):
            return destroy_preview(request, root, output, credentials=values)
    require(request.action in ("deploy", "update", "preview", "repair"))
    require(output.is_absolute() and output.resolve() == output and not output.exists()
            and root != output and root not in output.parents)
    with phase("OUTPUT"):
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
    if request.action == "repair" and request.context.get("repairId") == REPAIR_ID:
        with phase("PRISTINE"):
            assert_pristine(request, values)
    fresh_pristine = request.action == "repair" and request.context.get("repairId") == FRESH_PRISTINE_REPAIR_ID
    if fresh_pristine:
        with phase("FRESH_PRISTINE"):
            assert_fresh_pristine(request, values)
    writer_idle = request.action == "repair" and request.context.get("repairId") == WRITER_IDLE_REPAIR_ID
    if writer_idle:
        with phase("WRITER"):
            assert_writer_idle(request, values)
    audit_timeout_recovery = request.action == "repair" and request.context.get("repairId") == AUDIT_TIMEOUT_REPAIR_ID
    if audit_timeout_recovery:
        with phase("WRITER"):
            assert_audit_timeout_baseline(request, root, values)
    idle_release = None
    if request.action == "repair":
        idle_release = {GENERATION_CONFIG_IDLE_REPAIR_ID: GENERATION_CONFIG_IDLE_ACTIVE_RELEASE,
                        RUNTIME_IDLE_CONTEXT["repairId"]: RUNTIME_IDLE_ACTIVE_RELEASE}.get(request.context.get("repairId"))
    if idle_release:
        with phase("WRITER"):
            assert_generation_config_idle(request, values)
    promotion_recovery = request.action == "repair" and request.context.get("repairId") in (PROMOTION_REPAIR_ID, EDGE_REPAIR_ID, PROMOTION_COPY_REPAIR_ID)
    source_release = idle_release or (AUDIT_TIMEOUT_ACTIVE_RELEASE if audit_timeout_recovery else WRITER_IDLE_ACTIVE_RELEASE if writer_idle else MIGRATION_ACTIVE_RELEASE if promotion_recovery else request.previous)
    previous_inputs = None
    registered = []
    sync_recovery = request.action == "repair" and request.context.get("repairId") == SYNC_REPAIR_ID
    update_inputs = request.action == "update" or writer_idle or audit_timeout_recovery or idle_release is not None or sync_recovery
    if sync_recovery:
        with phase("WRITER"):
            previous_inputs = inspect_inputs(request, root, values)
    elif update_inputs or promotion_recovery:
        with phase("GENERATION_BASELINE"):
            previous_inputs = load_previous_inputs(request.config, source_release, values)
    if update_inputs:
        with phase("GENERATION_REGISTRY"):
            registered = load_registered_subscriptions(request.config, values)
    with phase("TOOLS"):
        tools = prepare_linux_tools(output / "tools")
    with phase("RUNTIME"):
        runtime = build_runtime(root, request.config.repository, request.source_sha, tools, output / "runtime")
    with phase("IMAGE"):
        image = build_image(runtime, output / "image")
    with phase("SEALER"):
        sealer = build_sealer(root, request.config.repository, request.source_sha, tools, output / "sealer")
    started = int(time.time())
    with phase("GENERATION"):
        bodies = build_aggregator(root, request.config.repository, request.source_sha, output / "generation",
                                  seed_secrets={key: values[key] for key in SEED_SECRETS}, previous_inputs=previous_inputs,
                                  registered_subscriptions=registered)
    if request.action == "preview":
        with phase("PUBLISH"):
            return preview_suite(request, root, tools, image, sealer, bodies, output / "publish", credentials=values)
    migration = None
    migration_recovery = request.action == "repair" and request.context.get("repairId") in (MIGRATION_REPAIR_ID, PROMOTION_REPAIR_ID, EDGE_REPAIR_ID, PROMOTION_COPY_REPAIR_ID)
    if update_inputs or migration_recovery:
        with phase("MIGRATION"):
            executable = build_cli(root, request.config.repository, request.source_sha, tools, output / "cli")
            migration = prepare_migration(request.config, request.candidate, root, tools, executable, output / "migration")
    deployment = replace(request, action="deploy", previous=None, context=None) if request.action == "repair" else request
    if migration_recovery:
        deployment = replace(request, action="update", previous=dict(MIGRATION_ACTIVE_RELEASE), context=None)
    if writer_idle:
        deployment = replace(request, action="update", previous=dict(WRITER_IDLE_ACTIVE_RELEASE), context=None)
    if audit_timeout_recovery:
        deployment = replace(request, action="update", previous=dict(AUDIT_TIMEOUT_ACTIVE_RELEASE), context=None)
    if idle_release:
        deployment = replace(request, action="update", previous=dict(idle_release), context=None)
    if sync_recovery:
        deployment = replace(request, action="update", previous=dict(RUNTIME_IDLE_ACTIVE_RELEASE), context=None)
    recovery = {"recovery_request": request} if request.action == "repair" and request.context.get("repairId") in (GITHUB_REPAIR_ID, PAGES_REPAIR_ID, ASSETS_REPAIR_ID, GENERATION_REPAIR_ID, PAGES_DIAGNOSTIC_REPAIR_ID, GENERATION_OUTPUTS_REPAIR_ID, PAGES_ASSET_PROTOCOL_REPAIR_ID, FRESH_DOMAIN_REPAIR_ID, MIGRATION_REPAIR_ID, PROMOTION_REPAIR_ID, EDGE_REPAIR_ID, PROMOTION_COPY_REPAIR_ID, AUDIT_TIMEOUT_REPAIR_ID) else {}
    if fresh_pristine:
        # 长时间本地构建后、首次写入前重核全部空现场；不使用旧 writer 恢复路径。
        with phase("FRESH_PRISTINE"):
            assert_fresh_pristine(request, values)
    if writer_idle:
        with phase("WRITER"):
            assert_writer_idle(request, values)
    if audit_timeout_recovery:
        with phase("WRITER"):
            assert_audit_timeout_baseline(request, root, values)
    if idle_release:
        with phase("WRITER"):
            assert_generation_config_idle(request, values)
    if sync_recovery:
        recovery = {"recovery_request": request}
    with phase("PUBLISH"):
        result = deploy_suite(deployment, root, tools, image, sealer, bodies, output / "publish",
                              credentials=values, migration_settings=migration, **recovery, **edge_inputs,
                              **({"refresh_inputs": (registered, started), "result_nonce": environment.get("EP_RESULT_NONCE")}
                                 if request.action in ("deploy", "update") else {}))
    if request.action == "repair":
        expected = {"suite-published": True, "service-ready": True}
        if migration_recovery or update_inputs:
            expected.update({"backup-created": True, "data-preserved": True})
        require(result == {"checks": expected})
        return {"checks": dict.fromkeys(("repair-completed", "data-preserved", "unchanged-resources-verified", "service-ready"), True)}
    return result
