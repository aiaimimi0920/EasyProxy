"""正式入口/结果的局部证明；不提供虚假五动作成功，不运行云发布。"""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import application
import bootstrap as entry
from result import ResultError, write_result
from test_request import fixture, parse


def test_result_is_utf8_bom_free_create_only_plain_file_with_exact_contract(tmp_path):
    request = parse(fixture())
    path = tmp_path / "result.json"
    write_result(path, request, status="succeeded", checks={"service-ready": True})
    value = json.loads(path.read_bytes())
    assert set(value) == {"schemaVersion", "taskId", "action", "sourceSha", "applicationVersion", "status", "checks"}
    assert value["taskId"] == request.task_id and value["checks"] == [{"id": "service-ready", "passed": True}]
    assert not path.read_bytes().startswith(b"\xef\xbb\xbf") and path.stat().st_nlink == 1
    with pytest.raises(ResultError):
        write_result(path, request, status="unknown", checks={})
    assert json.loads(path.read_bytes())["status"] == "succeeded"


@pytest.mark.parametrize("status,checks,error", [
    ("succeeded", {}, None), ("succeeded", {"service-ready": False}, None),
    ("succeeded", {"service-ready": 1}, None), ("unknown", {"UPPER": True}, None),
    ("unknown", {}, "private provider response"), ("invented", {}, None)])
def test_invalid_results_fail_before_publishing_a_file(tmp_path, status, checks, error):
    with pytest.raises(ResultError):
        write_result(tmp_path / "result.json", parse(fixture()), status=status, checks=checks, error_code=error)
    assert not list(tmp_path.iterdir())


def test_verify_does_not_read_environment_or_construct_writer_or_build_tools(tmp_path, monkeypatch):
    request = parse(fixture("verify"))
    monkeypatch.setattr(application, "inspect_checkout", lambda *_: [])
    monkeypatch.setattr(application, "prepare_linux_tools", lambda *_: pytest.fail("unexpected tools"))
    monkeypatch.setattr(application, "deploy_suite", lambda *_args, **_kwargs: pytest.fail("unexpected writer"))
    checks = {"release-versions-verified": True, "published-subscriptions-verified": True, "pages-frontend-verified": True}
    monkeypatch.setattr(application, "verify_public", lambda config, release, root: {"checks": checks, "private": "not a receipt field"})

    class NoReads:
        def get(self, *_):
            pytest.fail("verify read a secret")

    assert application.execute(request, tmp_path, tmp_path / "unused", environment=NoReads()) == {"checks": checks}
    assert not (tmp_path / "unused").exists()


@pytest.fixture
def bootstrap_input(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    (root / ".sba").mkdir(parents=True)
    task = tmp_path / "task"
    task.mkdir()
    request_path, result_path = task / "request.json", task / "application-result.json"
    request_path.write_text(json.dumps(fixture("verify")), encoding="utf-8")
    request = parse(fixture("verify"))
    monkeypatch.setattr(entry, "__file__", str(root / ".sba/bootstrap.py"))
    monkeypatch.setattr(entry, "_git", lambda *_: request.source_sha)
    monkeypatch.setattr(entry, "manifest_release", lambda *_: request.candidate)
    monkeypatch.setattr(entry, "inspect_checkout", lambda *_: [])
    monkeypatch.setattr(entry, "materialize_workspace", lambda output, *_args, **_kwargs: output.mkdir(parents=True))
    monkeypatch.setattr(entry, "prepare_python", lambda _lock, output: SimpleNamespace(python=output / "venv/bin/python"))
    monkeypatch.setattr(entry, "action_deadline", lambda *_: nullcontext())
    return root, task, request, request_path, result_path


def test_bootstrap_prepares_gitlinks_outside_source_and_forwards_no_verify_placeholders(bootstrap_input, monkeypatch):
    root, task, request, request_path, result_path = bootstrap_input
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        script = Path(args[3])
        assert script.name == "execute.py" and root not in script.parents and task in script.parents
        assert "PYTHONPATH" not in kwargs["env"] and "GITHUB_TOKEN" not in kwargs["env"]
        assert not any(value == "verification-not-applicable" for value in kwargs["env"].values())
        assert "--request" in args and "--result" in args and "--deadline" in args
        write_result(result_path, request, status="succeeded", checks={"service-ready": True})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(entry.subprocess, "run", run)
    assert entry.bootstrap(request_path, result_path, environment={"RUNNER_TEMP": str(task), "GITHUB_TOKEN": "must-not-inherit"}) == 0
    assert len(calls) == 1 and json.loads(result_path.read_bytes())["status"] == "succeeded"
    assert list(root.iterdir()) == [root / ".sba"]


def test_bootstrap_missing_child_receipt_is_unknown_not_success(bootstrap_input, monkeypatch):
    _, task, _, request_path, result_path = bootstrap_input
    monkeypatch.setattr(entry.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(returncode=0))
    assert entry.bootstrap(request_path, result_path, environment={"RUNNER_TEMP": str(task)}) == 1
    value = json.loads(result_path.read_bytes())
    assert value["status"] == "unknown" and value["errorCode"] == "EASYPROXY_SBA_RESULT_MISSING"
    assert value["diagnostics"]["failedStep"] == "result-missing" and isinstance(value["diagnostics"]["durationMs"], int)


@pytest.mark.parametrize("outcome", ["missing", "unknown", "timeout"])
def test_bootstrap_only_attempts_read_only_confirmation_after_exit(bootstrap_input, monkeypatch, outcome):
    from request import SECRETS
    _, task, _, request_path, result_path = bootstrap_input
    request_path.write_text(json.dumps(fixture("update")), encoding="utf-8")
    request = parse(fixture("update"))
    env = {**dict.fromkeys(SECRETS, "fixture-credentials"), "RUNNER_TEMP": str(task),
           "EP_PREPARED_SHA256": "a" * 64, "EP_REUSE_EDGE": "1", "EP_RESULT_NONCE": "untrusted"}
    calls = []

    def run(args, **kwargs):
        calls.append((Path(args[3]).name, kwargs["env"]["EP_RESULT_NONCE"]))
        if outcome == "timeout":
            raise entry.subprocess.TimeoutExpired("execute.py", 123)
        if outcome == "unknown":
            write_result(result_path, request, status="unknown", checks={}, error_code="EASYPROXY_SBA_SYNC_UNKNOWN")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(entry.subprocess, "run", run)
    assert entry.bootstrap(request_path, result_path, environment=env) == 1
    assert json.loads(result_path.read_bytes())["status"] == "unknown"
    assert [item[0] for item in calls] == ["execute.py"] + (["confirmed_result.py"] if outcome == "missing" else [])
    assert len(set(item[1] for item in calls)) == 1 and len(calls[0][1]) == 64


def test_structured_diagnostics_and_check_durations_follow_springbok_opt05_contract(tmp_path):
    request = parse(fixture())
    path = tmp_path / "result.json"
    write_result(path, request, status="unknown", checks={"service-ready": False},
                 error_code="EASYPROXY_SBA_PAGES_ASSET_UPLOAD_HTTP_403_UNKNOWN",
                 diagnostics={"failedStep": "pages-asset-upload", "providerStatus": 403, "providerCode": 10000, "durationMs": 250},
                 check_durations={"service-ready": 120})
    value = json.loads(path.read_bytes())
    assert value["checks"] == [{"id": "service-ready", "passed": False, "durationMs": 120}]
    assert value["diagnostics"] == {"failedStep": "pages-asset-upload", "providerStatus": 403, "providerCode": 10000, "durationMs": 250}
    for bad_diag in ({}, {"unknownField": 1}, {"failedStep": "UPPER"}, {"providerStatus": 99},
                     {"providerCode": "private_secret"}, {"durationMs": True}, {"durationMs": 3600001}):
        with pytest.raises(ResultError):
            write_result(tmp_path / "bad.json", request, status="unknown", checks={}, diagnostics=bad_diag)


def test_mjs_entrypoint_rejects_malformed_arguments_before_invoking_python():
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node required")
    entrypoint = Path(__file__).resolve().parents[1] / "springbok.mjs"
    for bad_args in ([], ["-RequestPath", "only"], ["-RequestPath", "a", "-RequestPath", "b"], ["-Unknown", "a", "-ResultPath", "b"]):
        completed = subprocess.run([node, str(entrypoint), *bad_args], capture_output=True, timeout=10, check=False)
        assert completed.returncode == 1


def test_bootstrap_never_replaces_an_unknown_or_failed_child_receipt(bootstrap_input, monkeypatch):
    _, task, request, request_path, result_path = bootstrap_input

    def run(*_args, **_kwargs):
        write_result(result_path, request, status="unknown", checks={}, error_code="EASYPROXY_SBA_FAILED_OR_UNKNOWN")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(entry.subprocess, "run", run)
    assert entry.bootstrap(request_path, result_path, environment={"RUNNER_TEMP": str(task)}) == 1
    assert json.loads(result_path.read_bytes())["errorCode"] == "EASYPROXY_SBA_FAILED_OR_UNKNOWN"
