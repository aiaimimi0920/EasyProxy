"""准确 1.0.29 GENERATION_CONFIG_UNKNOWN 父回执与调度空闲的只读核验；不修改旧回执或转发凭据。"""
import hashlib
import io
import json
import zipfile

import requests

from cloudflare_http import decode_object, secure_session
from generation_outputs_parent import _signed_location
from repair_context import (
    GENERATION_CONFIG_IDLE_CONTEXT as CONTEXT,
    GENERATION_CONFIG_IDLE_PARENT_RELEASE as PARENT,
)

EXECUTOR_SHA = "d591242a9046e1583c29bce82b521acd3d83bea1"
ARTIFACT_ID = 15688732598
ARTIFACT_SHA256 = "9d8bb99c4d29960fdeeb8bc736c86d660db997b33adc8d9458602d9e22d5f123"
DIAGNOSTICS = {"failedStep": "generation-config", "durationMs": 64289}
BASE = "https://api.github.com/repos/aiaimimi0920/SpringBok/actions/"
REFRESH_RUNS = "https://api.github.com/repos/aiaimimi0920/EasyProxy/actions/workflows/sba-aggregator-refresh.yml/runs?per_page=100&status="


class GenerationConfigIdleParentError(RuntimeError):
    pass


def require(value, _code=None):
    if not value:
        raise GenerationConfigIdleParentError("EASYPROXY_SBA_WRITER_IDLE_PARENT_REJECTED") from None


def _read(response, limit):
    require(response.status_code == 200)
    raw = bytearray()
    for chunk in response.iter_content(16384):
        raw.extend(chunk)
        require(len(raw) <= limit)
    return bytes(raw)


def parent_completed(token, *, context):
    require(context == CONTEXT and type(context["parentRunId"]) is int)
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    options = {"timeout": (10, 60), "allow_redirects": False, "stream": True}
    session = secure_session()
    try:
        with session.get(BASE + "runs/" + str(CONTEXT["parentRunId"]), headers=headers, **options) as response:
            row = decode_object(_read(response, 1024 * 1024), require)
        require(type(row.get("id")) is int and row["id"] == CONTEXT["parentRunId"]
                and type(row.get("run_attempt")) is int and row["run_attempt"] == 1
                and row.get("status") == "completed" and row.get("conclusion") == "success"
                and row.get("head_sha") == EXECUTOR_SHA and row.get("event") == "workflow_dispatch"
                and row.get("path") == ".github/workflows/sba-execute-linux.yml"
                and row.get("display_title") == "sba:" + CONTEXT["parentTaskId"] + ":" + CONTEXT["requestDigest"])
        for status in ("queued", "in_progress", "waiting", "pending", "requested"):
            with session.get(REFRESH_RUNS + status, headers=headers, **options) as response:
                runs = decode_object(_read(response, 1024 * 1024), require)
            require(runs.get("total_count") == 0 and runs.get("workflow_runs") == [])
    finally:
        session.close()


def verify_parent_receipt(token):
    try:
        _verify_parent_receipt(token)
    except (requests.RequestException, OSError, RuntimeError):
        require(False)


def _verify_parent_receipt(token):
    parent_completed(token, context=CONTEXT)
    session = secure_session()
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    options = {"timeout": (10, 60), "allow_redirects": False, "stream": True}
    try:
        with session.get(BASE + "runs/" + str(CONTEXT["parentRunId"]) + "/artifacts?per_page=100",
                         headers=headers, **options) as response:
            page = decode_object(_read(response, 1024 * 1024), require)
        require(type(page.get("total_count")) is int and page["total_count"] == 1
                and type(page.get("artifacts")) is list and len(page["artifacts"]) == 1)
        artifact, = page["artifacts"]
        require(type(artifact) is dict and type(artifact.get("id")) is int and artifact["id"] == ARTIFACT_ID
                and artifact.get("expired") is False and artifact.get("digest") == "sha256:" + ARTIFACT_SHA256
                and artifact.get("name") == "sba-result-" + CONTEXT["parentTaskId"] + "-" + CONTEXT["requestDigest"])
        with session.get(BASE + "artifacts/" + str(ARTIFACT_ID) + "/zip", headers=headers, **options) as response:
            require(response.status_code == 302)
            location = _signed_location(response.headers.get("Location"))
    finally:
        session.close()
    download = secure_session()
    try:
        with download.get(location, **options) as response:
            raw = _read(response, 65536)
    finally:
        download.close()
    require(hashlib.sha256(raw).hexdigest() == ARTIFACT_SHA256)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = archive.infolist()
            require(len(files) == 1 and 0 < files[0].file_size <= 16384 and not files[0].is_dir())
            envelope = decode_object(archive.read(files[0]), require)
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        require(False)
    require(set(envelope) == {"schemaVersion", "permitId", "requestDigest", "result", "runId", "runAttempt", "executorSha"}
            and type(envelope["schemaVersion"]) is int and envelope["schemaVersion"] == 1
            and type(envelope["runId"]) is int and envelope["runId"] == CONTEXT["parentRunId"]
            and type(envelope["runAttempt"]) is int and envelope["runAttempt"] == 1
            and envelope["executorSha"] == EXECUTOR_SHA and envelope["requestDigest"] == CONTEXT["requestDigest"]
            and type(envelope["permitId"]) is str and bool(envelope["permitId"]))
    result = envelope["result"]
    expected = {"schemaVersion": 3, "taskId": CONTEXT["parentTaskId"], "action": "update", **PARENT,
                "status": "unknown", "checks": [], "errorCode": CONTEXT["errorCode"], "diagnostics": DIAGNOSTICS}
    require(type(result) is dict and type(result.get("schemaVersion")) is int and result == expected
            and hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            == CONTEXT["resultDigest"])
