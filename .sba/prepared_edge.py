"""Read only the SDK handoff adjacent to this task, never execute it locally."""
import hashlib
import os
from pathlib import Path
import stat


def read_prepared(env, action):
    def require(condition):
        if not condition:
            raise ValueError("EASYPROXY_SBA_INVALID_PREPARED_EDGE")

    path = Path(env["EP_PREPARED_PATH"])
    root = Path(env["RUNNER_TEMP"]).resolve(strict=True).parent
    reuse = env["EP_REUSE_EDGE"]
    require(path == root / "edge.approved" and path.resolve(strict=True) == path
            and action in ("deploy", "update") and (reuse == "0" or reuse == "1" and action == "update"))
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))) as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 3 * 1024 * 1024)
        data = stream.read(info.st_size + 1)
    require(len(data) == info.st_size and hashlib.sha256(data).hexdigest() == env["EP_PREPARED_SHA256"])
    data.decode("utf-8", errors="strict")
    return {"prepared_edge": data, "reuse_edge": reuse == "1"}
