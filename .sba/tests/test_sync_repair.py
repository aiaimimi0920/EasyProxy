"""Only the exact partially published writer may be handed off, once, without unlocking."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fresh_pristine_config as binding
import sync_repair as repair
from coordination import CoordinationError, StoreConflict, _encode
from request import RequestError, parse_request
from suite_config import parse_configuration
from test_coordination import CHECKS, MemoryStore, manager, state
from test_fresh_pristine_request import recovery_request


@pytest.fixture
def approved(monkeypatch):
    value = recovery_request()
    value.update(applicationVersion='1.1.2', previous=dict(repair.PARENT), context=dict(repair.SYNC_CONTEXT))
    config = parse_configuration(value['configuration'], repository=value['repository'], environment=value['environment'])
    raw = {'environment': config.environment, 'configuration': config.configuration()}
    monkeypatch.setattr(binding, 'CONFIGURATION_SHA256', repair.digest(json.dumps(
        raw, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()))
    return value


def parse(value):
    return parse_request(json.dumps(value).encode(), application_version='1.1.2')


@pytest.mark.parametrize('field', list(repair.SYNC_CONTEXT))
def test_reject_other_parent(approved, field):
    approved['context'][field] = 1 if field == 'parentRunId' else 'different'
    with pytest.raises(RequestError):
        parse(approved)


@pytest.fixture
def scene(monkeypatch, approved):
    store = MemoryStore()
    owner = manager(store)
    owner.commit_verified(owner.begin('deploy', repair.ACTIVE), CHECKS['deploy'])
    prior = owner.begin('update', repair.PARENT, previous=repair.ACTIVE)
    monkeypatch.setattr(repair, 'OP', prior.operation_id)
    monkeypatch.setattr(repair, 'CONTROL', repair.digest(store.body))
    monkeypatch.setattr(repair, 'ETAG_DIGEST', repair.digest(store.etag.encode()))
    prefix = f'_sba/operations/{repair.OP}/'
    backup = b'age-encryption.org/v1\n'.ljust(120749, b'x')
    monkeypatch.setattr(repair, 'BACKUP', repair.digest(backup))
    monkeypatch.setattr(repair, 'AUDIT', repair.digest(b'audit'))
    objects = {f'_sba/backups/{repair.OP}/misub.age': backup, prefix + 'aggregator-audit-result.json': b'audit'}
    objects.update({prefix + name + '.json': _encode({
        'operationId': repair.OP, 'stage': name, 'permitSha256': repair.CONTROL}) for name in repair.STAGES})

    def all_objects():
        return objects | {prefix + name + '.json': raw for (_, name), raw in store.stages.items()}

    def listing(*, Prefix, **kwargs):
        rows = [{'Key': key} for key in all_objects() if key.startswith(Prefix)]
        return {'IsTruncated': False, 'KeyCount': len(rows), 'Contents': rows}

    store.client = SimpleNamespace(list_objects_v2=listing,
        get_object=lambda *, Key, **kw: {'Body': io.BytesIO(all_objects()[Key])})

    def inspect(current, *args):
        before = repair.held(current)
        repair.evidence(current.store)
        return before, {}

    monkeypatch.setattr(repair, 'inspect', inspect)
    return owner, prior, parse(approved), objects


def test_handoff_has_no_idle_or_unverified_active_window(scene):
    owner, prior, req, _ = scene
    store = owner.store
    count = len(store.writes)
    permit, baseline = repair.begin_recovery(owner, req, None, {})
    assert len(store.writes) == count + 1 and store.writes[-1][1] == prior.etag
    assert state(store)['active'] == repair.ACTIVE and state(store)['writer']['candidate'] == req.candidate
    assert baseline.release == repair.PARENT
    baseline.assert_permit(owner, permit)
    marker = json.loads(store.stages[repair.OP, repair.TRANSITION])
    assert marker['operationId'] == permit.operation_id and marker['snapshotSha256'] == repair.SNAPSHOT
    with pytest.raises(CoordinationError):
        owner.assert_owned(prior)
    with pytest.raises(RuntimeError):
        repair.begin_recovery(owner, req, None, {})
    assert len(store.writes) == count + 1


@pytest.mark.parametrize('drift', ['etag', 'control', 'backup', 'audit', 'extra', 'marker', 'race'])
def test_drift_never_replaces_writer(scene, drift, monkeypatch):
    owner, _, req, objects = scene
    store = owner.store
    if drift == 'etag':
        store.etag = '"' + '0' * 32 + '"'
    elif drift == 'control':
        monkeypatch.setattr(repair, 'CONTROL', '0' * 64)
    elif drift in ('backup', 'audit'):
        objects[next(key for key in objects if key.endswith('misub.age' if drift == 'backup' else 'audit-result.json'))] = b'changed'
    elif drift == 'extra':
        store.stages[repair.OP, 'other'] = b'other'
    else:
        create = store.create_stage

        def changed(op, stage, raw):
            tag = create(op, stage, b'other' if drift == 'marker' else raw)
            if drift == 'race':
                store.etag = '"' + '0' * 32 + '"'
            return tag

        monkeypatch.setattr(store, 'create_stage', changed)
    writes = list(store.writes)
    with pytest.raises((RuntimeError, StoreConflict)):
        repair.begin_recovery(owner, req, None, {})
    assert store.writes == writes
