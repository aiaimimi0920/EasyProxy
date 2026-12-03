"""准确 1.0.29 GENERATION_CONFIG_UNKNOWN 后的只读门禁；确认 1.0.28 现场完整且 writer 空闲。"""
from aggregator_publish import PublicArtifacts, _previous
from artifact_store import ArtifactStore
from coordination import Coordinator, r2_store
from fresh_pristine_config import configuration_matches
from generation_config_idle_parent import verify_parent_receipt
from repair_context import (
    GENERATION_CONFIG_IDLE_ACTIVE_RELEASE as ACTIVE,
    GENERATION_CONFIG_IDLE_CONTEXT as CONTEXT,
    GENERATION_CONFIG_IDLE_PARENT_RELEASE as PARENT,
)
from request import ApplicationRequest
from worker_api import public_release


def require(value):
    if not value:
        raise RuntimeError("EASYPROXY_SBA_WRITER_IDLE_REJECTED")


def assert_generation_config_idle(request, credentials):
    require(type(request) is ApplicationRequest and request.action == "repair"
            and request.context == CONTEXT and request.previous == PARENT
            and request.application_version == "1.0.31" and configuration_matches(request.config))
    verify_parent_receipt(credentials["EASYPROXY_GITHUB_TOKEN"])
    config = request.config
    expected_public = {"schemaVersion": 1, "applicationId": "easyproxy-cloud", **ACTIVE}
    require(public_release(config.worker_origin) == expected_public
            and public_release(config.pages_origin) == expected_public)
    store = r2_store(config.account_id, config.bucket, credentials["EASYPROXY_R2_ACCESS_KEY_ID"],
                     credentials["EASYPROXY_R2_SECRET_ACCESS_KEY"])
    public = PublicArtifacts(config.worker_origin + "/aggregator", inventory=config.inventory)
    try:
        before = store.read()
        require(before is not None)
        owner = Coordinator(store, config.identity("production"), config.inventory_digest)
        require(owner.current_release() == ACTIVE)
        prior, _manifest, artifacts = _previous(ArtifactStore(store), public, ACTIVE)
        require(prior is not None and len(artifacts) == 7)
        require(store.read() == before)
    finally:
        public.close()
        store.client.close()
