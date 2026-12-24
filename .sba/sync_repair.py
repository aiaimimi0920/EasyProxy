"""移交一次已晋级但 MiSub 部分写入的 update；不重放旧请求，不提前提交 active。"""
from contextlib import closing
import hashlib
import uuid

from aggregator_publish import RAW, PublicArtifacts, _previous, _validate
from artifact_store import ArtifactStore, SOURCE_CACHE
from audit_repair import verify_d1_schema
from coordination import Coordinator, ETAG, Permit, _encode, r2_store
from edge_repair import verify_provider_baseline
from fresh_pristine_config import configuration_matches
from generation_config_idle_parent import verify_parent_receipt
from generation_sources import normalize_source_cache, validate_inputs
from misub_sync import MiSubAPI
from publication_baseline import PublicationBaseline
from repair_context import RUNTIME_IDLE_ACTIVE_RELEASE as ACTIVE, SYNC_CONTEXT, SYNC_PARENT_RELEASE as PARENT
from request import ApplicationRequest
from worker_api import public_release

OP = 'fd4199f356e4459882bf8b3dce414d1e'
CONTROL = '80800d7f6e0ba8e7b56427f2f88718bb77e1e79730ec87bcfe5c0239a8a0f689'
ETAG_DIGEST = '7788e9a22b75003c1d89b491f7261314bef81bb0f50c78b668efba4859b06851'
BACKUP = '79847e739425da31e9cff7a078a2294af4847de2caa352620144c6da7f31513d'
AUDIT = '3c0f728d6d404e1645fc49edff4ca1ea2d32ec54aa26c71bb3c243a0f1c24023'
STABLE = 'e31f79535cb4dddd85bf1444a27569a291ef1effe1aa4e9ccfdfa3b199a05eae'
SNAPSHOT = '303c2f3f6606a3ec3f62268a00c21c2e0a354ecff75404cbfd2e04d5aade64e2'
STAGES = {'github-environment', 'ech-publication', 'pages-publication', 'aggregator-candidate',
          'aggregator-audit', 'aggregator-promotion', 'misub-managed-sync'}
TRANSITION = 'partial-sync-transition'


def require(ok):
    if not ok:
        raise RuntimeError('EASYPROXY_SBA_SYNC_RECOVERY_REJECTED')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def held(owner):
    state, etag = owner._read()
    require(digest(_encode(state)) == CONTROL and digest(etag.encode()) == ETAG_DIGEST
            and not state['retired'] and state['active'] == ACTIVE
            and state['writer'] == {'action': 'update', 'candidate': PARENT, 'operationId': OP}
            and owner.store.read() == (_encode(state), etag))
    return state, etag


def evidence(store, marker=None):
    def read(key, limit=16384):
        result = store.client.get_object(Bucket=store.bucket, Key=key)
        with closing(result['Body']) as body:
            raw = body.read(limit + 1)
        require(0 < len(raw) <= limit)
        return raw

    raw = read(f'_sba/backups/{OP}/misub.age', 120749)
    require(len(raw) == 120749 and raw.startswith(b'age-encryption.org/v1\n') and digest(raw) == BACKUP)
    prefix = f'_sba/operations/{OP}/'
    keys = {prefix + name + '.json' for name in STAGES | {'aggregator-audit-result'}}
    if marker is not None:
        keys.add(prefix + TRANSITION + '.json')
        require(read(prefix + TRANSITION + '.json') == marker)
    listing = store.client.list_objects_v2(Bucket=store.bucket, Prefix=prefix, MaxKeys=32)
    require(listing['IsTruncated'] is False and listing['KeyCount'] == len(keys)
            and {row['Key'] for row in listing['Contents']} == keys)
    for stage in STAGES:
        require(read(prefix + stage + '.json') == _encode({'operationId': OP, 'stage': stage, 'permitSha256': CONTROL}))
    require(digest(read(prefix + 'aggregator-audit-result.json')) == AUDIT)


def published(store, public):
    obj, manifest, prior = _previous(store, public, PARENT)
    require(digest(obj.body) == STABLE and manifest['run_id'] == OP and len(prior) == 7)
    bodies = {key: store.get(f'candidate/{OP}/{key}').body for key in RAW}
    _validate(bodies, RAW)
    require(all(prior[key].body == body for key, body in bodies.items()))
    return obj, manifest, prior


def previous_publication(owner, permit, store, public, baseline):
    require(type(baseline) is PublicationBaseline and baseline.recovery == 'sync111')
    baseline.assert_permit(owner, permit)
    return published(store, public)


def inspect(owner, request, root, credentials):
    require(type(request) is ApplicationRequest and request.action == 'repair' and request.context == SYNC_CONTEXT
            and request.previous == PARENT and request.application_version == '1.1.2' and configuration_matches(request.config)
            and owner.identity == request.config.identity('production') and owner.inventory_digest == request.config.inventory_digest)
    config = request.config
    before = held(owner)
    verify_parent_receipt(credentials['EASYPROXY_GITHUB_TOKEN'], SYNC_CONTEXT)
    evidence(owner.store)
    verify_d1_schema(config, root, credentials['EASYPROXY_CLOUDFLARE_API_TOKEN'])
    verify_provider_baseline(owner, config, credentials, release=PARENT)
    expected = {'schemaVersion': 1, 'applicationId': 'easyproxy-cloud', **PARENT}
    require(public_release(config.worker_origin) == public_release(config.pages_origin) == expected)
    with closing(PublicArtifacts(config.worker_origin + '/aggregator', inventory=config.inventory)) as public:
        _, _, prior = published(ArtifactStore(owner.store), public)
    inputs = {SOURCE_CACHE: normalize_source_cache(prior[SOURCE_CACHE].body), 'subs/clash.yaml': prior['subs/clash.yaml'].body}
    validate_inputs(inputs)
    with closing(MiSubAPI(config.pages_name, credentials['EASYPROXY_MISUB_ADMIN_PASSWORD'],
                          credentials['EASYPROXY_MANIFEST_TOKEN'])) as api:
        require(digest(_encode(api.snapshot())) == SNAPSHOT)
    require(held(owner) == before)
    return before, inputs


def inspect_inputs(request, root, credentials):
    config = request.config
    store = r2_store(config.account_id, config.bucket, credentials['EASYPROXY_R2_ACCESS_KEY_ID'],
                     credentials['EASYPROXY_R2_SECRET_ACCESS_KEY'])
    with closing(store.client):
        owner = Coordinator(store, config.identity('production'), config.inventory_digest)
        return inspect(owner, request, root, credentials)[1]


def begin_recovery(owner, request, root, credentials):
    (state, etag), _ = inspect(owner, request, root, credentials)
    operation = uuid.uuid4().hex
    marker = _encode({'schemaVersion': 1, 'taskId': request.task_id, 'context': request.context,
                      'previousOperationId': OP, 'previousControlSha256': CONTROL, 'previousEtagSha256': ETAG_DIGEST,
                      'backupSha256': BACKUP, 'snapshotSha256': SNAPSHOT, 'stableSha256': STABLE, 'auditSha256': AUDIT,
                      'active': ACTIVE, 'published': PARENT, 'operationId': operation, 'candidate': request.candidate})
    tag = owner.store.create_stage(OP, TRANSITION, marker)
    require(type(tag) is str and ETAG.fullmatch(tag) is not None)
    evidence(owner.store, marker)
    require(held(owner) == (state, etag))
    state['revision'] = uuid.uuid4().hex
    state['writer'] = {'operationId': operation, 'action': 'update', 'candidate': request.candidate}
    raw, new_etag = owner._write(state, etag)
    permit = Permit(operation, 'update', new_etag, raw)
    owner.assert_owned(permit)
    return permit, PublicationBaseline(operation, digest(raw), 'sync111')
