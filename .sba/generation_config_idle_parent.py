"""未占锁父执行与周期刷新队列的只读核验；适配细粒度仓库令牌，不访问跨仓私有下载接口。"""
import requests

from cloudflare_http import decode_object, secure_session
from repair_context import GENERATION_CONFIG_IDLE_CONTEXT as CONTEXT, RUNTIME_IDLE_CONTEXT, SYNC_CONTEXT

EXECUTOR_SHA = "d591242a9046e1583c29bce82b521acd3d83bea1"
JOB_ID = 144150475895
RUNTIME_JOB_ID = 159096051892
BASE = "https://api.github.com/repos/aiaimimi0920/SpringBok/actions/runs/"
REFRESH_RUNS = "https://api.github.com/repos/aiaimimi0920/EasyProxy/actions/workflows/sba-aggregator-refresh.yml/runs?per_page=100&status="


class GenerationConfigIdleParentError(RuntimeError):
    pass


def require(value, _code=None):
    if not value:
        raise GenerationConfigIdleParentError("EASYPROXY_SBA_WRITER_IDLE_PARENT_REJECTED") from None


def _read(session, url, token):
    with session.get(url, headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                   "X-GitHub-Api-Version": "2022-11-28"},
                     timeout=(10, 40), stream=True, allow_redirects=False) as response:
        require(response.status_code == 200)
        raw = bytearray()
        for chunk in response.iter_content(65536):
            raw.extend(chunk)
            require(len(raw) <= 1048576)
        return decode_object(bytes(raw), require)


def verify_parent_receipt(token, context=CONTEXT):
    try:
        require(context in (CONTEXT, RUNTIME_IDLE_CONTEXT, SYNC_CONTEXT))
        job = 159107066244 if context == SYNC_CONTEXT else RUNTIME_JOB_ID if context == RUNTIME_IDLE_CONTEXT else JOB_ID
        _verify_parent(token, context, job)
    except (requests.RequestException, OSError, RuntimeError):
        require(False)


def _verify_parent(token, context, job_id):
    require(isinstance(token, str) and bool(token) and type(context["parentRunId"]) is int)
    session = secure_session()
    try:
        base = BASE + str(context["parentRunId"])
        run = _read(session, base, token)
        require(type(run.get("id")) is int and run["id"] == context["parentRunId"]
                and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
                and run.get("status") == "completed" and run.get("conclusion") == "success"
                and run.get("head_sha") == EXECUTOR_SHA
                and run.get("event") == "workflow_dispatch" and run.get("path") == ".github/workflows/sba-execute-linux.yml"
                and run.get("display_title") == "sba:" + context["parentTaskId"] + ":" + context["requestDigest"])
        jobs = _read(session, base + "/attempts/1/jobs?per_page=100", token)
        require(type(jobs.get("total_count")) is int and jobs["total_count"] == 1
                and type(jobs.get("jobs")) is list and len(jobs["jobs"]) == 1)
        job = jobs["jobs"][0]
        require(type(job) is dict and type(job.get("id")) is int and job["id"] == job_id
                and job.get("status") == "completed" and job.get("conclusion") == "success"
                and job.get("labels") == ["ubuntu-24.04"] and job.get("runner_group_name") == "GitHub Actions"
                and type(job.get("completed_at")) is str)
        workflows = [REFRESH_RUNS]
        if context == SYNC_CONTEXT:
            workflows.append(REFRESH_RUNS.replace('aggregator-refresh', 'guest-refresh'))
        for workflow in workflows:
            for status in ("queued", "in_progress", "waiting", "pending", "requested"):
                runs = _read(session, workflow + status, token)
                require(runs.get("total_count") == 0 and runs.get("workflow_runs") == [])
    finally:
        session.close()
