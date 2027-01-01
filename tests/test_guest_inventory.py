"""Offline acceptance tests for pre-issued Guest inventory and the writer gate."""
import base64
import json
import os
from unittest.mock import Mock

import pytest
import yaml

from scripts import refresh_misub_guest_pool as guest


def https(i=0):
    return {"country_code": "de", "https_proxy_url": f"https://{i:016x}.proxy.invalid:443"}


KEY = base64.b64encode(b"x" * 32).decode()
WG = f"[Interface]\nPrivateKey = {KEY}\n[Peer]\nPublicKey = {KEY}\nEndpoint = wg.example:51820"


def test_inventory_is_protocol_specific_and_filters_before_audit():
    rows = [https(), {"country_code": "JP", "wg_config": WG, "strong_privacy": True}]
    both = guest.provisioned_inventory(json.dumps(rows), None, False)
    assert both[False][0].uri.startswith("http://0000000000000000.proxy.invalid:443?security=tls&")
    assert both[False][0].uri.endswith("#UR-STD-DE-1")
    assert both[True][0].uri.endswith("#UR-WG-JP-2")
    assert guest.provisioned_inventory(json.dumps(rows), ["DE"], False)[True] == []
    assert guest.provisioned_inventory(json.dumps(rows), None, True) == {False: [], True: both[True]}


@pytest.mark.parametrize("rows", [
    [], {}, [None], [https(), {"https_proxy_url": "https://0000000000000000.PROXY.invalid/"}],
    [{**https(), "wg_config": WG}], [{**https(), "strong_privacy": "false"}],
    [{"https_proxy_url": "http://0000000000000000.proxy.invalid"}],
    [{"https_proxy_url": "https://login@0000000000000000.proxy.invalid"}],
    [{"https_proxy_url": "https://0000000000000000.proxy.invalid?sni=test.invalid"}],
    [{"wg_config": WG.replace("wg.example", "127.0.0.1")}], [{"wg_config": WG + "\n[Peer]"}],
    [{"wg_config": WG.replace(KEY, "invalid_key")}], [{"wg_config": WG + "\n[ Peer ]"}],
])
def test_invalid_inventory_never_logs_input(rows):
    with pytest.raises(guest.GuestRefreshError) as error:
        guest.provisioned_inventory(json.dumps(rows), None, False)
    assert str(error.value) == "invalid or duplicate provisioned guest configuration"


@pytest.fixture
def writer(monkeypatch):
    monkeypatch.setattr(guest.sys, "argv", ["refresh", "--source-sha", "a" * 40, "--pages-origin",
                                          "https://fixture.invalid", "--std-target", "1", "--wg-target", "0"])
    monkeypatch.setenv("EASYPROXY_SBA_CONFIG", "{}")
    monkeypatch.setenv("EASYPROXY_MISUB_ADMIN_PASSWORD", "fixture-password")
    monkeypatch.setenv("EASYPROXY_MANIFEST_TOKEN", "fixture-token")
    monkeypatch.delenv("EASYPROXY_GUEST_CONFIGS", raising=False)
    audit = Mock(return_value=[])
    publish = Mock(return_value={"guest_nodes": 1})
    monkeypatch.setattr(guest, "run_container_audit_batch", audit)
    monkeypatch.setattr(guest, "sync_verified_guest_nodes_to_misub", publish)
    return audit, publish


def test_reaudit_exhausts_each_batch_once_and_only_publishes_verified(monkeypatch, writer, capsys):
    audit, publish = writer
    monkeypatch.setenv("EASYPROXY_GUEST_CONFIGS", json.dumps([https(i) for i in range(6)]))

    def verify(uris, **kwargs):
        assert "EASYPROXY_GUEST_CONFIGS" not in os.environ
        return [] if len(uris) == 5 else uris

    audit.side_effect = verify
    assert guest.cli() == 0
    assert [len(call.args[0]) for call in audit.call_args_list] == [5, 1]
    publish.assert_called_once()
    assert publish.call_args.kwargs["verified_uris"] == audit.call_args.args[0]
    assert "0000000000000005.proxy.invalid" in publish.call_args.kwargs["verified_uris"][0]
    out, err = capsys.readouterr()
    assert not err and "proxy.invalid" not in out and "fixture-" not in out


@pytest.mark.parametrize("missing", [True, False])
def test_no_inventory_or_short_wg_pool_stops_before_audit(monkeypatch, writer, capsys, missing):
    audit, publish = writer
    if not missing:
        monkeypatch.setenv("EASYPROXY_GUEST_CONFIGS", json.dumps([https(), https(1)]))
        guest.sys.argv[-1] = "1"
    assert guest.cli() == 1
    assert ("CONFIGS required" if missing else "below target") in capsys.readouterr().err
    audit.assert_not_called()
    publish.assert_not_called()


def test_partial_never_publishes_zero(monkeypatch, writer, capsys):
    audit, publish = writer
    monkeypatch.setenv("EASYPROXY_GUEST_CONFIGS", json.dumps([https()]))
    guest.sys.argv.append("--allow-partial")
    assert guest.cli() == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    audit.assert_called_once()
    publish.assert_not_called()


def test_schedule_opt_in_and_secret_scope():
    workflow = guest.REPO_ROOT / ".github/workflows/sba-guest-refresh.yml"
    job = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["refresh-guest"]
    assert "github.event_name == 'workflow_dispatch' || vars.EASYPROXY_GUEST_REFRESH_ENABLED == 'true'" in job["if"]
    assert "secrets.EASYPROXY_GUEST_CONFIGS != ''" in job["steps"][0]["env"]["HAS_INVENTORY"]
    access = [step for step in job["steps"] if "EASYPROXY_GUEST_CONFIGS" in step.get("env", {})]
    assert len(access) == 1 and "scripts/refresh_misub_guest_pool.py" in access[0]["run"]
