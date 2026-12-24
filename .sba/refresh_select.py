"""默认分支只选已提交 active SHA；不获取 writer，不运行默认分支的发布代码。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from coordination import Coordinator, r2_store
from diagnostics import phase, safe_error_code
from refresh_context import context, credentials, manifest_release, require
from sources import materialize_workspace
from suite_config import WORKFLOW


def compatible_workflow(release: dict, approved: bytes, dispatcher: bytes) -> bool:
    if approved == dispatcher:
        return True
    # One-way transition for the already committed 1.2.1. Pin both complete
    # files: no whitespace normalization or arbitrary YAML edits are allowed.
    return (release == {"sourceSha": "d592a027868abcac8bf771cc3162dec4e44519cf", "applicationVersion": "1.2.1"}
            and hashlib.sha256(approved).hexdigest() == "e06dec42cffa14df5a78204ead88a7a5f8844db247be5a7c3843d750f21e1a4c"
            and hashlib.sha256(dispatcher).hexdigest() == "4f88207557ed258e33db8ba83158add4966b79c10d69a02c93a438143e74c88b")


def select_source(dispatch: Path, output: Path, *, environment) -> dict:
    config = context(environment)  # Must reject preview before reading inherited secrets.
    values = credentials(environment)
    require(dispatch.is_absolute() and dispatch.resolve(strict=True) == dispatch
            and output.is_absolute() and output.resolve() == output and not output.exists()
            and dispatch != output and dispatch not in output.parents)
    store = r2_store(config.account_id, config.bucket, values["EASYPROXY_R2_ACCESS_KEY_ID"],
                     values["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    try:
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        with phase("WRITER"):
            release = owner.current_release()
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        root = output / "source"
        materialize_workspace(root, config.repository, release["sourceSha"], cache_root=dispatch)
        require(manifest_release(root, release["sourceSha"]) == release)
        # A changed scheduler must not silently execute an older, incompatible protocol.
        require(compatible_workflow(release, (root / WORKFLOW).read_bytes(), (dispatch / WORKFLOW).read_bytes()))
        require(owner.current_release() == release)
        result = {"schemaVersion": 1, "configuration": config.configuration(), "environment": config.environment,
                  "release": release}
        with (output / "selection.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(result, stream, sort_keys=True, separators=(",", ":"))
        return result
    finally:
        store.client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        select_source(Path(__file__).resolve().parents[1], args.output, environment=os.environ)
    except Exception as error:
        raise SystemExit(safe_error_code(error)) from None


if __name__ == "__main__":
    main()
