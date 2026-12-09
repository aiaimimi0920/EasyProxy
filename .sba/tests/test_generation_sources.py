"""来源与节点候选只来自完整验证的旧稳定版；严格只读，不复用健康数据。"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import generation_sources as sources
from artifact_store import ArtifactError, Object
import test_aggregator_publish as publication
from test_aggregator_publish import deployed, OLD


SAFE_CACHE = b'{"https://fixture.invalid/sub":{"push_to":["public"]}}'
LEGACY_CACHE = SAFE_CACHE[:-1] + b', "http://legacy.invalid/sub?token=private":{}}'


@pytest.mark.parametrize("body", [b'[]', b'{}', b'not-json', b'{"file:///private":{}}',
    b'{"https://fixture.invalid/sub":[]}', b'{"https://user:secret@fixture.invalid/sub":{}}'])
def test_untrusted_cache_is_rejected_without_exposing_its_content(body):
    with pytest.raises(ArtifactError, match="SOURCE_CACHE") as caught:
        sources.validate_sources(body)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("body", [
    b'{"http://legacy.invalid/sub":{}}',
    SAFE_CACHE[:-1] + b', "file:///private":{}}',
    SAFE_CACHE[:-1] + b', "http://secret@legacy.invalid/sub":{}}',
    SAFE_CACHE[:-1] + b', "http://legacy.invalid/sub":[]}',
    SAFE_CACHE[:-1] + b', "https://fixture.invalid/sub":{}}',
])
def test_source_cache_recovery_does_not_hide_other_validation_errors(body):
    with pytest.raises(ArtifactError, match="SOURCE_CACHE") as caught:
        sources.normalize_source_cache(body)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("drift", [None, "version", "artifact", "control", "legacy-http"])
def test_load_requires_owned_stable_integrity_and_unchanged_control_and_never_writes(monkeypatch, drift):
    import aggregator_publish
    monkeypatch.setattr(aggregator_publish, "inspect_checkout", lambda *_: [{"path": "upstreams/aggregator", "sourceSha": "e" * 40}])
    if drift == "legacy-http":
        # Model the already-published mixed cache with the real digest/manifest path.
        with pytest.raises(ArtifactError, match="SOURCE_CACHE"):
            sources.validate_sources(LEGACY_CACHE)
        monkeypatch.setattr(publication, "BODIES", {**publication.BODIES, "internal/crawledsubs.json": LEGACY_CACHE})
    owner, objects, public, _, _ = deployed()
    closed = []
    owner.store.client = SimpleNamespace(close=lambda: closed.append("store"))
    public.close = lambda: closed.append("public")
    config = SimpleNamespace(account_id=owner.store.account_id, bucket=owner.store.bucket,
        inventory_digest=owner.inventory_digest, worker_origin=public.origin.removesuffix("/aggregator"),
        custom_worker_origin=None, identity=lambda _: owner.identity)
    monkeypatch.setattr(sources, "r2_store", lambda *_: owner.store)
    monkeypatch.setattr(sources, "ArtifactStore", lambda _: objects)
    monkeypatch.setattr(sources, "PublicArtifacts", lambda *_: public)
    if drift == "artifact":
        objects.objects["internal/crawledsubs.json"] = Object(b'{}', '"' + '0' * 32 + '"')
    elif drift == "control":
        verify = public.verify
        def change(key, body):
            verify(key, body)
            owner.store.etag = '"' + 'f' * 32 + '"'
        public.verify = change
    expected = {**OLD, "sourceSha": "0" * 40} if drift == "version" else OLD
    before = (list(owner.store.writes), list(objects.writes), dict(owner.store.stages))
    credentials = dict.fromkeys(("EASYPROXY_R2_ACCESS_KEY_ID", "EASYPROXY_R2_SECRET_ACCESS_KEY"), "fixture")
    if drift == "legacy-http":
        inputs = sources.load_previous_inputs(config, expected, credentials)
        assert inputs["internal/crawledsubs.json"] == SAFE_CACHE
        assert inputs["subs/clash.yaml"] == objects.get("subs/clash.yaml").body
        assert objects.get("internal/crawledsubs.json").body == LEGACY_CACHE
    elif drift:
        with pytest.raises(ArtifactError):
            sources.load_previous_inputs(config, expected, credentials)
    else:
        assert sources.load_previous_inputs(config, expected, credentials) == {
            key: objects.get(key).body for key in ("internal/crawledsubs.json", "subs/clash.yaml")}
    assert before == (owner.store.writes, objects.writes, owner.store.stages)
    assert "store" in closed and (drift == "version" or "public" in closed)


@pytest.mark.parametrize("mutation", ["missing", "extra", "bad-clash", "empty-clash", "bad-cache"])
def test_previous_inputs_cannot_inject_health_results_or_unvalidated_candidate_data(mutation):
    inputs = {"internal/crawledsubs.json": b'{"https://fixture.invalid/sub":{}}',
              "subs/clash.yaml": b'proxies: [{name: fixture, type: http, server: "127.0.0.1", port: 9}]\n'}
    sources.validate_inputs(inputs)
    if mutation == "missing": inputs.pop("subs/clash.yaml")
    elif mutation == "extra": inputs["subs/effective.json"] = b'{"healthy":true}'
    elif mutation == "bad-clash": inputs["subs/clash.yaml"] = b'not: proxies'
    elif mutation == "empty-clash": inputs["subs/clash.yaml"] = b'proxies: []'
    else: inputs["internal/crawledsubs.json"] = b'{"file:///private":{}}'
    with pytest.raises(ArtifactError): sources.validate_inputs(inputs)
