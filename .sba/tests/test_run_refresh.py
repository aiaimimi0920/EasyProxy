"""Verify scheduled refresh ordering and the public error channel without cloud writes."""
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_refresh
import schedule
from artifact_store import ArtifactError
from diagnostics import StageError, phase, safe_error_code
from misub_sync import MiSubError


PRIVATE = "private-subscription-and-token"
STAGES = ["baseline", "registry", "generation", "tools", "runtime", "image", "publish"]


@pytest.fixture
def driver(tmp_path, monkeypatch):
    root = tmp_path / "source"
    repository, tenant = "owner/repo", "fixture"
    config = SimpleNamespace(repository=repository, environment=tenant, configuration=lambda: {})
    release = {"sourceSha": "a" * 40, "applicationVersion": "1.0.0"}
    values = dict.fromkeys(run_refresh.SEED_SECRETS, PRIVATE)
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({"schemaVersion": 1, "configuration": {}, "environment": tenant,
                                     "release": release}), encoding="utf-8")
    output = tmp_path / "run"
    monkeypatch.setattr(run_refresh, "__file__", str(root / ".sba/run_refresh.py"))
    monkeypatch.setattr(run_refresh, "context", lambda _: config)
    monkeypatch.setattr(run_refresh, "credentials", lambda _: values)
    monkeypatch.setattr(run_refresh, "manifest_release", lambda *_: release)
    monkeypatch.setattr(run_refresh, "inspect_checkout", lambda *_: None)
    monkeypatch.setattr(run_refresh, "action_deadline", lambda _: nullcontext())
    monkeypatch.setattr(sys, "argv", ["run_refresh.py", "--selection", str(selection), "--output",
                                     str(output), "--deadline", "123"])
    calls = []

    def install(fail_at=None, failure=None):
        def step(name, value):
            def invoke(*args, **kwargs):
                calls.append(name)
                if name == fail_at:
                    if name == "generation":
                        with phase("GENERATION_CONFIG"):
                            raise failure
                    raise failure
                if name == "generation":
                    assert kwargs["previous_inputs"] == "old"
                    assert kwargs["registered_subscriptions"] == "sources"
                if name == "publish":
                    assert args == (config, release, root, "audit-image", "candidate", output / "publish")
                    assert kwargs["credentials"] == values and kwargs["refresh_inputs"][0] == "sources"
                return value
            return invoke

        for attr, name, value in [
            ("load_previous_inputs", "baseline", "old"), ("load_registered_subscriptions", "registry", "sources"),
            ("build_aggregator", "generation", "candidate"), ("prepare_linux_tools", "tools", "toolchain"),
            ("build_runtime", "runtime", "audit-runtime"), ("build_image", "image", "audit-image"),
            ("refresh_suite", "publish", True),
        ]:
            monkeypatch.setattr(run_refresh, attr, step(name, value))
        return calls

    return install


@pytest.mark.parametrize("stage,error,diagnostic", [
    ("baseline", ArtifactError("EASYPROXY_SBA_ARTIFACT_STABLE_DRIFT"), "GENERATION_BASELINE_STABLE_DRIFT"),
    ("registry", MiSubError("EASYPROXY_SBA_MISUB_LOGIN_DENIED"), "GENERATION_REGISTRY_MISUB_LOGIN_DENIED"),
    ("registry", ArtifactError("EASYPROXY_SBA_ARTIFACT_SUBSCRIPTION_URL"), "GENERATION_REGISTRY_SUBSCRIPTION_URL"),
    ("registry", MiSubError(f"EASYPROXY_SBA_MISUB_REQUEST_UNKNOWN {PRIVATE}"), "GENERATION_REGISTRY"),
    ("generation", ArtifactError("EASYPROXY_SBA_ARTIFACT_SUBSCRIPTION_FETCH"), "GENERATION_CONFIG_SUBSCRIPTION_FETCH"),
    ("generation", RuntimeError(PRIVATE), "GENERATION_CONFIG"),
])
def test_failure_reaches_dispatcher_without_building_image_or_leaking_private_data(tmp_path, driver, stage, error, diagnostic):
    calls = driver(stage, error)
    with pytest.raises(SystemExit) as exc:
        run_refresh.main()
    expected = f"EASYPROXY_SBA_{diagnostic}_UNKNOWN"
    assert exc.value.code == expected
    log = tmp_path / "refresh.private.log"
    log.write_text(f"{PRIVATE}\n{exc.value.code}\n", encoding="utf-8")
    with pytest.raises(StageError) as caught:
        schedule.check_child(SimpleNamespace(returncode=1), log, "PUBLISH")
    assert safe_error_code(caught.value) == expected
    assert calls == STAGES[:STAGES.index(stage) + 1]


def test_success_builds_audit_image_after_generation_and_preserves_publication_inputs(driver, capsys):
    calls = driver()
    run_refresh.main()
    assert calls == STAGES
    assert capsys.readouterr().out == "EASYPROXY_SBA_REFRESH_VERIFIED\n"
