"""1.0.29 生成配置失败且未占锁时的受控升级恢复：父回执、现场完整性与正常升级路径。"""
import copy
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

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
)
from request import RequestError, SECRETS, parse_request
from suite_config import parse_configuration
from test_fresh_pristine_request import recovery_request


def parse(value):
    return parse_request(json.dumps(value).encode(), application_version="1.0.30")


def envelope():
    return {
        "schemaVersion": 1,
        "permitId": "fixture-permit",
        "requestDigest": CONTEXT["requestDigest"],
        "runId": CONTEXT["parentRunId"],
        "runAttempt": 1,
        "executorSha": parent.EXECUTOR_SHA,
        "result": {
            "schemaVersion": 3,
            "taskId": CONTEXT["parentTaskId"],
            "action": "update",
            **PARENT,
            "status": "unknown",
            "checks": [],
            "errorCode": CONTEXT["errorCode"],
            "diagnostics": dict(parent.DIAGNOSTICS),
        },
    }


def zipped(value):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("receipt.json", json.dumps(value).encode())
    return stream.getvalue()


@pytest.fixture
def approved(monkeypatch):
    value = recovery_request()
    value.update(applicationVersion="1.0.30", previous=dict(PARENT), context=dict(CONTEXT))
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
        approved["applicationVersion"] = "1.0.31"
    elif mutation == "previous":
        approved["previous"] = dict(ACTIVE)
    elif mutation == "same-task":
        approved["taskId"] = CONTEXT["parentTaskId"]
    elif mutation == "environment":
        approved["environment"] = "other-main"
    else:
        approved["context"]["parentRunId"] = True if mutation == "boolean-run" else float(CONTEXT["parentRunId"])
    with pytest.raises(RequestError):
        parse(approved)


@pytest.mark.parametrize("fail_at", [None, 1, 2])
def test_execute_runs_normal_update_against_active_1_0_28(approved, monkeypatch, tmp_path, fail_at):
    request = parse(approved)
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
        assert release == ACTIVE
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
        assert current == replace(request, action="update", previous=dict(ACTIVE), context=None)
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
    expected_public = {"schemaVersion": 1, "applicationId": "easyproxy-cloud", **ACTIVE}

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
        owner.current_release.return_value = PARENT if fault == "active" else ACTIVE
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
    store.compare_and_set.assert_not_called()
    store.create_stage.assert_not_called()


def test_parent_receipt_binds_exact_diagnostics_and_idle_refresh_queue(monkeypatch):
    raw = zipped(envelope())
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(parent, "ARTIFACT_SHA256", digest)
    run_row = {"id": CONTEXT["parentRunId"], "run_attempt": 1, "status": "completed", "conclusion": "success",
               "head_sha": parent.EXECUTOR_SHA, "event": "workflow_dispatch", "path": ".github/workflows/sba-execute-linux.yml",
               "display_title": "sba:" + CONTEXT["parentTaskId"] + ":" + CONTEXT["requestDigest"]}
    page = {"total_count": 1, "artifacts": [{"id": parent.ARTIFACT_ID, "expired": False, "digest": "sha256:" + digest,
            "name": "sba-result-" + CONTEXT["parentTaskId"] + "-" + CONTEXT["requestDigest"]}]}
    location = "https://fixture.blob.core.windows.net/path?sig=PRIVATE"
    sessions = SimpleNamespace(count=0, closed=[])

    class Response:
        def __init__(self, body, status=200, headers=None):
            self.body, self.status_code, self.headers = body, status, headers or {}
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def iter_content(self, size):
            for i in range(0, len(self.body), size): yield self.body[i:i + size]

    class Session:
        def __init__(self):
            self.idx = sessions.count
            sessions.count += 1
        def close(self): sessions.closed.append(self.idx)
        def get(self, url, **kwargs):
            if self.idx == 2:
                assert url == location and "headers" not in kwargs
                return Response(raw)
            if url == parent.BASE + "runs/" + str(CONTEXT["parentRunId"]):
                return Response(json.dumps(run_row).encode())
            if url.startswith(parent.REFRESH_RUNS):
                return Response(b'{"total_count":0,"workflow_runs":[]}')
            if "/artifacts?" in url:
                return Response(json.dumps(page).encode())
            return Response(b"", 302, {"Location": location})

    monkeypatch.setattr(parent, "secure_session", Session)
    parent.verify_parent_receipt("fixture-token")
    assert sessions.closed == [0, 1, 2]
    mutated = copy.deepcopy(envelope())
    mutated["result"]["diagnostics"]["failedStep"] = "other"
    raw = zipped(mutated)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(parent, "ARTIFACT_SHA256", digest)
    page["artifacts"][0]["digest"] = "sha256:" + digest
    sessions.count = 0
    with pytest.raises(parent.GenerationConfigIdleParentError):
        parent.verify_parent_receipt("fixture-token")
