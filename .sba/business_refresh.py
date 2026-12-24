"""短期的已验证业务结果；不保存 URL、节点、快照、配置值或可重放的写许可。"""
from __future__ import annotations

import hashlib
import hmac
import time

from aggregator_audit import candidate_digest
from aggregator_publish import Candidate, RAW, RUN, _previous
from artifact_store import require
from audit_image import image_identity
from cloudflare_http import decode_object
from coordination import ETAG, StoreUnknown, _encode
from misub_sync import MiSubAPI, check_manifest, check_settings, desired_state, _preserved
from refresh_context import REFRESH_SECRETS
from refresh_metrics import recorded
from subscription_sources import registered_sources
from verify_public import verify_public


TTL_SECONDS = 900
STABLE = "manifests/stable.json"
STAGE = "business-result"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def mac(credentials, domain, value):
    key = credentials["EASYPROXY_R2_SECRET_ACCESS_KEY"].encode("utf-8")
    return hmac.new(key, b"easyproxy-business-v1:" + domain.encode("ascii") + b"\0" + _encode(value),
                    hashlib.sha256).hexdigest()


class BusinessRefresh:
    def __init__(self, owner, store, public, config, release, image, bodies, credentials, registered, started):
        require(store.store is owner.store and config.inventory_digest == owner.inventory_digest
                and config.identity("production") == owner.identity, "IDENTITY")
        self.owner, self.store, self.public = owner, store, public
        self.config, self.release, self.credentials = config, release, credentials
        self.started, self.registered = started, registered
        self.live = self.publication = None
        # Docker image IDs include builder timestamps. Bind the approved binary, base, platform,
        # source and scope; the exact original image ID remains pinned in the audit evidence.
        image_spec = image_identity(image)
        image_spec.pop("imageId")
        self.candidate = candidate_digest(Candidate("0" * 32, bodies))
        self.inputs = mac(credentials, "inputs", [owner.identity, owner.inventory_digest, config.configuration(),
            release, image_spec, self.candidate, registered, {k: credentials[k] for k in REFRESH_SECRETS
                                                           if k != "EASYPROXY_R2_SECRET_ACCESS_KEY"}])

    def observe(self, snapshot, sources):
        self.live = mac(self.credentials, "misub", [snapshot, sources])

    def published(self, owner, permit, promotion):
        require(owner is self.owner and promotion["runId"] == permit.operation_id, "IDENTITY")
        owner.assert_owned(permit)
        current = self.store.get(STABLE)
        require(current is not None and digest(current.body) == promotion["manifestSha256"], "STABLE_DRIFT")
        self.publication = current

    def confirm_publication(self, owner, permit):
        require(owner is self.owner and self.publication is not None, "IDENTITY")
        owner.assert_owned(permit)
        current, manifest, _ = _previous(self.store, self.public, self.release)
        require(current == self.publication and manifest["run_id"] == permit.operation_id, "STABLE_DRIFT")
        self.public.verify(STABLE, current.body)
        owner.assert_owned(permit)

    def save(self, permit, audit, *, receipt=None):
        self.owner.assert_owned(permit)
        require(self.live is not None and audit.operation_id == permit.operation_id
                and audit.candidate_digest == self.candidate and self.publication is not None
                and self.store.get(STABLE) == self.publication, "STABLE_DRIFT")
        raw = self.owner.store.read_stage(permit.operation_id, "aggregator-audit-result")
        require(raw is not None, "AUDIT")
        evidence = decode_object(raw, require)
        require(evidence.get("auditSha256") == digest(audit.body) and evidence.get("image") == image_identity(audit.image)
                and evidence.get("operationId") == permit.operation_id and evidence.get("candidateDigest") == self.candidate
                and evidence.get("cleanupConfirmed") is True and evidence.get("compatProbeOk") is True
                and evidence.get("invalidUriCount") == 0, "AUDIT")
        record = {"schemaVersion": 1, "run": permit.operation_id, "started": self.started, "inputs": self.inputs,
                  "audit": digest(raw), "manifest": digest(self.publication.body), "etag": self.publication.etag,
                  "live": self.live}
        record["receipt"] = receipt(record) if receipt else None
        body = _encode({**record, "mac": mac(self.credentials, "proof", record)})
        self.owner.assert_owned(permit)
        try:
            etag = self.owner.store.create_stage(permit.operation_id, STAGE, body)
            require(type(etag) is str and ETAG.fullmatch(etag), "WRITE_UNKNOWN")
        except StoreUnknown:
            # No retry: the exact private readback below is the only acceptable acknowledgement.
            if self.owner.store.read_stage(permit.operation_id, STAGE) != body:
                raise
        else:
            require(self.owner.store.read_stage(permit.operation_id, STAGE) == body, "READBACK_UNKNOWN")
        self.owner.assert_owned(permit)

    def reuse(self, root):
        return self.verify_live(self.owner, self.store, self.public, self.config, self.release, self.credentials,
                                root, expected=self)

    @staticmethod
    def verify_live(owner, store, public, config, release, credentials, root, *, expected=None, receipt=None):
        require((expected is None) != (receipt is None) and owner.store is store.store
                and owner.identity == config.identity("production") and owner.inventory_digest == config.inventory_digest,
                "IDENTITY")
        # Read-only optimistic window. Every writer transition changes revision, including abort.
        idle = owner._read()
        require(idle and not idle[0]["retired"] and idle[0]["writer"] is None
                and idle[0]["active"] == release, "IDENTITY")
        current = store.get(STABLE)
        require(current is not None, "STABLE_MISSING")
        run = decode_object(current.body, require).get("run_id")
        require(type(run) is str and RUN.fullmatch(run), "STABLE_IDENTITY")
        raw = owner.store.read_stage(run, STAGE)
        if raw is None:  # pre-1.2.0
            return False
        proof = decode_object(raw, require)
        signature = proof.pop("mac", None)
        require(set(proof) == {"schemaVersion", "run", "started", "inputs", "audit", "manifest", "etag", "live", "receipt"}
                and type(proof["schemaVersion"]) is int and proof["schemaVersion"] == 1 and proof["run"] == run
                and type(proof["started"]) is int and type(signature) is str and signature.isascii(), "AUDIT")
        if expected and proof["inputs"] != expected.inputs:
            return False  # changed input or credential rotation
        require(hmac.compare_digest(signature, mac(credentials, "proof", proof)), "AUDIT")
        if receipt:
            tag = proof.pop("receipt")
            require(type(tag) is str and tag.isascii() and hmac.compare_digest(tag, receipt(proof, digest(_encode(idle[0])))),
                    "IDENTITY")
        if expected and not 0 <= time.time() - proof["started"] < TTL_SECONDS:
            return False
        evidence = owner.store.read_stage(run, "aggregator-audit-result")
        require(evidence is not None and digest(evidence) == proof["audit"], "AUDIT")
        stable, manifest, prior = _previous(store, public, release)
        require(stable == current and current.etag == proof["etag"] and digest(current.body) == proof["manifest"]
                and (not expected or candidate_digest(Candidate(run, {k: prior[k].body for k in RAW})) == expected.candidate),
                "STABLE_DRIFT")
        verified = verify_public(config, release, root)
        require(verified["runId"] == run and verified["manifestSha256"] == proof["manifest"]
                and verified["counts"] == manifest["counts"] and verified["checks"] == {
                    "release-versions-verified": True, "published-subscriptions-verified": True,
                    "pages-frontend-verified": True}, "STABLE_DRIFT")
        uris = decode_object(prior["subs/effective.json"].body, require)["stable_available_uris"]
        api = MiSubAPI(config.pages_name, credentials["EASYPROXY_MISUB_ADMIN_PASSWORD"],
                       credentials["EASYPROXY_MANIFEST_TOKEN"])
        try:
            snapshot = api.snapshot()
            check_settings(api)
            require(not expected or registered_sources(snapshot["subscriptions"]) == expected.registered, "IDENTITY")
            desired = desired_state(root, snapshot, uris, config.worker_origin,
                                    credentials["EASYPROXY_ECH_TOKEN"], "sba-" + run)
            _preserved(snapshot, desired, snapshot)
            sources = check_manifest(api, snapshot, desired)
            require(api.snapshot() == snapshot, "STABLE_DRIFT")
            if proof["live"] != mac(credentials, "misub", [snapshot, sources]):
                return False
        finally:
            api.close()
        require(store.get(STABLE) == current and owner._read() == idle, "STABLE_DRIFT")
        if expected and not 0 <= time.time() - proof["started"] < TTL_SECONDS:
            return False
        if expected:
            recorded("reused")
        return True
