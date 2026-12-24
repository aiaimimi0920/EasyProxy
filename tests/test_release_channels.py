import io
import json
import sys
from unittest.mock import Mock

import pytest
import requests

from scripts import check_runtime_manifest as check, easyproxy_audit_args, release_plan


ENDPOINTS = {'manifest': 'https://example.test/api/manifest/aggregator-global',
             'subscription': 'https://example.test/sub', 'worker': 'https://worker.example.test'}
CONFIG = {'source_sync': {'manifest_url': ENDPOINTS['manifest'], 'manifest_token': 'fixture'},
          'connectors': [{'connector_config': {'access_token': 'worker-fixture'}}],
          'pool': {'detour_source_refs': ['one']}, 'management': {'password': 'unused'}}


def test_endpoint_migration_and_live_profile_contract(capsys):
    assert check.runtime_inputs(CONFIG, None) is CONFIG
    config = check.runtime_inputs(CONFIG, json.dumps(ENDPOINTS))
    assert config['pool'] == CONFIG['pool'] and 'management' not in config
    assert config['subscriptions'] == config['source_sync']['fallback_subscriptions'] == [ENDPOINTS['subscription']]
    assert config['connectors'][0]['connector_config']['access_token'] == 'worker-fixture'
    calls = []

    def get(url, *, headers, allow_redirects, timeout):
        assert headers == {'Authorization': 'Bearer fixture'} and allow_redirects is False and timeout > 0
        calls.append(url.split('/')[-1])
        kind = 'proxy_uri' if len(calls) == 1 else 'connector'
        result = Mock(status_code=200)
        result.json.return_value = {'success': True, 'profile': {'customId': calls[-1]},
                                    'sources': [{'kind': kind, 'input': 'private'}]}
        return result

    check.verify(config, get)
    assert calls == ['aggregator-global', 'easyproxies-ech-runtime']
    output = capsys.readouterr().out
    assert all(word not in output for word in ('fixture', 'private', 'example.test'))


@pytest.mark.parametrize('url', ['http://example.test', 'https://u@example.test', 'https://example.test/?secret=1'])
def test_reject_unsafe_locations(url):
    with pytest.raises(check.InvalidManifest):
        check.runtime_inputs(CONFIG, json.dumps({**ENDPOINTS, 'worker': url}))


def test_migrated_detours_are_explicit_not_inferred():
    for refs in ([], ['manifest:example']):
        actual = check.runtime_inputs(CONFIG, json.dumps({**ENDPOINTS, 'detour_source_refs': refs}))
        assert actual['pool']['detour_source_refs'] == refs
    for bad in (None, '--help', [4], ['--help']):
        with pytest.raises(check.InvalidManifest):
            check.runtime_inputs(CONFIG, json.dumps({**ENDPOINTS, 'detour_source_refs': bad}))


def test_private_audit_listener_range_precedes_pool_and_linux_ephemeral_ports():
    base = easyproxy_audit_args.PRIVATE_NODE_PORT_BASE
    assert 1024 <= base and base + 10000 < 22323 < 29888 < 30000 < 32768


def test_probe_progress_does_not_include_node_details(capsys):
    result = {'ok': True, 'attempts': [{'lease_id': '', 'error': 'secret'}, {'lease_id': 'secret'}]}
    easyproxy_audit_args.private_probe_progress(['secret'], [], result, result, result, ['secret'])
    message = capsys.readouterr().err
    assert 'secret' not in message and 'lease=1 attempts=2 missing_refs=1 checkout_errors=1' in message


@pytest.mark.parametrize('status', [302, 401, 200, None])
def test_manifest_failure_never_echoes_remote_data(status):
    response = Mock(status_code=status)
    response.json.return_value = {'sources': ['private']}
    getter = Mock(return_value=response, side_effect=None if status else requests.Timeout('private'))
    with pytest.raises(check.InvalidManifest) as result:
        check.verify(CONFIG, getter)
    assert 'private' not in str(result.value) and getter.call_count == 1


def test_private_audit_input(monkeypatch):
    values = {'subscriptions': ['fixture'], 'manifest_url': '', 'proxy_uri': [], 'fallback_subscription': []}
    monkeypatch.setattr(sys, 'argv', ['audit', '--sources-stdin'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(values)))
    args = easyproxy_audit_args.parse_args()
    assert args.subscription == ['fixture'] and 'fixture' not in sys.argv
    with pytest.raises(ValueError):
        easyproxy_audit_args.load_private_sources(args, values)


def test_release_baselines_and_data_are_independent(monkeypatch):
    bases = {name: letter * 40 for name, letter in zip(sorted(release_plan.ALL), 'abcd')}
    changes = {bases['cloud']: '.sba/refresh.py', bases['worker']: 'deploy/upstreams/ech-workers/Dockerfile'}

    def git(*args):
        return changes.get(args[-3], '') + '\0' if args[0] == 'diff' else ''

    monkeypatch.setattr(release_plan, 'git', git)
    plan = release_plan.plan(bases, 'e' * 40, True, 'v1.0.1', 'v1.0.2')
    assert plan['channels']['cloud']['review'] and plan['refreshData']
    assert list(plan['dispatchInputs']) == ['publish-ghcr-images.yml']
    assert plan['ghcrTarget'] == 'ech-workers'
    changes.clear()
    assert not release_plan.plan(bases, 'e' * 40, True, 'v1.0.1', 'v1.0.2')['dispatchInputs']
    with pytest.raises(ValueError):
        release_plan.plan({}, 'e' * 40)
    assert release_plan.affected('upstreams/ech-workers') == release_plan.ALL
    assert release_plan.affected('tools/easyproxyctl/main.go') == {'cloud', 'native'}
    assert release_plan.affected('service/base/frontend/src/index.ts') == {'cloud', 'native', 'service'}
    assert not release_plan.affected('docs/release.md')
