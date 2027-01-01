"""Offline Guest failure classification, redaction and publication boundaries."""
import json
from unittest.mock import Mock

import pytest

from scripts import refresh_misub_guest_pool as guest
import easyproxy_guest_bootstrap as bootstrap
import urnetwork_guest_collect as collect


PRIVATE = "private-fixture-never-log"


def response(status=200, body=None):
    value = Mock(status_code=status)
    if isinstance(body, Exception):
        value.json.side_effect = body
    else:
        value.json.return_value = body
    return value


@pytest.mark.parametrize("reply, event", [
    (response(429, PRIVATE), "signup_http_429"),
    (response(403, PRIVATE), "signup_http_403"),
    (response(PRIVATE), "signup_http_invalid"),
    (response(body={"error": PRIVATE}), "signup_rejected"),
    (response(body=ValueError(PRIVATE)), "signup_invalid_json"),
    (response(body=[PRIVATE]), "signup_invalid_payload"),
    (response(body={"network": {"by_jwt": 123}}), "signup_missing_credential"),
    (TimeoutError(PRIVATE), "signup_timeout"),
    (OSError(PRIVATE), "signup_transport"),
])
def test_failure_events_never_include_untrusted_data(reply, event):
    rotator = collect.GuestProxyRotator()
    session = Mock(headers={})
    session.get.return_value = response(503, PRIVATE)
    if isinstance(reply, Exception):
        session.post.side_effect = reply
    else:
        session.post.return_value = reply
    def batch():
        return collect.collect_candidates_batch(count=1, enable_wg=False, rotator=rotator,
                                                session_factory=lambda *_: session)
    assert batch() == []
    assert not rotator.has_available_capacity()
    assert batch() == []
    assert rotator.diagnostics() == {"prewarm_http_503": 1, event: session.post.call_count}
    assert session.get.call_count == 1
    assert session.close.call_count == session.post.call_count + 1


@pytest.mark.parametrize("start_fails", [True, False])
def test_bootstrap_never_masks_audit_error(monkeypatch, capsys, start_fails):
    monkeypatch.setattr(bootstrap, "fetch_manifest_bootstrap_uris", lambda *_: ["http://fixture.invalid"])
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_: "docker")
    monkeypatch.setattr(bootstrap, "docker_image_exists", lambda *_: True)
    monkeypatch.setattr(bootstrap, "get_free_port_range_start", lambda *_: 35000)
    monkeypatch.setattr(bootstrap, "get_free_port", lambda: 34567)
    monkeypatch.setattr(bootstrap.subprocess, "run", Mock(return_value=Mock(returncode=int(start_fails))))
    monkeypatch.setattr(bootstrap, "wait_management_ready", Mock())
    monkeypatch.setattr(bootstrap.requests, "get", Mock(return_value=response(body={"nodes": [{"port": 35000}]})))
    stop = Mock()
    monkeypatch.setattr(bootstrap, "stop_container", stop)
    with pytest.raises(guest.GuestRefreshError, match="audit failed"):
        with bootstrap.bootstrap_collect_proxies(pages_origin="https://fixture.invalid", manifest_token=PRIVATE, image="fixture"):
            raise guest.GuestRefreshError("audit failed")
    stop.assert_called_once()
    assert json.loads(capsys.readouterr().out) == {"stage": "guest-bootstrap", "result": "startup_failed" if start_fails else "ready"}


@pytest.mark.parametrize("collected, reason", [(0, "no_candidates"), (3, "audit_rejected")])
def test_empty_pool_stops_before_write(monkeypatch, capsys, collected, reason):
    monkeypatch.setattr(guest.sys, "argv", ["refresh", "--source-sha", "a" * 40, "--pages-origin", "https://fixture.invalid",
                                          "--std-target", "1", "--wg-target", "0"])
    monkeypatch.setenv("EASYPROXY_SBA_CONFIG", "{}")
    monkeypatch.setenv("EASYPROXY_MISUB_ADMIN_PASSWORD", PRIVATE)
    monkeypatch.setenv("EASYPROXY_MANIFEST_TOKEN", PRIVATE)
    monkeypatch.setenv("EASYPROXY_GUEST_CONFIGS", json.dumps([{"https_proxy_url": "https://0123456789abcdef.proxy.invalid"}]))
    publish = Mock()
    monkeypatch.setattr(guest, "sync_verified_guest_nodes_to_misub", publish)
    def incomplete(**kwargs):
        return [], [], {"rounds": 1, "std_collected": collected, "wg_collected": 0}
    monkeypatch.setattr(guest, "replenish_verified_guest_pools", incomplete)
    assert guest.cli() == 1
    out, err = capsys.readouterr()
    assert reason in err and PRIVATE not in out + err
    assert json.loads(out.splitlines()[0]) == {"stage": "guest-inventory", "std": 1, "wg": 0}
    publish.assert_not_called()
