"""用本机 MiSub HTTP、内存条件写和真实发布清单验证写后继续与只读复用。"""
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import business_refresh as business
import confirmed_result
import refresh_metrics as metrics
from aggregator_audit import persist_audit_evidence
from aggregator_publish import publish_candidate, promote_candidate
from artifact_store import ArtifactError, Object
from coordination import CoordinationError, _encode
from diagnostics import phase
from misub_sync import MiSubError, sync_misub
from refresh_context import REFRESH_SECRETS
from test_aggregator_publish import BODIES, Objects, URI
from test_coordination import CHECKS, IDENTITY, OLD, state
from test_misub_sync import held, wire, PROJECT, INVENTORY, ROOT


def prepare(monkeypatch, wire, *, age=0, lost=False):
    owner, permit, public, _, audit = held()
    objects = public.objects = Objects(owner.store)
    config = SimpleNamespace(identity=lambda purpose: IDENTITY, inventory_digest=owner.inventory_digest,
                             configuration=lambda: {"approved": True}, pages_name=PROJECT,
                             worker_origin=public.origin.removesuffix("/aggregator"))
    credentials = dict.fromkeys(REFRESH_SECRETS, "fixture-private")
    credentials.update(EASYPROXY_MISUB_ADMIN_PASSWORD="fixture-admin", EASYPROXY_MANIFEST_TOKEN="fixture-manifest",
                       EASYPROXY_ECH_TOKEN="fixture-ech")

    def context(**kwargs):
        return business.BusinessRefresh(owner, objects, public, config, OLD, audit.image,
            kwargs.get("bodies", BODIES), kwargs.get("credentials", credentials), kwargs.get("registered", []),
            int(time.time()) - age)

    session = context()
    candidate = publish_candidate(owner, permit, objects, public, BODIES)
    persist_audit_evidence(owner, permit, audit)
    if lost:
        objects.failed_key = business.STABLE
        wire["mode"] = "lost"
    promotion = promote_candidate(owner, permit, objects, public, candidate, audit=audit, root=ROOT, reconcile=True)
    session.published(owner, permit, promotion)
    monkeypatch.setattr(business, "verify_public", lambda *_: {**promotion, "checks": {
        "release-versions-verified": True, "published-subscriptions-verified": True, "pages-frontend-verified": True}})

    def sync():
        return sync_misub(owner, permit, candidate, audit, public, ROOT, INVENTORY, business=session,
            admin_password="fixture-admin", manifest_token="fixture-manifest", ech_token="fixture-ech")

    def finish():
        assert sync()["checks"]["misub-refreshed"]
        session.save(permit, audit)
        owner.store.fail_after_commit = lost
        owner.commit_verified(permit, CHECKS["deploy"], reconcile=True)

    return SimpleNamespace(**locals())


def test_three_lost_acknowledgements_then_read_only_hit(monkeypatch, wire):
    with metrics.collecting() as values:
        p = prepare(monkeypatch, wire, lost=True)
        p.finish()
        assert p.objects.writes.count(business.STABLE) == len(wire["saves"]) == 1
        assert state(p.owner.store)["writer"] is None
        proof = p.owner.store.read_stage(p.permit.operation_id, business.STAGE)
        assert all(value.encode() not in proof for value in [URI, *p.credentials.values()])
        assert p.context().reuse(ROOT)
        assert len(wire["saves"]) == 1 and len(p.owner.store.writes) == 2
        assert set(values) == set(metrics.EVENTS)


def test_expired_or_changed_inputs_never_reuse(monkeypatch, wire):
    p = prepare(monkeypatch, wire)
    p.finish()
    assert not p.context(registered=[{"id": "different"}]).reuse(ROOT)
    assert not p.context(credentials={**p.credentials, "EASYPROXY_ECH_TOKEN": "new"}).reuse(ROOT)
    assert not p.context(bodies={**BODIES, "subs/clash.yaml": BODIES["subs/clash.yaml"] + b"\n"}).reuse(ROOT)
    p.config.configuration = lambda: {"approved": False}
    assert not p.context().reuse(ROOT)
    p.config.configuration = lambda: {"approved": True}
    now = time.time()
    monkeypatch.setattr(business.time, "time", lambda: now + business.TTL_SECONDS)
    assert not p.context().reuse(ROOT)
    monkeypatch.setattr(business.time, "time", lambda: now - 30)
    assert not p.context().reuse(ROOT)
    assert wire["exports"] == 3


@pytest.mark.parametrize("fault", ["proof", "audit", "etag", "artifact", "manifest", "snapshot", "busy", "aba"])
def test_live_drift_rejects_without_writes(monkeypatch, wire, fault):
    p = prepare(monkeypatch, wire)
    p.finish()
    store, key = p.owner.store, p.permit.operation_id
    if fault == "proof":
        record = json.loads(store.stages[key, business.STAGE])
        store.stages[key, business.STAGE] = _encode({**record, "started": record["started"] + 5})
    if fault == "audit":
        store.stages[key, "aggregator-audit-result"] += b" "
    if fault == "etag":
        p.objects.objects[business.STABLE] = Object(p.session.publication.body, '"' + '0' * 32 + '"')
    if fault == "artifact":
        p.objects.objects["subs/mixed.txt"] = Object(b"drift", p.session.publication.etag)
    if fault == "manifest":
        wire["mode"] = "wrong-manifest"
    if fault == "snapshot":
        next(row for row in wire["data"]["subscriptions"] if row["id"] == "proxy_runtime_node_1")["input"] = "wrong"
    if fault == "busy":
        p.owner.begin("refresh", OLD, previous=OLD)
    if fault == "aba":
        verify = business.verify_public
        def change(*args):
            p.owner.abort_unpublished_refresh(p.owner.begin("refresh", OLD, previous=OLD))
            return verify(*args)
        monkeypatch.setattr(business, "verify_public", change)
    writes = list(p.objects.writes)
    with pytest.raises((MiSubError, ArtifactError, CoordinationError)):
        p.context().reuse(ROOT)
    assert len(wire["saves"]) == 1 and p.objects.writes == writes


@pytest.mark.parametrize("mode", ["lost", "server-error", "redirect"])
def test_no_replay_or_unlock_on_uncertain_sync(monkeypatch, wire, mode):
    p = prepare(monkeypatch, wire)
    wire["mode"] = mode
    if mode == "lost":
        p.objects.objects[business.STABLE] = Object(p.session.publication.body, '"' + '1' * 32 + '"')
    with pytest.raises((MiSubError, ArtifactError)):
        p.finish()
    assert len(wire["saves"]) == 1 and state(p.owner.store)["writer"] is not None
    assert p.owner.store.read_stage(p.permit.operation_id, business.STAGE) is None


def test_safe_timers_are_exclusive_and_scoped(monkeypatch, tmp_path, capsys):
    ticks = iter(n * 10_000_000 for n in range(12))
    monkeypatch.setattr(metrics.time, "monotonic_ns", lambda: next(ticks))
    with metrics.collecting() as values:
        for name in ("GENERATION_COLLECT", "GENERATION_OUTPUTS", "CANDIDATE", "AUDIT", "PROMOTION", "SYNC"):
            with phase(name):
                if name == "AUDIT":
                    metrics.node_duration(6_000_000)
    assert metrics.durations(values) == {"refresh-collect": 10, "refresh-subscriptions": 10, "refresh-r2": 20,
                                         "refresh-nodes": 6, "refresh-audit": 4, "refresh-misub": 10}
    metrics.write_metrics(tmp_path, values)
    metrics.relay_file(tmp_path)
    assert capsys.readouterr().out.strip() == metrics.line(values)
    for suffix in ("refresh-audit=1 secret", "refresh-nodes=1 refresh-nodes=2", "refresh-r2=3600001",
                   "refresh-any=1", "refresh-reused=0", "refresh-nodes=0\nprivate"):
        metrics.relay([metrics.PREFIX + suffix])
    assert not capsys.readouterr().out


def test_reaped_executor_may_only_confirm_its_own_exact_committed_revision(monkeypatch, wire):
    p = prepare(monkeypatch, wire)
    p.sync()
    p.config.account_id, p.config.bucket = IDENTITY["accountId"], IDENTITY["bucket"]
    p.config.custom_worker_origin, p.config.repository = None, IDENTITY["repository"]
    request = SimpleNamespace(action="deploy", config=p.config, candidate=OLD, source_sha=OLD["sourceSha"],
                              previous=None, task_id="dc-" + "a" * 32, credentials=lambda _: p.credentials)
    key = "5" * 64
    p.owner.store.client = SimpleNamespace(close=lambda: None)
    p.public.close = lambda: None
    monkeypatch.setattr(confirmed_result, "inspect_checkout", lambda *_: None)
    monkeypatch.setattr(confirmed_result, "r2_store", lambda *_: p.owner.store)
    monkeypatch.setattr(confirmed_result, "PublicArtifacts", lambda *_: p.public)
    monkeypatch.setattr(confirmed_result, "ArtifactStore", lambda *_: p.objects)

    def confirm(nonce=key):
        return confirmed_result.confirm(request, ROOT, {"EP_RESULT_NONCE": nonce})

    def checkpoint(state_digest):
        p.session.save(p.permit, p.audit, receipt=lambda proof: confirmed_result.seal(request, key, proof, state_digest))
        with pytest.raises(ArtifactError, match="IDENTITY"):
            confirm()  # proof exists but the writer has not committed yet

    p.owner.commit_verified(p.permit, CHECKS["deploy"], before_commit=checkpoint)
    assert confirm() == {**CHECKS["deploy"], "refresh-result-reconciled": True}
    with pytest.raises(ArtifactError, match="IDENTITY"):
        confirm("6" * 64)
    request.task_id = "dc-" + "b" * 32
    with pytest.raises(ArtifactError, match="IDENTITY"):
        confirm()
    request.task_id = "dc-" + "a" * 32
    p.owner.abort_unpublished_refresh(p.owner.begin("refresh", OLD, previous=OLD))
    with pytest.raises(ArtifactError, match="IDENTITY"):
        confirm()
    assert len(wire["saves"]) == 1 and len(p.owner.store.writes) == 4


def test_terminal_confirmation_is_scoped_and_never_replays(monkeypatch, wire):
    import terminal_confirmation as tc
    from request import confirmation_context, RequestError

    p = prepare(monkeypatch, wire)
    p.sync()
    p.credentials["EASYPROXY_BACKUP_PASSPHRASE"] = "deployment-only"
    p.config.repository = IDENTITY["repository"]
    p.config.platform_inventory = [{"key": "target-" + str(i)} for i in range(7)]
    p.owner.commit_verified(p.permit, CHECKS["deploy"], before_commit=lambda state:
        p.session.save(p.permit, p.audit, receipt=lambda proof: "a" * 64))
    monkeypatch.setattr(tc, "inspect_checkout", lambda *_: None)
    control, run = p.owner.store, p.permit.operation_id
    stage = lambda name: control.read_stage(run, name)
    original = p.owner._read()
    parent, child = "dc-" + "b" * 32, "dc-" + "c" * 32
    state_hash = tc.fingerprint(original[0])
    attestation = tc.signed(parent, p.config, OLD, state_hash, stage("business-result"), p.credentials)
    control.create_stage(run, "deployment-result", attestation)
    stable = p.objects.get(tc.STABLE)
    inventory = tc.fingerprint(p.config.platform_inventory)
    lock = tc.fingerprint([state_hash, original[1], tc.digest(stable.body), stable.etag, tc.digest(attestation), inventory])
    context = dict(mode="recover", instanceId="dc-" + "d" * 32, parentTaskId=parent, parentRunId=123,
        inventoryDigest=inventory, lockDigest=lock, stage="rebind-and-refresh", completed=[], requestDigest="c"*64,
        resultDigest="d"*64, journalDigest="e"*64, evidenceDigest="f"*64,
        versions=[dict(key=item["key"], versionDigest=tc.fingerprint([lock,item])) for item in p.config.platform_inventory])
    req = SimpleNamespace(context=context, action="recover", task_id=child, candidate=OLD, config=p.config,
                          source_sha=OLD["sourceSha"])
    def confirm():
        return tc.reconcile(req, p.credentials, ROOT, p.owner, p.objects, p.public)
    confirmation_context({"context": context, "taskId": child}, p.config)
    for change in [dict(mode="resume"), dict(stage="other"), dict(completed=["unknown"]), dict(parentTaskId=child)]:
        with pytest.raises(RequestError):
            confirmation_context({"context": {**context, **change}, "taskId": child}, p.config)
    with pytest.raises(ArtifactError):
        confirm()
    control.create_stage(run, "confirmation-owner", _encode({"writer": child, "context": tc.fingerprint(context)}))
    for change in [dict(lockDigest="0"*64), dict(parentTaskId=child), dict(evidenceDigest="1"*64)]:
        req.context = {**context, **change}
        with pytest.raises(ArtifactError):
            confirm()
    req.context = context
    writes = list(p.objects.writes)
    assert confirm()["recover-completed"] and stage("confirmation-closed") == stage("confirmation-owner")
    with pytest.raises(ArtifactError):
        confirm()
    assert p.owner._read() == original and writes == p.objects.writes and len(wire["saves"]) == 1


def test_scheduled_upgrade_from_legacy_then_no_new_writer_on_hit(monkeypatch, wire, tmp_path):
    import refresh
    from coordination import Coordinator
    from suite_config import SuiteConfig
    from test_aggregator_publish import Public, audit, stage
    from test_coordination import MemoryStore

    config = SuiteConfig(IDENTITY["accountId"], IDENTITY["repository"], IDENTITY["environment"], PROJECT,
                         "fixture", "account", "b" * 32, "fixture-db", IDENTITY["bucket"], "testing")
    control = MemoryStore()
    control.client = SimpleNamespace(close=lambda: None)
    objects = Objects(control)
    public = Public(objects)
    public.close = lambda: None
    owner = Coordinator(control, IDENTITY, config.inventory_digest)
    initial = owner.begin("deploy", OLD)
    stage(owner, objects, public, initial)
    owner.commit_verified(initial, CHECKS["deploy"])
    image = audit(initial, public).image
    credentials = dict.fromkeys(REFRESH_SECRETS, "fixture-private")
    credentials.update(EASYPROXY_MISUB_ADMIN_PASSWORD="fixture-admin", EASYPROXY_MANIFEST_TOKEN="fixture-manifest",
                       EASYPROXY_ECH_TOKEN="fixture-ech")
    audits = []

    def probe(owner, permit, *_args, **_kwargs):
        receipt = audit(permit, public)
        persist_audit_evidence(owner, permit, receipt)
        audits.append(permit.operation_id)
        return receipt

    def verify(*_args):
        raw = objects.get(business.STABLE).body
        manifest = json.loads(raw)
        return {"runId": manifest["run_id"], "manifestSha256": business.digest(raw), "counts": manifest["counts"],
                "checks": {"release-versions-verified": True, "published-subscriptions-verified": True,
                           "pages-frontend-verified": True}}

    monkeypatch.setattr(refresh, "r2_store", lambda *_: control)
    monkeypatch.setattr(refresh, "ArtifactStore", lambda *_: objects)
    monkeypatch.setattr(refresh, "PublicArtifacts", lambda *_: public)
    monkeypatch.setattr(refresh, "inspect_checkout", lambda *_: None)
    monkeypatch.setattr(refresh, "audit_candidate", probe)
    monkeypatch.setattr(refresh, "verify_public", verify)
    monkeypatch.setattr(business, "verify_public", verify)
    for index in range(3):
        if index == 2:
            credentials["EASYPROXY_ECH_TOKEN"] = "rotated"
        with metrics.collecting() as values:
            result = refresh.refresh_suite(config, OLD, ROOT, image, BODIES, tmp_path / str(index),
                credentials=credentials, refresh_inputs=([], int(time.time())))
        assert result["checks"] == CHECKS["refresh"]
        assert bool(values.get("reused")) == (index == 1)
        assert len(audits) == len(wire["saves"]) == (2 if index == 2 else 1)
        assert len(control.writes) == (6 if index == 2 else 4)
