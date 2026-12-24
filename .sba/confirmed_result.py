"""同一 bootstrap 的执行子进程异常退出：只读确认已经提交的终态，不恢复写权限。"""
import argparse
import hashlib
import hmac
import os
from pathlib import Path
import re

from aggregator_publish import PublicArtifacts
from artifact_store import ArtifactStore
from business_refresh import BusinessRefresh
from coordination import Coordinator, REQUIRED_CHECKS, _encode, r2_store
from deadline import action_deadline
from refresh_context import manifest_release, require
from request import parse_request
from result import write_result
from sources import _git, inspect_checkout


def seal(request, key, proof, state_digest):
    # Unpredictable per-bootstrap key, never stored in R2. A later task, or even the same
    # release committed under a different revision, cannot consume this acknowledgement.
    require(request.action in ("deploy", "update") and type(key) is str and re.fullmatch("[0-9a-f]{64}", key))
    data = ["easyproxy-commit-v1", request.task_id, request.action, request.previous, request.candidate,
            request.config.configuration(), request.config.inventory_digest, sorted(REQUIRED_CHECKS[request.action]),
            state_digest, proof]
    return hmac.new(bytes.fromhex(key), _encode(data), hashlib.sha256).hexdigest()


def confirm(request, root, env):
    require(request.action in ("deploy", "update"))
    inspect_checkout(root, request.config.repository, request.source_sha)
    config, values = request.config, request.credentials(env)
    store = r2_store(config.account_id, config.bucket, values["EASYPROXY_R2_ACCESS_KEY_ID"],
                     values["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    public = None
    try:
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        public = PublicArtifacts(config.worker_origin + "/aggregator",
            **({"inventory": config.inventory} if config.custom_worker_origin is not None else {}))
        require(BusinessRefresh.verify_live(owner, ArtifactStore(store), public, config, request.candidate, values, root,
                receipt=lambda proof, state: seal(request, env["EP_RESULT_NONCE"], proof, state)))
        inspect_checkout(root, config.repository, request.source_sha)
        return dict.fromkeys((*REQUIRED_CHECKS[request.action], "refresh-result-reconciled"), True)
    finally:
        if public is not None:
            public.close()
        store.client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--deadline", required=True, type=float)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with action_deadline(args.deadline):
        version = manifest_release(root, _git(root, "rev-parse", "HEAD"))["applicationVersion"]
        request = parse_request(args.request.read_bytes(), application_version=version)
        checks = confirm(request, root, os.environ)
        write_result(args.result, request, status="succeeded", checks=checks)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("EASYPROXY_SBA_RESULT_UNCONFIRMED") from None
