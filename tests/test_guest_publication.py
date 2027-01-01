"""Guest audit and manifest readback use synthetic nodes only."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import refresh_misub_guest_pool as guest
import refresh_misub_guest_pool_audit as audit


URI = "http://fixture@proxy.invalid:443?security=tls#test"
STAMP = "2027-01-01T00:00:00Z"


def test_refresh_does_not_claim_manual_row_with_guest_id():
    row = {**guest.build_guest_source(URI, 1, STAMP), "options": {}}
    with pytest.raises(guest.GuestRefreshError, match="unmanaged"):
        guest.compute_guest_sync_payload(before={"subscriptions": [row], "profiles": []},
                                         verified_uris=[URI], source_sha="a" * 40, audit_id=STAMP)


def test_refresh_reports_only_safe_diagnostics(monkeypatch, capsys):
    monkeypatch.setattr(guest, "main", Mock(side_effect=[RuntimeError(URI), guest.GuestRefreshError("guest audit identity mismatch")]))
    assert guest.cli() == 1
    assert capsys.readouterr().err.strip() == "EASYPROXY_GUEST_REFRESH_FAILED: RuntimeError"
    assert guest.cli() == 1
    assert capsys.readouterr().err.strip().endswith("guest audit identity mismatch")


def test_replenishment_never_credits_an_unrelated_audit_result():
    node = guest.GuestCandidate(uri=URI, dedupe_key="test", enable_wg=False, country_code="XX")
    with pytest.raises(RuntimeError, match="outside this batch"):
        guest.replenish_verified_guest_pools(std_target=1, wg_target=0, collect_fn=lambda **_: [node],
                                              audit_fn=lambda *_: ["http://other.invalid:443"])


def test_guest_audit_requires_bound_identity_and_successful_lease(monkeypatch):
    payload = {"audit_id": "fixture", "compat_probe": {"ok": True}, "nodes": {"stable_available_uris": [URI]}}

    def run(command, **kwargs):
        assert "--confirm-unproven" in command and URI not in command
        assert Path(kwargs["env"]["EASYPROXY_AUDIT_PROXY_URIS_FILE"]).read_text().strip() == URI
        Path(command[command.index("--output-path") + 1]).write_text(json.dumps(payload), encoding="utf-8")
        return Mock(returncode=0)

    monkeypatch.setattr(audit.subprocess, "run", run)
    def check():
        return audit.run_container_audit_batch([URI], audit_script=Path("fixture"), image="test", docker_network_name="",
                                               scenario_timeout_seconds=90, audit_id="fixture")
    assert check() == [URI]
    payload["compat_probe"]["ok"] = False
    with pytest.raises(RuntimeError, match="invalid guest audit"):
        check()
    payload["audit_id"] = "stale"
    with pytest.raises(RuntimeError, match="identity mismatch"):
        check()


def test_guest_audit_failure_without_loaded_nodes_is_not_a_quality_verdict(monkeypatch):
    payload = {"audit_id": "fixture", "failure_stage": "validation", "pool_probe": {"attempts": [{"ok": False}]},
               "error": "proxy lease output failed across all shared probe targets",
               "nodes": {"total_nodes": 0, "stable_available_count": 0}}

    def run(command, **kwargs):
        Path(command[command.index("--output-path") + 1]).write_text(json.dumps(payload), encoding="utf-8")
        return Mock(returncode=1)

    monkeypatch.setattr(audit.subprocess, "run", run)
    def check():
        return audit.run_container_audit_batch([URI], audit_script=Path("fixture"), image="test", docker_network_name="",
                                               scenario_timeout_seconds=90, audit_id="fixture")
    with pytest.raises(guest.GuestRefreshError, match="container failed"):
        check()
    payload["nodes"]["total_nodes"] = 1
    assert check() == []


@pytest.mark.parametrize("change", [{"input": "http://stale.invalid:443"}, {"id": "proxy_guest_node_2"},
                                    {"enabled": False}, {"options": {}}])
def test_equal_count_does_not_confirm_stale_or_wrong_guest_manifest(monkeypatch, change):
    session = Mock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = {"success": True, "exportData": {"data": {"profiles": [], "subscriptions": []}}}
    session.get.return_value.json.return_value = {"success": True, "profile": {"customId": guest.PROFILE_ID},
        "sources": [{**guest.build_guest_source(URI, 1, STAMP), **change}]}
    monkeypatch.setattr(guest.requests, "Session", lambda: session)
    with pytest.raises(RuntimeError, match="manifest guest identity"):
        guest.sync_verified_guest_nodes_to_misub(pages_origin="https://fixture.invalid", admin_password="fixture",
            manifest_token="fixture", source_sha="a" * 40, verified_uris=[URI], audit_id=STAMP)
    session.close.assert_called_once()
