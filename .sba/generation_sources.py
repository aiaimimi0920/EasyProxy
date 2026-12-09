"""只读带入已提交稳定版的来源与节点候选；健康结论必须重新审计。"""
import json
from urllib.parse import urlsplit

from aggregator_publish import PublicArtifacts, _previous, _validate
from artifact_store import ArtifactStore, MAX_BYTES, SOURCE_CACHE, require
from cloudflare_http import decode_object
from coordination import Coordinator, r2_store


def _validated_sources(raw: bytes, *, drop_http: bool) -> tuple[dict, bool]:
    require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES, "SOURCE_CACHE")
    rows = decode_object(raw, lambda valid, _: require(valid, "SOURCE_CACHE"))
    require(0 < len(rows) <= 100000, "SOURCE_CACHE")
    dropped = []
    try:
        for url, metadata in rows.items():
            parsed = urlsplit(url)
            require(parsed.hostname and parsed.username is None and parsed.password is None
                    and not parsed.fragment and type(metadata) is dict, "SOURCE_CACHE")
            if drop_http and parsed.scheme == "http":
                dropped.append(url)
            else:
                require(parsed.scheme == "https", "SOURCE_CACHE")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        require(False, "SOURCE_CACHE")
    for url in dropped:
        del rows[url]
    require(bool(rows), "SOURCE_CACHE")
    return rows, bool(dropped)


def validate_sources(raw: bytes) -> dict:
    return _validated_sources(raw, drop_http=False)[0]


def normalize_source_cache(raw: bytes) -> bytes:
    """Drop legacy cleartext crawler entries; never rewrite them into HTTPS URLs."""
    rows, dropped = _validated_sources(raw, drop_http=True)
    return json.dumps(rows, separators=(",", ":")).encode("utf-8") if dropped else raw


def validate_inputs(inputs: dict[str, bytes]) -> None:
    _validate(inputs, {SOURCE_CACHE, "subs/clash.yaml"})
    validate_sources(inputs[SOURCE_CACHE])


def load_previous_inputs(config, expected_release: dict, credentials: dict) -> dict[str, bytes]:
    store = r2_store(config.account_id, config.bucket, credentials["EASYPROXY_R2_ACCESS_KEY_ID"],
                     credentials["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    public = None
    try:
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        before = owner._read()
        require(before is not None and before[0]["active"] == expected_release, "SOURCE_CACHE_IDENTITY")
        public = PublicArtifacts(config.worker_origin + "/aggregator",
            **({"inventory": config.inventory} if config.custom_worker_origin is not None else {}))
        _, _, artifacts = _previous(ArtifactStore(store), public, expected_release)
        # Verify the original stored bytes and public artifacts before adapting the private seed.
        inputs = {SOURCE_CACHE: normalize_source_cache(artifacts[SOURCE_CACHE].body),
                  "subs/clash.yaml": artifacts["subs/clash.yaml"].body}
        validate_inputs(inputs)
        require(owner._read() == before, "SOURCE_CACHE_DRIFT")
        return inputs
    finally:
        if public is not None:
            public.close()
        store.client.close()
