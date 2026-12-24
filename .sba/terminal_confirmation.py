"""仅确认已提交的 update；不重新部署，不接管、重置或释放业务 writer。"""
import hashlib
import hmac

from aggregator_publish import PublicArtifacts, RUN
from artifact_store import ArtifactStore, require
from business_refresh import BusinessRefresh, STABLE, digest
from cloudflare_http import decode_object
from coordination import Coordinator, REQUIRED_CHECKS, StoreUnknown, _encode, r2_store
from sources import inspect_checkout


def fingerprint(value):
    return digest(_encode(value))


def signed(task, config, release, state, proof, credentials):
    # The scheduler has R2 access but never receives the deployment backup key.
    body = {"parentTaskId": task, "inventory": config.inventory_digest, "release": release,
            "state": state, "proof": digest(proof), "checks": sorted(REQUIRED_CHECKS["update"])}
    key = credentials["EASYPROXY_BACKUP_PASSPHRASE"].encode()
    tag = hmac.new(key, b"easyproxy-confirm-update-v1\0" + _encode(body), hashlib.sha256).hexdigest()
    return _encode({**body, "tag": tag})


def immutable(store, run, stage, body):
    try:
        store.create_stage(run, stage, body)
    except StoreUnknown:
        if store.read_stage(run, stage) != body:
            raise
    else:
        require(store.read_stage(run, stage) == body, "WRITE_UNKNOWN")


def attest(owner, permit, request, credentials, state_digest):
    owner.assert_owned(permit)
    run = permit.operation_id
    proof = owner.store.read_stage(run, "business-result")
    require(permit.action == request.action == "update" and proof, "IDENTITY")
    immutable(owner.store, run, "deployment-result", signed(request.task_id, request.config,
              request.candidate, state_digest, proof, credentials))
    owner.assert_owned(permit)


def reconcile(request, values, root, owner, store, public):
    config, c, release = request.config, request.context, request.candidate
    require(request.action == "recover" and c["mode"] == "recover", "IDENTITY")
    idle = owner._read()
    require(idle and idle[0]["active"] == release and not idle[0]["retired"] and idle[0]["writer"] is None, "IDENTITY")
    stable = store.get(STABLE)
    require(stable is not None, "STABLE_MISSING")
    run = decode_object(stable.body, require).get("run_id")
    require(type(run) is str and RUN.fullmatch(run), "STABLE_IDENTITY")
    read = lambda stage: owner.store.read_stage(run, stage)
    proof, attestation = read("business-result"), read("deployment-result")
    state = fingerprint(idle[0])
    require(proof and attestation and hmac.compare_digest(attestation, signed(c["parentTaskId"], config,
            release, state, proof, values)), "IDENTITY")
    inventory = {r["key"]: r for r in config.platform_inventory}
    rows = [inventory[row["key"]] for row in c["versions"]]
    lock = fingerprint([state, idle[1], digest(stable.body), stable.etag, digest(attestation), c["inventoryDigest"]])
    require(fingerprint(rows) == c["inventoryDigest"] and lock == c["lockDigest"] and all(
        row["versionDigest"] == fingerprint([lock, item]) for row, item in zip(c["versions"], rows)), "IDENTITY")
    claim = _encode({"writer": request.task_id, "context": fingerprint(c)})
    require(read("confirmation-owner") == claim and read("confirmation-closed") is None, "IDENTITY")
    # The durable signature covers the entire original nonce receipt. Never mint a replacement.
    recorded = decode_object(proof, require)
    require(BusinessRefresh.verify_live(owner, store, public, config, release, values, root,
            receipt=lambda data, actual: recorded["receipt"] if actual == state and
            data == {k: v for k, v in recorded.items() if k not in ("receipt", "mac")} else ""), "IDENTITY")
    inspect_checkout(root, config.repository, request.source_sha)
    require(read("confirmation-owner") == claim and read("business-result") == proof and
            read("deployment-result") == attestation and store.get(STABLE) == stable and owner._read() == idle, "IDENTITY")
    immutable(owner.store, run, "confirmation-closed", claim)
    require(owner._read() == idle and store.get(STABLE) == stable, "STABLE_DRIFT")
    return dict.fromkeys(("lock-owner-verified", "resource-versions-verified", "data-preserved", "service-ready",
                          "lock-released", "recover-completed", "backup-created", "suite-published"), True)


def confirm_update(request, values, root):
    config = request.config
    store = r2_store(config.account_id, config.bucket, values["EASYPROXY_R2_ACCESS_KEY_ID"],
                     values["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    public = None
    try:
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        public = PublicArtifacts(config.worker_origin + "/aggregator",
            **({"inventory": config.inventory} if config.custom_worker_origin is not None else {}))
        return reconcile(request, values, root, owner, ArtifactStore(store), public)
    finally:
        if public is not None:
            public.close()
        store.client.close()
