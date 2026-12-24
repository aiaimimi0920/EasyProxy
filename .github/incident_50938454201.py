"""One incident only. No raw provider responses, data, secrets or exception text in logs."""
import hashlib
import os
from pathlib import Path
import re
import sys
import traceback
import uuid
from contextlib import closing

ROOT = Path('original').resolve(strict=True)
sys.path.insert(0, str(ROOT / '.sba'))
from aggregator_publish import RAW, PublicArtifacts, _previous, _validate
from artifact_store import ArtifactStore
from cloudflare_http import decode_object, secure_session
from coordination import Coordinator, ETAG, _encode, r2_store
from misub_sync import MiSubAPI, PROFILE, desired_state, _preserved, quota_filtered_expected
from refresh_context import context, object_json
from verify_public import verify_public

OP = '5087c4fcfd6440a5aff48e4eddc3374c'
RELEASE = {'sourceSha': '957279ae0c34bd722c29fa3c93ec95c697a6e20d', 'applicationVersion': '1.0.37'}
STABLE = 'c121b445e9ffef3804a77a616adae607c5e4ecfdeb8fc6010b9576316506b79d'
PREFIX = '_sba/operations/' + OP + '/'
STAGES = {'aggregator-candidate', 'aggregator-audit', 'aggregator-promotion', 'misub-managed-sync'}
ENV = os.environ


def check(ok, *_):
    if not ok:
        raise RuntimeError('incident rejected')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inactive():
    with closing(secure_session()) as session:
        def github(path):
            with session.get('https://api.github.com/repos/aiaimimi0920/EasyProxy/actions/' + path,
                             headers={'Authorization': 'Bearer ' + ENV['RUN_READ']}, timeout=(10, 30),
                             stream=True, allow_redirects=False) as response:
                check(response.status_code == 200)
                data = response.raw.read(1048577, decode_content=True)
                check(len(data) <= 1048576)
                return decode_object(data, check)
        run = github('runs/50938454201')
        check(run['id'] == 50938454201 and run['run_attempt'] == 1 and run['conclusion'] == 'failure'
              and run['status'] == 'completed' and run['event'] == 'schedule' and run['head_sha'] == RELEASE['sourceSha']
              and run['path'] == '.github/workflows/sba-aggregator-refresh.yml')
        job, = github('runs/50938454201/attempts/1/jobs')['jobs']
        check(job['id'] == 157248210132 and job['status'] == 'completed' and job['conclusion'] == 'failure'
              and job['runner_group_name'] == 'GitHub Actions' and job['completed_at'] == '2026-12-22T00:54:40Z')
        for status in ('queued', 'in_progress', 'requested', 'waiting', 'pending'):
            batch = github('runs?per_page=100&status=' + status)
            check(batch['total_count'] == len(batch['workflow_runs']) and all(
                row['path'] not in ('.github/workflows/sba-aggregator-refresh.yml', '.github/workflows/sba-guest-refresh.yml')
                for row in batch['workflow_runs']))


def read_stage(store, name):
    response = store.client.get_object(Bucket=store.bucket, Key=PREFIX + name + '.json')
    with closing(response['Body']) as body:
        raw = body.read(16385)
    check(0 < len(raw) <= 16384)
    return raw


def verify_r2(owner, config):
    store = owner.store
    control, etag = store.read()
    state, observed = owner._read()
    check(observed == etag and control == _encode(state) and not state['retired'] and state['active'] == RELEASE
          and state['writer'] == {'action': 'refresh', 'operationId': OP, 'candidate': RELEASE})
    print('INCIDENT exact-held-refresh', digest(control), digest(etag.encode()))
    listing = store.client.list_objects_v2(Bucket=store.bucket, Prefix=PREFIX, MaxKeys=32)
    rows = listing['Contents']
    check(listing['IsTruncated'] is False and listing['KeyCount'] == len(rows))
    print('INCIDENT stage-count', len(rows), 'sync-attempted', any(r['Key'] == PREFIX+'misub-managed-sync.json' for r in rows))
    check({r['Key'] for r in rows} == {PREFIX + k + '.json' for k in STAGES | {'aggregator-audit-result'}})
    for row in rows:
        check('2026-12-22T00:47:42' <= row['LastModified'].isoformat()[:19] <= '2026-12-22T00:54:40')
    for stage in STAGES:
        check(read_stage(store, stage) == _encode({'operationId': OP, 'stage': stage, 'permitSha256': digest(control)}))
    audit = decode_object(read_stage(store, 'aggregator-audit-result'), check)
    check(audit['operationId'] == OP and audit['cleanupConfirmed'] is True and audit['compatProbeOk'] is True
          and audit['invalidUriCount'] == 0 and audit['stableUriCount'] == 498 and audit['image']['sourceSha'] == RELEASE['sourceSha'])
    print('INCIDENT original-stages-and-cleanup-ok')
    artifacts = ArtifactStore(store)
    with closing(PublicArtifacts(config.worker_origin + '/aggregator', inventory=config.inventory)) as public:
        obj, manifest, prior = _previous(artifacts, public, RELEASE)
        check(digest(obj.body) == STABLE and manifest['run_id'] == OP and manifest['aggregator_commit'] == audit['aggregatorSha'])
        bodies = {key: artifacts.get(f'candidate/{OP}/{key}').body for key in RAW}
        _validate(bodies, RAW)
        check(all(prior[key].body == value for key, value in bodies.items()) and
              digest(_encode({k: digest(v) for k, v in bodies.items()})) == audit['candidateDigest'])
    print('INCIDENT all-7-stable-immutable-and-candidate-ok')
    return control, etag, decode_object(prior['subs/effective.json'].body, check)['stable_available_uris']


def misub(api, config, uris):
    data = api.snapshot()
    desired = desired_state(ROOT, data, uris, config.worker_origin, ENV['EASYPROXY_ECH_TOKEN'], 'sba-' + OP)
    observed = {r['id']: r for r in data['subscriptions']}
    profile, = [r for r in desired['profiles'] if r.get('customId') == PROFILE]
    actual, = [r for r in data['profiles'] if r.get('customId') == PROFILE]
    rows = [r for r in observed.values() if re.fullmatch(r'proxy_runtime_node_\d+', r['id'])]
    print('INCIDENT runtime', len(rows), 'current-audit', sum(r.get('last_probe_at') == 'sba-' + OP for r in rows),
          'profile-match', actual.get('manualNodes') == profile['manualNodes'], 'total', len(observed))
    expected = {r['id']: r for r in desired['subscriptions'] if r['id'] in profile['manualNodes'] and r.get('enabled', True)}
    print('INCIDENT matching-inputs', sum(observed.get(k, {}).get('input') == v['input'] for k, v in expected.items()), len(expected))
    _preserved(data, desired, data)
    manifest = api.request('GET', '/api/manifest/' + PROFILE)
    check(manifest['success'] is True and manifest['profile']['customId'] == PROFILE)
    expected = quota_filtered_expected(expected, data, manifest)
    sources = manifest['sources']
    print('INCIDENT manifest-counts', len(expected), len(sources))
    check(len(expected) == len(sources) and set(expected) == {r['id'] for r in sources})
    for row in sources:
        target = expected[row['id']]
        check(row['kind'] == target['kind'] and row['input'] == target['input'])
        if target['kind'] == 'connector':
            check((row.get('connector_config') or (row.get('options') or {}).get('connector_config') or {}) ==
                  target.get('connector_config', target.get('options', {}).get('connector_config')))
    check(api.snapshot() == data)
    return data


CONTROL = 'd251cbc948c20de6813db32ea89adbd4db0fa6e44372e19c6d847cba1ae5e3c3'
TAG = '8723ac73bed50b21c19bfffc94c0c7351c57e3443cc4d52b07a8c0299c46395f'
SNAPSHOT = 'eb77e999f402dc12b43f07c509fab9f51aca8d1931c7f747da1f8c78e780282b'


def recover(owner, control, etag, api, data):
    check(ENV['APPROVAL'] == 'recover-50938454201-' + OP and ENV['GITHUB_RUN_ATTEMPT'] == '1')
    check(digest(control) == CONTROL and digest(etag.encode()) == TAG and digest(_encode(data)) == SNAPSHOT)
    inactive()
    store = owner.store
    state, previous = owner._read()
    check(previous == etag and _encode(state) == control and state['active'] == RELEASE and not state['retired']
          and state['writer'] == {'operationId': OP, 'candidate': RELEASE, 'action': 'refresh'})
    check(store.read() == (control, etag) and api.snapshot() == data)
    # The failed run stays failed. Preserve a create-only transition before the single CAS.
    idle = {**state, 'writer': None, 'revision': uuid.uuid4().hex}
    proof = _encode({'operationId': OP, 'failedRun': 50938454201, 'inspectionRun': 51480862849,
                     'recoveryRun': int(ENV['GITHUB_RUN_ID']), 'controlSha256': CONTROL, 'etagSha256': TAG,
                     'stableSha256': STABLE, 'snapshotSha256': SNAPSHOT, 'idleSha256': digest(_encode(idle)),
                     'transition': 'verified-published-refresh-to-idle', 'originalResult': 'unknown'})
    stage = 'verified-refresh-recovery'
    check(ETAG.fullmatch(store.create_stage(OP, stage, proof)) and read_stage(store, stage) == proof)
    print('INCIDENT immutable-evidence-confirmed', flush=True)
    check(api.snapshot() == data and store.read() == (control, etag))
    raw, new_etag = owner._write(idle, etag)
    check(new_etag != etag and store.read() == (raw, new_etag) and owner.current_release() == RELEASE)
    print('INCIDENT CAS-confirmed-idle-active-unchanged')


def main():
    config = context(ENV)
    marker = object_json(ENV['EASYPROXY_SBA_OWNER'])
    check(marker['repositoryId'] == 1222277215 and marker['environmentId'] == 25444391810
          and digest(_encode(config.configuration())) == '52f1e589ea6f14bcd2d6805eb1673c58283c00a69630803923fcca9e1d75b52b')
    inactive()
    print('INCIDENT parent-terminated-no-other-refresh')
    store = r2_store(config.account_id, config.bucket, ENV['EASYPROXY_R2_ACCESS_KEY_ID'], ENV['EASYPROXY_R2_SECRET_ACCESS_KEY'])
    with closing(store.client):
        owner = Coordinator(store, config.identity('production'), config.inventory_digest)
        control, etag, uris = verify_r2(owner, config)
        with closing(MiSubAPI(config.pages_name, ENV['EASYPROXY_MISUB_ADMIN_PASSWORD'], ENV['EASYPROXY_MANIFEST_TOKEN'])) as api:
            data = misub(api, config, uris)
            print('INCIDENT managed-sync-verified')
            result = verify_public(config, RELEASE, ROOT)
            check(result['runId'] == OP and result['manifestSha256'] == STABLE)
            check(api.snapshot() == data and store.read() == (control, etag))
            print('INCIDENT all-readbacks-ok', digest(_encode(data)))
            if ENV.get('APPROVAL'):
                recover(owner, control, etag, api, data)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        safe = str(exc) if re.fullmatch('EASYPROXY_SBA_[A-Z_]{1,80}', str(exc)) else 'REJECTED'
        print('INCIDENT stop', safe, [frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == __file__])
        sys.exit(1)
