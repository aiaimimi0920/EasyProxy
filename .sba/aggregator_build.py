"""批准 Aggregator 的隔离本地生成；不给 upstream Cloudflare、R2 或 GitHub 写凭据。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

from aggregator_publish import ARTIFACTS, RAW, _validate
from aggregator_runtime import prepare_runtime, verify_runtime
from artifact_store import ArtifactError, MAX_BYTES, require
from diagnostics import phase
from refresh_metrics import timed
from sealed_box import secret_value
from sources import inspect_checkout, inspect_gitlink_checkout


PRIVATE = {"crawledproxies": "internal/crawledproxies.txt"}
FILES = {**ARTIFACTS, **PRIVATE}
SEED_SECRETS = {"EASYPROXY_AGGREGATOR_SHARED_TOKEN", "EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64"}
DISABLED_SEED = "sba-disabled-source-v1"
OUTPUT_NAMES = ("public-clash", "public-singbox", "public-mixed", "crawledsubs")
OUTPUT_REASONS = frozenset({"missing", "not-regular", "symlink", "path-alias", "stat-error", "path-error", "permission", "read-error"})


class GenerationOutputError(ArtifactError):
    """仅携带固定文件名和原因；不携带路径、异常正文或产物内容。"""
    def __init__(self, name, reason):
        require(type(name) is str and name in OUTPUT_NAMES and type(reason) is str and reason in OUTPUT_REASONS, "OUTPUT")
        self.artifact, self.reason = name + ".artifact", reason
        super().__init__("EASYPROXY_SBA_ARTIFACT_OUTPUT")


def _read_output(artifacts: Path, name: str) -> bytes:
    require(type(name) is str and name in OUTPUT_NAMES, "OUTPUT")
    path = artifacts / (name + ".artifact")
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        raise GenerationOutputError(name, "missing") from None
    except PermissionError:
        raise GenerationOutputError(name, "permission") from None
    except OSError:
        raise GenerationOutputError(name, "stat-error") from None
    if stat.S_ISLNK(mode):
        raise GenerationOutputError(name, "symlink")
    if not stat.S_ISREG(mode):
        raise GenerationOutputError(name, "not-regular")
    try:
        resolved = path.resolve(strict=True)
    except PermissionError:
        raise GenerationOutputError(name, "permission") from None
    except (OSError, RuntimeError):
        raise GenerationOutputError(name, "path-error") from None
    if resolved != path:
        raise GenerationOutputError(name, "path-alias")
    try:
        with path.open("rb") as stream:
            return stream.read(MAX_BYTES + 1)
    except PermissionError:
        raise GenerationOutputError(name, "permission") from None
    except OSError:
        raise GenerationOutputError(name, "read-error") from None


def _seed_secret_valid(name: str, value: str) -> bool:
    if not isinstance(value, str):
        return False
    if name == "EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64":
        compact = "".join(value.split())
        return secret_value(value) and bool(compact) and all(33 <= ord(char) <= 126 for char in compact)
    return 0 < len(value) <= 4096 and all(33 <= ord(char) <= 126 for char in value)


def configured_seed_secrets(values: dict) -> dict:
    """可选旧私有种子允许显式停用；不把占位字符串当成真实 URL/token。"""
    require(type(values) is dict and set(values) <= SEED_SECRETS
            and all(_seed_secret_valid(name, value) for name, value in values.items()), "SECRETS")
    return {name: value for name, value in values.items() if value != DISABLED_SEED}


def _environment(output: Path) -> dict:
    names = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE"}
    result = {key: value for key, value in os.environ.items() if key.upper() in names}
    home = output / "home"
    home.mkdir()
    result.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                  TEMP=str(output), TMP=str(output), TMPDIR=str(output), CI="true", PYTHONDONTWRITEBYTECODE="1",
                  PYTHONNOUSERSITE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return result


def _copy(source: Path, target: Path) -> None:
    target.mkdir(exist_ok=False)
    for child in source.iterdir():
        if child.name == ".git":
            continue
        require(not child.is_symlink() and child.resolve(strict=True) == child, "SOURCE")
        if child.is_dir():
            _copy(child, target / child.name)
        else:
            require(child.is_file(), "SOURCE")
            shutil.copyfile(child, target / child.name)


def local_config(template: dict, output: Path) -> dict:
    """保留批准的公开采集频道；禁任意脚本、仓库插件、注册和远端 persistence。"""
    require(output.is_absolute() and output.resolve() == output and output.is_dir(), "OUTPUT")
    result = json.loads(json.dumps(template))
    require(type(result) is dict and type(result.get("storage")) is dict
            and result["storage"].get("engine") == "r2"
            and set(result["storage"].get("items", {})) == set(FILES), "CONFIG")
    for name, key in FILES.items():
        require(result["storage"]["items"][name].get("key") == key, "CONFIG")
    require(type(result.get("domains")) is list and result["domains"], "CONFIG")
    for entry in result["domains"]:
        require(type(entry) is dict and entry.get("domain", "") == "" and type(entry.get("sub")) is list
                and all(isinstance(url, str) and url.startswith("https://") for url in entry["sub"]), "CONFIG")
    crawl = result.get("crawl")
    require(type(crawl) is dict and all(crawl.get(key) in ([], None) for key in ("scripts", "repositories", "pages")), "CONFIG")
    groups = result.get("groups")
    require(type(groups) is dict and bool(groups) and all(type(group) is dict
            and type(group.get("regularize")) is dict and group["regularize"].get("enable") is False
            for group in groups.values()), "CONFIG")
    # No caller-supplied local/file paths survive the storage replacement.
    result["storage"] = {"engine": "local", "items": {
        name: {"folder_id": str(output), "file_id": name + ".artifact"} for name in FILES}}
    result["update"] = {"enable": False}
    return result


def _run(args: list[str], cwd: Path, env: dict, label: str, timeout: int) -> None:
    try:
        with (Path(env["TEMP"]) / (label + ".private.log")).open("xb") as log:
            completed = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        require(completed.returncode == 0, "BUILD_" + label.upper())
    except (OSError, subprocess.SubprocessError):
        raise ArtifactError("EASYPROXY_SBA_ARTIFACT_BUILD_" + label.upper()) from None


def build_aggregator(root: Path, repository: str, source_sha: str, output: Path, *, seed_secrets: dict,
                     previous_inputs: dict[str, bytes] | None = None,
                     registered_subscriptions: list[dict] | None = None) -> dict[str, bytes]:
    with phase("GENERATION_SOURCE"):
        root = root.resolve(strict=True)
        rows = inspect_checkout(root, repository, source_sha)
        row = next(row for row in rows if row["path"] == "upstreams/aggregator")
        inspect_gitlink_checkout(root, row)
    with phase("GENERATION_CONFIG"):
        if previous_inputs is not None:
            from generation_sources import validate_inputs
            validate_inputs(previous_inputs)
        require(output.is_absolute() and not str(output).startswith(("\\\\", "//")), "OUTPUT")
        output = output.resolve()
        require(not output.exists() and root not in output.parents and output != root, "OUTPUT")
        seed_secrets = configured_seed_secrets(seed_secrets)
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        env = _environment(output)
    with phase("GENERATION_RUNTIME"):
        workspace = output / "aggregator"
        _copy(root / row["path"], workspace)
        runtime = prepare_runtime(workspace, row["sourceSha"])
        (output / "runtime-provenance.json").write_text(json.dumps(runtime, indent=2), encoding="utf-8")
    with phase("GENERATION_CONFIG"):
        # 这里只物化占位符；环境不含云写凭据，诊断也不保留私有异常正文。
        materialized = output / "materialized.private.json"
        _run([sys.executable, str(root / "scripts/materialize-aggregator-config.py"),
              "--template", str(root / "deploy/upstreams/aggregator/config/config.actions.r2.json"),
              "--output", str(materialized)], output, {**env, **seed_secrets}, "config", 30)
        artifacts = output / "artifacts"
        artifacts.mkdir()
        previous_clash_stamp = None
        if previous_inputs is not None:
            # 仅把已提交稳定版作为候选；上游重新聚合，EasyProxy 必须重新检测全部节点。
            (artifacts / "crawledsubs.artifact").write_bytes(previous_inputs["internal/crawledsubs.json"])
            from subscription_sources import seed_without_registered
            (artifacts / "public-clash.artifact").write_bytes(seed_without_registered(previous_inputs["subs/clash.yaml"]))
            seeded = (artifacts / "public-clash.artifact").stat()
            previous_clash_stamp = (seeded.st_mtime_ns, seeded.st_ctime_ns, seeded.st_size)
        config = local_config(json.loads(materialized.read_text(encoding="utf-8")), artifacts)
        from subscription_sources import configure_registered
        with timed("GENERATION_COLLECT"):
            registered = configure_registered(config, registered_subscriptions or [], output)
        config_path, empty_env = output / "runtime.private.json", output / "empty.env"
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        empty_env.write_text("", encoding="utf-8")
    with phase("GENERATION_COLLECT"):
        # 这里只收集/转换候选；旧 Clash 的瞬时预筛不能删光某格式的节点。
        # 是否可发布仍由后续准确 EasyProxy 镜像的真实消费审计与晋级门禁决定。
        _run([sys.executable, "-u", "subscribe/process.py", *(["--overwrite"] if previous_inputs is None else []),
              "--skip-remark", "--invisible", "--skip-alive-check",
              "--environment", str(empty_env), "--server", str(config_path)], workspace, env, "generation", 2400)
    with phase("GENERATION_READBACK"):
        verify_runtime(workspace, runtime)
        inspect_gitlink_checkout(root, row)
        inspect_checkout(root, repository, source_sha)
    with phase("GENERATION_OUTPUTS"):
        bodies = {}
        for name in OUTPUT_NAMES:
            bodies[ARTIFACTS[name]] = _read_output(artifacts, name)
        if previous_clash_stamp is not None:
            # 预置输入的存在不算本轮输出；批准上游的本地写入会更新此文件时间。
            generated = (artifacts / "public-clash.artifact").stat()
            require((generated.st_mtime_ns, generated.st_ctime_ns, generated.st_size) != previous_clash_stamp,
                    "OUTPUT_REFRESH")
        # The approved crawler may emit HTTP entries. Publish a cache the next reader can use.
        from generation_sources import normalize_source_cache
        bodies[ARTIFACTS["crawledsubs"]] = normalize_source_cache(bodies[ARTIFACTS["crawledsubs"]])
        from subscription_sources import record_registered
        bodies["subs/clash.yaml"] = record_registered(bodies["subs/clash.yaml"], registered, output)
    with phase("GENERATION_CONVERSION"):
        # 复用纯转换函数，不调用 R2 publish/main 入口。
        spec = importlib.util.spec_from_file_location("sba_v2ray_converter", root / "scripts/publish-aggregator-v2ray.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            bodies["subs/v2ray.txt"], _ = module.build_payload(bodies["subs/mixed.txt"])
        except (ValueError, RuntimeError):
            raise ArtifactError("EASYPROXY_SBA_ARTIFACT_V2RAY") from None
    with phase("GENERATION_VALIDATION"):
        _validate(bodies, RAW)
    return bodies
