"""固定阶段错误保持 UNKNOWN 和原请求身份，不打印内部异常或替换已有回执。"""
import json
from contextlib import nullcontext
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import execute as entry
from diagnostics import STAGES, PROMOTION_REASONS, StageError, phase, safe_error_code
from artifact_store import ArtifactError
from audit_image import AuditImageError
from audit_runner import AuditStoppedError
from coordination import CoordinationError
from test_pristine_repair import request_fixture
from test_request import parse


@pytest.mark.parametrize("stage", sorted(STAGES))
def test_each_stage_maps_to_a_fixed_safe_code(stage):
    with pytest.raises(StageError) as caught:
        with phase(stage):
            raise RuntimeError("DO_NOT_PRINT_SECRET_PROVIDER_BODY")
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_" + stage + "_UNKNOWN"
    assert "DO_NOT_PRINT" not in str(caught.value)


def test_nested_stage_keeps_the_precise_inner_stage_and_arbitrary_errors_stay_generic():
    with pytest.raises(StageError) as caught:
        with phase("PUBLISH"):
            with phase("D1"):
                raise RuntimeError("private")
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_D1_UNKNOWN"
    assert safe_error_code(RuntimeError("PRIVATE_TOKEN")) == "EASYPROXY_SBA_FAILED_OR_UNKNOWN"
    with pytest.raises(ValueError):
        with phase("UNTRUSTED_PRIVATE_STAGE"):
            pytest.fail("unreachable")


@pytest.mark.parametrize("error,expected", [(StageError("TOOLS"), "EASYPROXY_SBA_TOOLS_UNKNOWN"),
                                         (RuntimeError("DO_NOT_PRINT_SECRET"), "EASYPROXY_SBA_FAILED_OR_UNKNOWN")])
def test_entry_receipt_preserves_repair_identity_without_exception_body(tmp_path, monkeypatch, capsys, error, expected):
    request = parse(request_fixture())
    path, result = tmp_path / "request.json", tmp_path / "result.json"
    path.write_text(json.dumps(request_fixture()), encoding="utf-8")
    monkeypatch.setattr(entry, "_git", lambda *_: request.source_sha)
    monkeypatch.setattr(entry, "manifest_release", lambda *_: request.candidate)
    monkeypatch.setattr(entry, "action_deadline", lambda *_: nullcontext())
    def failed(*_args, **_kwargs): raise error
    monkeypatch.setattr(entry, "execute", failed)
    monkeypatch.setattr(sys, "argv", ["execute.py", "--request", str(path), "--result", str(result),
                                    "--output", str(tmp_path / "output"), "--deadline", "9999999999"])
    assert entry.main() == 1
    value = json.loads(result.read_bytes())
    assert value["status"] == "unknown" and value["errorCode"] == expected
    assert value["diagnostics"]["failedStep"] == ("tools" if isinstance(error, StageError) else "execute")
    assert isinstance(value["diagnostics"]["durationMs"], int)
    assert value["action"] == "repair" and value["taskId"] == request.task_id and value["sourceSha"] == request.source_sha
    assert "DO_NOT_PRINT" not in result.read_text(encoding="utf-8") + capsys.readouterr().out


def test_entry_never_replaces_an_existing_parent_or_child_receipt(tmp_path, monkeypatch):
    request = parse(request_fixture())
    path, result = tmp_path / "request.json", tmp_path / "result.json"
    path.write_text(json.dumps(request_fixture()), encoding="utf-8")
    original = b'{"status":"unknown","immutable":"parent-or-child-evidence"}\n'
    result.write_bytes(original)
    monkeypatch.setattr(entry, "_git", lambda *_: request.source_sha)
    monkeypatch.setattr(entry, "manifest_release", lambda *_: request.candidate)
    monkeypatch.setattr(entry, "action_deadline", lambda *_: nullcontext())
    def failed(*_args, **_kwargs): raise StageError("PRISTINE")
    monkeypatch.setattr(entry, "execute", failed)
    monkeypatch.setattr(sys, "argv", ["execute.py", "--request", str(path), "--result", str(result),
                                    "--output", str(tmp_path / "output"), "--deadline", "9999999999"])
    assert entry.main() == 1
    assert result.read_bytes() == original


@pytest.mark.parametrize("reason", sorted(PROMOTION_REASONS))
def test_promotion_preserves_only_exact_artifact_classification(reason):
    with pytest.raises(StageError) as caught:
        with phase("PROMOTION"):
            raise ArtifactError("EASYPROXY_SBA_ARTIFACT_" + reason)
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_PROMOTION_" + reason + "_UNKNOWN"


@pytest.mark.parametrize("error", [ArtifactError("EASYPROXY_SBA_ARTIFACT_COUNT_DROP PRIVATE_URI"),
    ArtifactError("PRIVATE_URI"), RuntimeError("EASYPROXY_SBA_ARTIFACT_COUNT_DROP"),
    ArtifactError("EASYPROXY_SBA_ARTIFACT_COUNT_DROP", "PRIVATE_URI")])
def test_promotion_never_propagates_arbitrary_exception_or_partial_matches(error):
    with pytest.raises(StageError) as caught:
        with phase("PROMOTION"):
            raise error
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_PROMOTION_UNKNOWN"


def test_promotion_reason_cannot_be_forged_or_attached_to_an_unrelated_stage():
    with pytest.raises(ValueError):
        StageError("PROMOTION", "PRIVATE_URI")
    with pytest.raises(ValueError):
        StageError("MIGRATION", "COUNT_DROP")
    error = StageError("PROMOTION", "COUNT_DROP")
    error.reason = "PRIVATE_URI"
    assert safe_error_code(error) == "EASYPROXY_SBA_FAILED_OR_UNKNOWN"


@pytest.mark.parametrize('reason', ['UNKNOWN', 'OWNERSHIP', 'STAGE_ALREADY_ATTEMPTED', 'STAGE_UNKNOWN'])
def test_promotion_preserves_exact_coordination_failure_without_provider_body(reason):
    with pytest.raises(StageError) as caught:
        with phase('PROMOTION'):
            raise CoordinationError('EASYPROXY_SBA_COORDINATION_' + reason)
    assert safe_error_code(caught.value) == 'EASYPROXY_SBA_PROMOTION_COORDINATION_' + reason + '_UNKNOWN'


@pytest.mark.parametrize('error', [CoordinationError('PRIVATE_PROVIDER_BODY'),
    CoordinationError('EASYPROXY_SBA_COORDINATION_UNKNOWN PRIVATE_PROVIDER_BODY'),
    CoordinationError('EASYPROXY_SBA_COORDINATION_UNKNOWN', 'PRIVATE_PROVIDER_BODY'),
    RuntimeError('EASYPROXY_SBA_COORDINATION_UNKNOWN')])
def test_promotion_rejects_unknown_or_forged_coordination_classification(error):
    with pytest.raises(StageError) as caught:
        with phase('PROMOTION'):
            raise error
    assert safe_error_code(caught.value) == 'EASYPROXY_SBA_PROMOTION_UNKNOWN'


@pytest.mark.parametrize("error, reason", [
    (AuditStoppedError("EASYPROXY_SBA_ARTIFACT_AUDIT_BUDGET"), "TIME_BUDGET"),
    (AuditStoppedError("EASYPROXY_SBA_ARTIFACT_AUDIT_PROCESS_START"), "PROCESS_START"),
    (AuditStoppedError("EASYPROXY_SBA_ARTIFACT_AUDIT_PROCESS_TIMEOUT"), "PROCESS_TIMEOUT"),
    (AuditStoppedError("EASYPROXY_SBA_ARTIFACT_AUDIT_PROCESS_WAIT"), "PROCESS_WAIT"),
    (AuditImageError("EASYPROXY_SBA_AUDIT_IMAGE"), "IMAGE"),
    (ArtifactError("EASYPROXY_SBA_ARTIFACT_AUDIT_RESULT"), "RESULT"),
    (RuntimeError("EASYPROXY_SBA_ARTIFACT_AUDIT_PROCESS_EXIT"), None),
    (AuditStoppedError("EASYPROXY_SBA_ARTIFACT_AUDIT_PROCESS_EXIT private-body"), None),
    (ArtifactError("EASYPROXY_SBA_ARTIFACT_AUDIT_RESULT", "private-body"), None),
    (ArtifactError(["private-body"]), None),
])
def test_audit_exports_only_an_exact_typed_reason(error, reason):
    with pytest.raises(StageError) as caught:
        with phase("AUDIT"):
            raise error
    assert caught.value.reason == reason
    assert safe_error_code(caught.value) == "EASYPROXY_SBA_AUDIT" + ("_" + reason if reason else "") + "_UNKNOWN"
