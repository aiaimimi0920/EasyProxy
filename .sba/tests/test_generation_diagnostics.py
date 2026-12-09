"""生成诊断只允许固定阶段，不输出私有异常或改变单次执行语义。"""
import base64
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import aggregator_build as build
from artifact_store import ArtifactError
from diagnostics import StageError, phase, result_diagnostics, safe_error_code
from test_aggregator_build import template


PRIVATE = "DO_NOT_PRINT_PRIVATE_SUBSCRIPTION_OR_SECRET"
CASES = {
    "source": "GENERATION_SOURCE",
    "runtime": "GENERATION_RUNTIME",
    "config": "GENERATION_CONFIG",
    "collection": "GENERATION_COLLECT",
    "readback": "GENERATION_READBACK",
    "outputs": "GENERATION_OUTPUTS",
    "conversion": "GENERATION_CONVERSION",
    "validation": "GENERATION_VALIDATION",
}


def fixture(tmp_path, monkeypatch, failure=None, source_cache=b'{"https://source.invalid/sub":{}}'):
    root = tmp_path / "root"
    root.mkdir()
    scripts = root / "scripts"
    scripts.mkdir()
    payload = base64.b64encode(b"ss://fixture@fixture.invalid:443\n")
    converter = "def build_payload(body):\n    return body, {}\n"
    if failure == "conversion":
        converter = "def build_payload(body):\n    raise RuntimeError(" + repr(PRIVATE) + ")\n"
    (scripts / "publish-aggregator-v2ray.py").write_text(converter, encoding="utf-8")
    calls = []

    def fail():
        raise RuntimeError(PRIVATE)

    def inspect(*_args):
        if failure == "source":
            fail()
        return [{"path": "upstreams/aggregator", "sourceSha": "b" * 40}]

    def copy(_source, target):
        if failure == "runtime":
            fail()
        target.mkdir()

    def run(args, _cwd, _env, label, _timeout):
        calls.append(label)
        if (failure, label) in (("config", "config"), ("collection", "generation")):
            fail()
        if label == "config":
            Path(args[-1]).write_text(json.dumps(template()), encoding="utf-8")
        else:
            bodies = {
                "public-clash": b"proxies: [{name: fixture}]\n",
                "public-singbox": b'{"outbounds":[{"type":"direct"}]}',
                "public-mixed": payload,
                "crawledsubs": source_cache,
            }
            for name, body in bodies.items():
                if failure != "outputs" or name != "public-clash":
                    (output / "artifacts" / (name + ".artifact")).write_bytes(body)

    monkeypatch.setattr(build, "inspect_checkout", inspect)
    monkeypatch.setattr(build, "inspect_gitlink_checkout", lambda *_: None)
    monkeypatch.setattr(build, "_copy", copy)
    monkeypatch.setattr(build, "prepare_runtime", lambda *_: {})
    monkeypatch.setattr(build, "verify_runtime", lambda *_: fail() if failure == "readback" else None)
    monkeypatch.setattr(build, "_run", run)
    if failure == "validation":
        monkeypatch.setattr(build, "_validate", lambda *_: fail())
    output = tmp_path / "output"
    return root, output, calls


@pytest.mark.parametrize("failure,stage", CASES.items())
def test_generation_failure_has_precise_fixed_stage_without_private_body(tmp_path, monkeypatch, capsys, failure, stage):
    root, output, calls = fixture(tmp_path, monkeypatch, failure)
    with pytest.raises(StageError) as caught:
        build.build_aggregator(root, "owner/repo", "a" * 40, output,
                               seed_secrets=dict.fromkeys(build.SEED_SECRETS, build.DISABLED_SEED))
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_" + stage + "_UNKNOWN"
    captured = capsys.readouterr()
    assert PRIVATE not in str(caught.value) + captured.out + captured.err
    assert calls.count("config") <= 1 and calls.count("generation") <= 1


def test_success_keeps_original_bodies_and_single_generation_call(tmp_path, monkeypatch):
    root, output, calls = fixture(tmp_path, monkeypatch)
    bodies = build.build_aggregator(root, "owner/repo", "a" * 40, output,
                                   seed_secrets=dict.fromkeys(build.SEED_SECRETS, build.DISABLED_SEED))
    assert set(bodies) == build.RAW
    assert bodies["subs/v2ray.txt"] == bodies["subs/mixed.txt"]
    assert calls == ["config", "generation"]


@pytest.mark.parametrize("valid", [False, True])
def test_generated_cache_drops_cleartext_sources_before_the_next_round(tmp_path, monkeypatch, valid):
    cleartext = b'"http://legacy.invalid/sub?token=private":{}'
    secure = b'"https://source.invalid/sub":{"push_to":["public"]}'
    raw = b"{" + cleartext + (b"," + secure if valid else b"") + b"}"
    root, output, calls = fixture(tmp_path, monkeypatch, source_cache=raw)
    options = dict(seed_secrets=dict.fromkeys(build.SEED_SECRETS, build.DISABLED_SEED))
    if valid:
        bodies = build.build_aggregator(root, "owner/repo", "a" * 40, output, **options)
        assert bodies["internal/crawledsubs.json"] == b"{" + secure + b"}"
    else:
        with pytest.raises(StageError) as caught:
            build.build_aggregator(root, "owner/repo", "a" * 40, output, **options)
        assert safe_error_code(caught.value) == "EASYPROXY_SBA_GENERATION_OUTPUTS_SOURCE_CACHE_UNKNOWN"
    assert calls == ["config", "generation"]


@pytest.mark.parametrize("code", [
    "SECRETS", "BUILD_CONFIG", "CONFIG", "OUTPUT", "SOURCE_CACHE", "INPUT", "FORMAT", "EMPTY",
    "SUBSCRIPTION_URL", "SUBSCRIPTION_FETCH", "SUBSCRIPTION_EMPTY", "SUBSCRIPTION_SIZE", "SUBSCRIPTION_OUTPUT",
])
def test_config_keeps_error_identity_and_reports_only_a_fixed_subcode(code):
    with pytest.raises(StageError) as caught, phase("GENERATION_CONFIG"):
        raise ArtifactError("EASYPROXY_SBA_ARTIFACT_" + code)
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_GENERATION_CONFIG_UNKNOWN"
    assert result_diagnostics(caught.value) == {"failedStep": "generation-config", "providerCode": code}


@pytest.mark.parametrize("error", [
    RuntimeError("EASYPROXY_SBA_ARTIFACT_CONFIG"), ArtifactError(PRIVATE),
    ArtifactError("EASYPROXY_SBA_ARTIFACT_CONFIG " + PRIVATE),
    ArtifactError("EASYPROXY_SBA_ARTIFACT_CONFIG", PRIVATE), ArtifactError([PRIVATE]),
    ArtifactError("EASYPROXY_SBA_ARTIFACT_AUDIT_RESULT"), build.GenerationOutputError("public-clash", "missing"),
])
def test_config_does_not_export_unrecognized_errors(error):
    with pytest.raises(StageError) as caught, phase("GENERATION_CONFIG"):
        raise error
    assert result_diagnostics(caught.value) == {"failedStep": "generation-config"}
    assert PRIVATE not in str(caught.value)


@pytest.mark.parametrize("failed_step,expected,failure", [
    ("load_previous_inputs", "GENERATION_BASELINE_STABLE_DRIFT", "ARTIFACT_STABLE_DRIFT"),
    ("load_registered_subscriptions", "GENERATION_REGISTRY_SUBSCRIPTION_URL", "ARTIFACT_SUBSCRIPTION_URL"),
])
def test_update_rejects_bad_generation_inputs_before_provisioning_tools(tmp_path, monkeypatch, failed_step, expected, failure):
    import application
    from request import SECRETS
    from test_request import fixture as request_fixture, parse

    def reject(*_):
        raise ArtifactError("EASYPROXY_SBA_" + failure)

    root = tmp_path / "source"
    monkeypatch.setattr(application, "inspect_checkout", lambda *_: None)
    monkeypatch.setattr(application, "load_previous_inputs", lambda *_: {})
    monkeypatch.setattr(application, failed_step, reject)
    monkeypatch.setattr(application, "prepare_linux_tools", lambda *_: pytest.fail("unexpected tool provisioning"))
    with pytest.raises(StageError) as caught:
        application.execute(parse(request_fixture("update")), root, tmp_path / "output",
                            environment=dict.fromkeys(SECRETS, build.DISABLED_SEED))
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_" + expected + "_UNKNOWN"


def test_registered_fetch_failure_stops_update_before_migration_and_publication(tmp_path, monkeypatch):
    import application
    import subscription_sources
    from request import SECRETS
    from result import write_result
    from test_request import fixture as request_fixture, parse
    from test_subscription_sources import Response, Session

    root, output, calls = fixture(tmp_path, monkeypatch)
    request = parse(request_fixture("update"))
    session = Session([Response(status=403)])
    monkeypatch.setattr(subscription_sources, "secure_session", lambda: session)
    monkeypatch.setattr(application, "load_previous_inputs", lambda *_: {
        "internal/crawledsubs.json": b'{"https://fixture.invalid/sub":{}}',
        "subs/clash.yaml": b"proxies: [{name: fixture}]\n",
    })
    monkeypatch.setattr(application, "load_registered_subscriptions", lambda *_: [
        {"id": PRIVATE, "url": "https://fixture.invalid/" + PRIVATE, "user_agent": "clash.meta"}])
    for name in ("inspect_checkout", "prepare_linux_tools", "build_runtime", "build_image", "build_sealer"):
        monkeypatch.setattr(application, name, lambda *_: None)
    for name in ("build_cli", "prepare_migration", "deploy_suite"):
        monkeypatch.setattr(application, name, lambda *_a, **_kw: pytest.fail("unexpected migration or publication"))
    with pytest.raises(StageError) as caught:
        application.execute(request, root, output, environment=dict.fromkeys(SECRETS, build.DISABLED_SEED))
    assert calls == ["config"] and len(session.calls) == 1
    path = tmp_path / "receipt.json"
    write_result(path, request, status="unknown", checks={}, error_code=safe_error_code(caught.value),
                 diagnostics=result_diagnostics(caught.value))
    receipt = json.loads(path.read_bytes())
    assert receipt["status"] == "unknown" and receipt["checks"] == []
    assert receipt["errorCode"] == "EASYPROXY_SBA_GENERATION_CONFIG_UNKNOWN"
    assert receipt["diagnostics"] == {"failedStep": "generation-config", "providerCode": "SUBSCRIPTION_FETCH"}
    assert PRIVATE not in path.read_text(encoding="utf-8")
