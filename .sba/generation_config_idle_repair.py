"""构建阶段未占锁的受限恢复：确认对应线上版本完整且 writer 空闲。"""
from aggregator_publish import PublicArtifacts, _previous
from artifact_store import ArtifactStore
from coordination import Coordinator, r2_store
from fresh_pristine_config import configuration_matches
from generation_config_idle_parent import verify_parent_receipt
from repair_context import (
    GENERATION_CONFIG_IDLE_ACTIVE_RELEASE as ACTIVE,
    GENERATION_CONFIG_IDLE_CONTEXT as CONTEXT,
    GENERATION_CONFIG_IDLE_PARENT_RELEASE as PARENT,
    RUNTIME_IDLE_CONTEXT, RUNTIME_IDLE_PARENT_RELEASE, RUNTIME_IDLE_ACTIVE_RELEASE,
)
from request import ApplicationRequest
from worker_api import public_release


def require(value):
    if not value:
        raise RuntimeError("EASYPROXY_SBA_WRITER_IDLE_REJECTED")


def assert_generation_config_idle(request, credentials):
    require(type(request) is ApplicationRequest and request.action == "repair" and configuration_matches(request.config))
    if request.context == RUNTIME_IDLE_CONTEXT:
        require(request.previous == RUNTIME_IDLE_PARENT_RELEASE and request.application_version == "1.1.1")
        active = RUNTIME_IDLE_ACTIVE_RELEASE
    else:
        require(request.context == CONTEXT and request.previous == PARENT and request.application_version == "1.0.31")
        active = ACTIVE
    verify_parent_receipt(credentials["EASYPROXY_GITHUB_TOKEN"], request.context)
    config = request.config
    expected_public = {"schemaVersion": 1, "applicationId": "easyproxy-cloud", **active}
    require(public_release(config.worker_origin) == expected_public
            and public_release(config.pages_origin) == expected_public)
    store = r2_store(config.account_id, config.bucket, credentials["EASYPROXY_R2_ACCESS_KEY_ID"],
                     credentials["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    public = PublicArtifacts(config.worker_origin + "/aggregator", inventory=config.inventory)
    try:
        before = store.read()
        require(before is not None)
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        require(owner.current_release() == active)
        prior, _manifest, artifacts = _previous(ArtifactStore(store), public, active)
        require(prior is not None and len(artifacts) == 7)
        require(store.read() == before)
    finally:
        public.close()
        store.client.close()
