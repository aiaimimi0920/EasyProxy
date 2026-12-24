"""One incident only. No raw provider responses, data, secrets or exception text in logs."""
import hashlib
import os
from pathlib import Path
import re
import sys
import traceback
from contextlib import closing

ROOT = Path('original').resolve(strict=True)
sys.path.insert(0, str(ROOT / '.sba'))
from aggregator_publish import RAW, PublicArtifacts, _previous, _validate
from artifact_store import ArtifactStore
from cloudflare_http import decode_object, secure_session
from coordination import Coordinator, _encode, r2_store
from misub_sync import MiSubAPI, PROFILE, desired_state, _preserved, quota_filtered_expected
from refresh_context import context, object_json
from verify_public import verify_public

OP = 'fd4199f356e4459882bf8b3dce414d1e'
ACTIVE = {'sourceSha': '957279ae0c34bd722c29fa3c93ec95c697a6e20d', 'applicationVersion': '1.0.37'}
STABLE = 'e31f79535cb4dddd85bf1444a27569a291ef1effe1aa4e9ccfdfa3b199a05eae'
RELEASE = {'sourceSha': 'ecf10c1c8f14bc561c186b98b092860f9c4755ab', 'applicationVersion': '1.1.1'}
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
    check(observed == etag and control == _encode(state) and not state['retired'] and state['active'] == ACTIVE
          and state['writer'] == {'action': 'update', 'operationId': OP, 'candidate': RELEASE})
    print('INCIDENT exact-held-update', digest(control), digest(etag.encode()))
    listing = store.client.list_objects_v2(Bucket=store.bucket, Prefix=PREFIX, MaxKeys=32)
    rows = listing['Contents']
    check(listing['IsTruncated'] is False and listing['KeyCount'] == len(rows))
    print('INCIDENT stage-count', len(rows), 'sync-attempted', any(r['Key'] == PREFIX+'misub-managed-sync.json' for r in rows))
    STAGES.update(('github-environment','pages-publication','ech-publication'))
    check({r['Key'] for r in rows} == {PREFIX + k + '.json' for k in STAGES | {'aggregator-audit-result'}})
    response = store.client.get_object(Bucket=store.bucket, Key='_sba/backups/' + OP + '/misub.age')
    with closing(response['Body']) as body:
        backup = body.read(16777217)
    check(backup.startswith(b'age-encryption.org/v1\n') and len(backup)<=16777216)
    print('INCIDENT encrypted-backup',len(backup),digest(backup))
    print('INCIDENT audit-evidence',digest(read_stage(store,'aggregator-audit-result')))
    for row in rows:
        check('2026-12-24T01:44:55' <= row['LastModified'].isoformat()[:19] <= '2026-12-24T01:55:47')
    for stage in STAGES:
        check(read_stage(store, stage) == _encode({'operationId': OP, 'stage': stage, 'permitSha256': digest(control)}))
    audit = decode_object(read_stage(store, 'aggregator-audit-result'), check)
    check(audit['operationId'] == OP and audit['cleanupConfirmed'] is True and audit['compatProbeOk'] is True
          and audit['invalidUriCount'] == 0 and audit['stableUriCount'] == 519 and audit['image']['sourceSha'] == RELEASE['sourceSha'])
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
    print('INCIDENT current-snapshot-sha',digest(_encode(data)))
    for key in ('subscriptions', 'profiles'):
        wanted = {r['id']:r for r in desired[key]}
        seen = {r['id']:r for r in data[key]}
        print('INCIDENT',key,'missing',len(set(wanted)-set(seen)),'extra',len(set(seen)-set(wanted)),
              'fields', [name for name in ('id','sortIndex','name','input','enabled','options','manualNodes','last_probe_at','kind','tags','isPublic','expiresAt') if any(seen[i].get(name)!=wanted[i].get(name) for i in set(wanted)&set(seen))])
    manifest = api.request('GET', '/api/manifest/' + PROFILE)
    check(manifest['success'] is True and manifest['profile']['customId'] == PROFILE)
    expected = quota_filtered_expected(expected, data, manifest)
    sources = manifest['sources']
    print('INCIDENT manifest-counts', len(expected), len(sources))
    if len(expected)!=len(sources):
        from misub_sync import _diff
        for key in ('subscriptions','profiles'):
            diff = _diff(data[key],desired[key])
            print('INCIDENT delta',key,len(diff['added']),len(diff['updated']),len(diff['removed']))
            if key=='subscriptions':
                print('INCIDENT delta-runtime',sum(bool(re.fullmatch(r'proxy_runtime_node_\d+', r['id'])) for r in diff['updated']))
        check(api.snapshot()==data)
        print('INCIDENT same-readback')
    check(len(expected) == len(sources) and set(expected) == {r['id'] for r in sources})
    for row in sources:
        target = expected[row['id']]
        check(row['kind'] == target['kind'] and row['input'] == target['input'])
        if target['kind'] == 'connector':
            check((row.get('connector_config') or (row.get('options') or {}).get('connector_config') or {}) ==
                  target.get('connector_config', target.get('options', {}).get('connector_config')))
    _preserved(data, desired, data)
    check(api.snapshot() == data)
    return data


def main():
    config = context(ENV)
    marker = object_json(ENV['EASYPROXY_SBA_OWNER'])
    check(marker['repositoryId'] == 1222277215 and marker['environmentId'] == 25444391810
          and digest(_encode(config.configuration())) == '52f1e589ea6f14bcd2d6805eb1673c58283c00a69630803923fcca9e1d75b52b')
    inactive()
    print('INCIDENT no-other-refresh')
    store = r2_store(config.account_id, config.bucket, ENV['EASYPROXY_R2_ACCESS_KEY_ID'], ENV['EASYPROXY_R2_SECRET_ACCESS_KEY'])
    with closing(store.client):
        owner = Coordinator(store, config.identity('production'), config.inventory_digest)
        control, etag, uris = verify_r2(owner, config)
        with closing(MiSubAPI(config.pages_name, ENV['EASYPROXY_MISUB_ADMIN_PASSWORD'], ENV['EASYPROXY_MANIFEST_TOKEN'])) as api:
            result = verify_public(config, RELEASE, ROOT)
            check(result['runId'] == OP and result['manifestSha256'] == STABLE)
            print('INCIDENT public verified')
            data = misub(api, config, uris)
            print('INCIDENT managed-sync-verified')
            result = verify_public(config, RELEASE, ROOT)
            check(result['runId'] == OP and result['manifestSha256'] == STABLE)
            check(api.snapshot() == data and store.read() == (control, etag))
            print('INCIDENT all-readbacks-ok', digest(_encode(data)))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        safe = str(exc) if re.fullmatch('EASYPROXY_SBA_[A-Z_]{1,80}', str(exc)) else 'REJECTED'
        print('INCIDENT stop', safe, [frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == __file__])
        sys.exit(1)
