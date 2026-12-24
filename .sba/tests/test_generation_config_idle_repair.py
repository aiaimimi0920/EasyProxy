"""未占锁升级链的受控恢复：父执行核验、原版本现场完整性与正常升级路径。"""
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import application
import fresh_pristine_config as binding
import generation_config_idle_parent as parent
import generation_config_idle_repair as repair
from diagnostics import StageError
from repair_context import (
    GENERATION_CONFIG_IDLE_ACTIVE_RELEASE as ACTIVE,
    GENERATION_CONFIG_IDLE_CONTEXT as CONTEXT,
    GENERATION_CONFIG_IDLE_PARENT_RELEASE as PARENT,
    RUNTIME_IDLE_CONTEXT, RUNTIME_IDLE_PARENT_RELEASE, RUNTIME_IDLE_ACTIVE_RELEASE, SYNC_CONTEXT,
)
from request import RequestError, SECRETS, parse_request
from suite_config import parse_configuration
from test_fresh_pristine_request import recovery_request


def parse(value):
    return parse_request(json.dumps(value).encode(), application_version=value["applicationVersion"])


@pytest.fixture(params=[("1.0.31", PARENT, CONTEXT), ("1.1.1", RUNTIME_IDLE_PARENT_RELEASE, RUNTIME_IDLE_CONTEXT)])
def approved(monkeypatch, request):
    version, previous, context = request.param
    value = recovery_request()
    value.update(applicationVersion=version, previous=dict(previous), context=dict(context))
    config = parse_configuration(value["configuration"], repository=value["repository"], environment=value["environment"])
    raw = {"environment": config.environment, "configuration": config.configuration()}
    monkeypatch.setattr(binding, "CONFIGURATION_SHA256", hashlib.sha256(json.dumps(
        raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
    return value


@pytest.mark.parametrize("field", list(CONTEXT))
def test_every_parent_field_is_bound(approved, field):
    approved["context"][field] = 42 if field == "parentRunId" else "different"
    with pytest.raises(RequestError):
        parse(approved)


@pytest.mark.parametrize("mutation", ["version", "previous", "same-task", "environment", "float-run", "boolean-run"])
def test_wrong_target_or_instance_is_refused(approved, mutation):
    if mutation == "version":
        approved["applicationVersion"] = "1.1.2"
    elif mutation == "previous":
        approved["previous"] = dict(ACTIVE)
    elif mutation == "same-task":
        approved["taskId"] = approved["context"]["parentTaskId"]
    elif mutation == "environment":
        approved["environment"] = "other-main"
    else:
        approved["context"]["parentRunId"] = True if mutation == "boolean-run" else float(approved["context"]["parentRunId"])
    with pytest.raises(RequestError):
        parse(approved)


@pytest.mark.parametrize("fail_at", [None, 1, 2])
def test_execute_runs_normal_update_against_active_release(approved, monkeypatch, tmp_path, fail_at):
    request = parse(approved)
    active = RUNTIME_IDLE_ACTIVE_RELEASE if request.application_version == "1.1.1" else ACTIVE
    calls = []
    monkeypatch.setattr(application, "inspect_checkout", lambda *_: None)

    def check(current, credentials):
        assert current is request and set(credentials) == SECRETS
        calls.append("preflight")
        if calls.count("preflight") == fail_at:
            raise RuntimeError("fixture-failure")

    monkeypatch.setattr(application, "assert_generation_config_idle", check)
    for name in ("prepare_linux_tools", "build_runtime", "build_image", "build_sealer", "build_cli"):
        monkeypatch.setattr(application, name, lambda *_a, **_k: object())

    def previous(config, release, values):
        assert release == active
        calls.append("previous")
        return "previous-inputs"

    monkeypatch.setattr(application, "load_previous_inputs", previous)
    monkeypatch.setattr(application, "load_registered_subscriptions", lambda *_: ["metered-source"])

    def generation(*_a, **kwargs):
        assert kwargs["previous_inputs"] == "previous-inputs" and kwargs["registered_subscriptions"] == ["metered-source"]
        calls.append("generation")
        return "candidate-bodies"

    monkeypatch.setattr(application, "build_aggregator", generation)
    monkeypatch.setattr(application, "prepare_migration", lambda *_: "migration-settings")

    def deploy(current, *_a, **kwargs):
        assert current == replace(request, action="update", previous=dict(active), context=None)
        assert kwargs["migration_settings"] == "migration-settings" and "recovery_request" not in kwargs
        calls.append("update")
        return {"checks": dict.fromkeys(("suite-published", "service-ready", "backup-created", "data-preserved"), True)}

    monkeypatch.setattr(application, "deploy_suite", deploy)
    run = lambda: application.execute(request, tmp_path, tmp_path.parent / (tmp_path.name + "-output"), environment=dict.fromkeys(SECRETS, "fixture-only"))
    if fail_at:
        with pytest.raises(StageError, match="WRITER_UNKNOWN"):
            run()
        assert "update" not in calls
    else:
        assert run()["checks"] == dict.fromkeys(("repair-completed", "data-preserved", "unchanged-resources-verified", "service-ready"), True)
        assert calls == ["preflight", "previous", "generation", "preflight", "update"]


@pytest.mark.parametrize("fault", [None, "parent", "edge-version", "pages-version", "missing-state", "busy", "active", "artifacts", "drift"])
def test_read_only_preflight_fails_closed(approved, monkeypatch, fault):
    request = parse(approved)
    store = Mock()
    store.read.side_effect = [None if fault == "missing-state" else b"state", b"drift" if fault == "drift" else b"state"]
    monkeypatch.setattr(repair, "verify_parent_receipt", Mock(side_effect=RuntimeError("parent") if fault == "parent" else None))
    active = RUNTIME_IDLE_ACTIVE_RELEASE if request.application_version == "1.1.1" else ACTIVE
    expected_public = {"schemaVersion": 1, "applicationId": "easyproxy-cloud", **active}

    def release_at(origin):
        if fault == "edge-version" and origin == request.config.worker_origin:
            return {**expected_public, **PARENT}
        if fault == "pages-version" and origin == request.config.pages_origin:
            return {**expected_public, **PARENT}
        return dict(expected_public)

    monkeypatch.setattr(repair, "public_release", release_at)
    monkeypatch.setattr(repair, "r2_store", lambda *_: store)
    owner = Mock()
    if fault == "busy":
        owner.current_release.side_effect = RuntimeError("busy")
    else:
        owner.current_release.return_value = request.previous if fault == "active" else active
    monkeypatch.setattr(repair, "Coordinator", lambda *_: owner)
    public = Mock()
    monkeypatch.setattr(repair, "PublicArtifacts", lambda *_a, **_k: public)
    monkeypatch.setattr(repair, "ArtifactStore", lambda *_: object())
    monkeypatch.setattr(repair, "_previous", lambda *_: (object(), {}, dict.fromkeys(range(6 if fault == "artifacts" else 7))))
    if fault:
        with pytest.raises(RuntimeError):
            repair.assert_generation_config_idle(request, dict.fromkeys(SECRETS, "fixture"))
    else:
        repair.assert_generation_config_idle(request, dict.fromkeys(SECRETS, "fixture"))
        repair.verify_parent_receipt.assert_called_once_with("fixture", request.context)
    store.compare_and_set.assert_not_called()
    store.create_stage.assert_not_called()


@pytest.mark.parametrize("context,job_id", [(CONTEXT, parent.JOB_ID), (RUNTIME_IDLE_CONTEXT, 159096051892),
                                            (SYNC_CONTEXT, 159107066244)])
def test_parent_verification_uses_only_public_run_job_and_repo_refresh_endpoints(monkeypatch, context, job_id):
    run_row = {"id": context["parentRunId"], "run_attempt": 1, "status": "completed", "conclusion": "success",
               "head_sha": parent.EXECUTOR_SHA, "event": "workflow_dispatch", "path": ".github/workflows/sba-execute-linux.yml",
               "display_title": "sba:" + context["parentTaskId"] + ":" + context["requestDigest"]}
    job_row = {"id": job_id, "status": "completed", "conclusion": "success", "labels": ["ubuntu-24.04"],
               "runner_group_name": "GitHub Actions", "completed_at": "2026-12-03T09:33:00Z"}
    state = SimpleNamespace(urls=[], closed=0, mutate=None)

    class Response:
        def __init__(self, body, status=200):
            self.body, self.status_code = body, status
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def iter_content(self, size):
            for i in range(0, len(self.body), size): yield self.body[i:i + size]

    class Session:
        def close(self): state.closed += 1
        def get(self, url, **kwargs):
            assert "/artifacts" not in url
            state.urls.append(url)
            if url.endswith("/jobs?per_page=100"):
                row = copy.deepcopy(job_row)
                if state.mutate == "job":
                    row["id"] = 1
                return Response(json.dumps({"total_count": 1, "jobs": [row]}).encode())
            if url.startswith(parent.REFRESH_RUNS) or url.startswith(parent.REFRESH_RUNS.replace('aggregator-refresh', 'guest-refresh')):
                busy = 1 if state.mutate == "refresh" else 0
                return Response(json.dumps({"total_count": busy, "workflow_runs": [{}] * busy}).encode())
            row = copy.deepcopy(run_row)
            if state.mutate == "run":
                row["head_sha"] = "0" * 40
            return Response(json.dumps(row).encode())

    monkeypatch.setattr(parent, "secure_session", Session)
    parent.verify_parent_receipt("fixture-token", context)
    assert len(state.urls) == (12 if context == SYNC_CONTEXT else 7) and state.closed == 1
    for mutation in ("run", "job", "refresh"):
        state.mutate = mutation
        with pytest.raises(parent.GenerationConfigIdleParentError):
            parent.verify_parent_receipt("fixture-token", context)
