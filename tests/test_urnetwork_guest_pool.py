from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
import urllib.parse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import easyproxy_guest_bootstrap as guest_bootstrap  # noqa: E402
import refresh_misub_guest_pool as guest_refresh  # noqa: E402
import urnetwork_guest_collect as guest_collect  # noqa: E402


SAMPLE_WG_CONF = """[Interface]
PrivateKey = cHJpdmF0ZUtleUJhc2U2NCsvPQ==
Address = 10.66.0.2/32, fd00::2/128
DNS = 1.1.1.1
MTU = 1420

[Peer]
PublicKey = cGVlclB1YmxpY0tleUJhc2U2NCsvPQ==
PresharedKey = cHNrQmFzZTY0Ky89
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = 198.51.100.42:51820
"""


class UrnetworkGuestPoolTests(unittest.TestCase):
    def test_convert_https_proxy_to_easyproxy_uri_preserves_credentials_and_tls_params(self):
        uri, dedupe = guest_collect.convert_https_proxy_to_easyproxy_uri(
            "https://guestToken_123@proxy.bringyour.example:8443",
            "UR-STD-US-1",
        )
        parsed = urllib.parse.urlsplit(uri)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        self.assertEqual(parsed.scheme, "http")
        self.assertEqual(parsed.hostname, "proxy.bringyour.example")
        self.assertEqual(parsed.port, 8443)
        self.assertEqual(parsed.username, "guestToken_123")
        self.assertIsNone(parsed.password)
        self.assertEqual(query, {"security": "tls", "sni": "proxy.bringyour.example"})
        self.assertEqual(parsed.fragment, "UR-STD-US-1")
        self.assertIn("http-tls:proxy.bringyour.example:8443:", dedupe)

    def test_convert_https_proxy_to_easyproxy_uri_supports_sni_subdomain_and_auth_token(self):
        signed_id = "018bab1d4ea04bd2d15a683802e0873eaabbccdd"
        uri_sni, dedupe_sni = guest_collect.convert_https_proxy_to_easyproxy_uri(
            f"https://{signed_id}.proxy.bringyour.example:443",
            "UR-STD-SE-1",
            auth_token=signed_id.upper(),
        )
        parsed_sni = urllib.parse.urlsplit(uri_sni)
        query_sni = dict(urllib.parse.parse_qsl(parsed_sni.query))
        self.assertEqual(parsed_sni.scheme, "http")
        self.assertIsNone(parsed_sni.username)
        self.assertEqual(parsed_sni.hostname, f"{signed_id}.proxy.bringyour.example")
        self.assertEqual(parsed_sni.port, 443)
        self.assertEqual(query_sni, {"security": "tls", "sni": f"{signed_id}.proxy.bringyour.example"})
        self.assertTrue(dedupe_sni.endswith(f":{signed_id}"))

        uri_basic, _ = guest_collect.convert_https_proxy_to_easyproxy_uri(
            "https://proxy.bringyour.example:8443",
            "UR-STD-DE-2",
            auth_token=signed_id,
        )
        parsed_basic = urllib.parse.urlsplit(uri_basic)
        self.assertEqual(parsed_basic.username, signed_id)
        self.assertEqual(parsed_basic.password, "x")
        self.assertEqual(parsed_basic.hostname, "proxy.bringyour.example")

        with self.assertRaises(ValueError):
            guest_collect.convert_https_proxy_to_easyproxy_uri("https://proxy.bringyour.example:443", "UR-BAD")

    def test_generate_signup_body_falls_back_when_tzdata_missing(self):
        orig = guest_collect.available_timezones
        guest_collect.available_timezones = lambda: set()
        try:
            body, tz, locales = guest_collect.generate_signup_body()
            self.assertIn(tz, guest_collect.FALLBACK_TIMEZONES)
            self.assertEqual(body["time_zone"], tz)
            self.assertTrue(locales)
        finally:
            guest_collect.available_timezones = orig

    def test_collect_candidates_rotates_away_from_429_and_harvests_exits(self):
        direct_signups = {"count": 0}
        minted = {"count": 0}
        per_jwt_clients: dict[str, int] = {}
        used_proxies: list[str] = []

        class FakeResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        class FakeSession:
            def __init__(self, proxy_url: str):
                self.proxy_url = proxy_url
                self.headers: dict[str, str] = {}

            def get(self, url: str, **_kwargs):
                assert url.endswith("/network/provider-locations")
                return FakeResp(200, {
                    "locations": [
                        {"country_location_id": "loc-us", "country_code": "us", "name": "United States", "stable": True, "provider_count": 500},
                        {"country_location_id": "loc-bad", "country_code": "zz", "name": "Tiny", "stable": False, "provider_count": 1},
                    ]
                })

            def post(self, url: str, json=None, **_kwargs):
                if url.endswith("/auth/network-create"):
                    used_proxies.append(self.proxy_url)
                    if self.proxy_url == "":
                        direct_signups["count"] += 1
                        if direct_signups["count"] > 1:
                            return FakeResp(429, {"error": {"message": "Too many accounts"}})
                    minted["count"] += 1
                    jwt = f"jwt-{minted['count']}"
                    per_jwt_clients[jwt] = 0
                    return FakeResp(200, {"network": {"by_jwt": jwt}})
                if url.endswith("/network/auth-client"):
                    jwt = self.headers["authorization"].split(" ", 1)[1]
                    per_jwt_clients[jwt] += 1
                    if per_jwt_clients[jwt] > 1:
                        return FakeResp(200, {"error": {"client_limit_exceeded": True, "upgrade_required": True, "message": "limit 1"}})
                    idx = minted["count"]
                    token = f"018bab1d4ea04bd2d15a683802e087{idx:04d}"
                    return FakeResp(200, {
                        "client_id": f"cid-{idx}",
                        "proxy_config_result": {
                            "auth_token": token,
                            "http_proxy_url": "http://proxy.bringyour.example:8080",
                            "https_proxy_url": f"https://{token}.proxy.bringyour.example:443",
                        },
                    })
                return FakeResp(404, {})

            def close(self):
                pass

        rotator = guest_collect.GuestProxyRotator([""])
        got = guest_collect.collect_candidates_batch(
            count=4,
            enable_wg=False,
            rotator=rotator,
            session_factory=FakeSession,
        )
        self.assertEqual(len(got), 4)
        self.assertTrue(all(item.country_code == "US" for item in got))
        self.assertTrue(any(p.startswith("http://018bab1d") for p in used_proxies))

    def test_replenish_falls_back_to_std_when_free_tier_omits_wg_config(self):
        seq = {"n": 0}

        class FakeResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self._payload

        class FakeSession:
            def __init__(self, _proxy_url: str = ""):
                self.headers: dict[str, str] = {}

            def get(self, _url: str, **_kwargs):
                return FakeResp(200, {"locations": [{"country_location_id": "loc-de", "country_code": "de", "stable": True, "provider_count": 200}]})

            def post(self, url: str, **_kwargs):
                if url.endswith("/auth/network-create"):
                    seq["n"] += 1
                    return FakeResp(200, {"network": {"by_jwt": f"jwt-{seq['n']}"}})
                idx = seq["n"]
                token = f"abcdef0123456789abcdef012345{idx:04d}"
                return FakeResp(200, {
                    "client_id": f"cid-{idx}",
                    "proxy_config_result": {
                        "auth_token": token,
                        "http_proxy_url": f"http://proxy{idx}.bringyour.example:8080",
                        "https_proxy_url": f"https://{token}.proxy.bringyour.example:443",
                        "wg_config": None,
                    },
                })

            def close(self):
                pass

        rotator = guest_collect.GuestProxyRotator([f"http://seed-{i}.example:8080" for i in range(10)])
        std_verified, wg_verified, stats = guest_refresh.replenish_verified_guest_pools(
            std_target=3,
            wg_target=3,
            max_rounds=4,
            rotator=rotator,
            collect_fn=lambda **kw: guest_collect.collect_candidates_batch(session_factory=FakeSession, **kw),
            audit_fn=lambda uris, _r: list(uris),
        )
        self.assertEqual(len(wg_verified), 0)
        self.assertEqual(len(std_verified), 6)
        self.assertEqual(stats["wg_fallback_to_std"], 3)

    def test_bootstrap_manifest_filters_connectors_and_prioritizes_runtime_nodes(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                assert self.path == "/api/manifest/aggregator-global"
                raw = json.dumps({
                    "success": True,
                    "sources": [
                        {"id": "conn_ech_workers_pref_1", "kind": "connector", "enabled": True, "input": "https://edge.example.workers.dev"},
                        {"id": "proxy_guest_node_1", "kind": "proxy_uri", "enabled": True, "input": "http://guest@example.com:8080"},
                        {"id": "proxy_runtime_node_1", "kind": "proxy_uri", "enabled": True, "input": "trojan://agg@192.0.2.1:443#agg"},
                        {"id": "proxy_runtime_node_2", "kind": "proxy_uri", "enabled": False, "input": "trojan://disabled@192.0.2.2:443"},
                    ],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            orig_send = guest_bootstrap.requests.Session.send

            def local_redirect(session_self, prepared, **kwargs):
                parsed = urllib.parse.urlsplit(prepared.url)
                prepared.url = f"http://127.0.0.1:{server.server_port}{parsed.path}"
                return orig_send(session_self, prepared, **kwargs)

            guest_bootstrap.requests.Session.send = local_redirect
            try:
                uris = guest_bootstrap.fetch_manifest_bootstrap_uris("https://ep-main-misub.pages.dev", "tok")
                self.assertEqual(uris, ["trojan://agg@192.0.2.1:443#agg", "http://guest@example.com:8080"])
                with guest_bootstrap.bootstrap_collect_proxies(
                    pages_origin="https://ep-main-misub.pages.dev",
                    manifest_token="tok",
                    image="",
                ) as fallback_proxies:
                    self.assertEqual(fallback_proxies, [""])
            finally:
                guest_bootstrap.requests.Session.send = orig_send
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_parse_wireguard_ini_to_uri_encodes_keys_and_parameters(self):
        uri, dedupe = guest_collect.parse_wireguard_ini_to_uri(SAMPLE_WG_CONF, "UR-WG-DE-1")
        parsed = urllib.parse.urlsplit(uri)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        self.assertEqual(parsed.scheme, "wireguard")
        self.assertEqual(parsed.hostname, "198.51.100.42")
        self.assertEqual(parsed.port, 51820)
        self.assertEqual(urllib.parse.unquote(parsed.username or ""), "cHJpdmF0ZUtleUJhc2U2NCsvPQ==")
        self.assertEqual(query["publickey"], "cGVlclB1YmxpY0tleUJhc2U2NCsvPQ==")
        self.assertEqual(query["presharedkey"], "cHNrQmFzZTY0Ky89")
        self.assertEqual(query["address"], "10.66.0.2/32,fd00::2/128")
        self.assertEqual(query["mtu"], "1420")
        self.assertEqual(parsed.fragment, "UR-WG-DE-1")
        self.assertTrue(dedupe.startswith("wireguard:198.51.100.42:51820:"))

    def test_replenish_discards_failed_nodes_and_loops_until_exact_25_plus_25(self):
        counter = {"std": 0, "wg": 0}

        def fake_collect(*, count, enable_wg, seen_keys, **_kwargs):
            mode = "wg" if enable_wg else "std"
            batch = []
            for _ in range(count):
                counter[mode] += 1
                idx = counter[mode]
                if enable_wg:
                    uri = f"wireguard://priv{idx}@198.51.100.{(idx % 200) + 1}:51820?address=10.0.0.2%2F32&publickey=pub{idx}#UR-WG-US-{idx}"
                else:
                    uri = f"http://tok{idx}@proxy.example.com:{10000 + idx}?security=tls&sni=proxy.example.com#UR-STD-US-{idx}"
                key = f"{mode}:{idx}"
                if key not in seen_keys:
                    batch.append(guest_collect.GuestCandidate(uri=uri, dedupe_key=key, enable_wg=enable_wg, country_code="US"))
            return batch

        # Simulate ~45% failure rate so round 1 falls short of 25+25 and triggers replenishment rounds.
        def fake_audit(uris, _round_idx):
            passing = []
            for i, uri in enumerate(uris):
                if i % 2 == 0:
                    passing.append(uri)
            return passing

        std_verified, wg_verified, stats = guest_refresh.replenish_verified_guest_pools(
            std_target=25,
            wg_target=25,
            max_rounds=8,
            overfetch_ratio=1.2,
            collect_fn=fake_collect,
            audit_fn=fake_audit,
        )
        self.assertEqual(len(std_verified), 25)
        self.assertEqual(len(wg_verified), 25)
        self.assertTrue(all(u.startswith("http://") for u in std_verified))
        self.assertTrue(all(u.startswith("wireguard://") for u in wg_verified))
        self.assertEqual(len(set(std_verified + wg_verified)), 50)
        self.assertGreaterEqual(stats["rounds"], 2)
        self.assertGreater(stats["discarded"], 0)

    def test_sync_verified_guest_nodes_retries_cas_409_and_preserves_agg_and_connectors(self):
        state = {
            "exports": 0,
            "guest_saves": 0,
            "subscriptions": [
                {"id": "proxy_runtime_node_1", "kind": "proxy_uri", "enabled": True, "input": "trojan://agg@192.0.2.1:443#agg", "url": "trojan://agg@192.0.2.1:443#agg"},
                {"id": "proxy_guest_node_1", "kind": "proxy_uri", "enabled": True, "input": "http://old@proxy.example:443?security=tls", "url": "http://old@proxy.example:443?security=tls", "options": {"managed_by": "easyproxy_guest_sources"}},
                {"id": "conn_ech_workers_pref_1", "kind": "connector", "enabled": True, "input": "https://edge.example.workers.dev", "url": "https://edge.example.workers.dev"},
                {"id": "conn_zenproxy_primary", "kind": "connector", "enabled": True, "input": "https://zen.example.com", "url": "https://zen.example.com"},
            ],
            "profiles": [
                {
                    "id": "aggregator_global",
                    "customId": "aggregator-global",
                    "name": "Aggregator Global",
                    "enabled": True,
                    "isPublic": False,
                    "expiresAt": "",
                    "subscriptions": [],
                    "manualNodes": ["proxy_runtime_node_1", "proxy_guest_node_1", "conn_ech_workers_pref_1", "conn_zenproxy_primary"],
                }
            ],
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def send_json(self, payload, status=200, cookie=False):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if cookie:
                    self.send_header("Set-Cookie", "auth_session=ok; Path=/; HttpOnly; Secure")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/login":
                    assert body == {"password": "secret-admin"}
                    return self.send_json({"success": True}, cookie=True)
                if self.path == "/api/backup/export":
                    state["exports"] += 1
                    return self.send_json({
                        "success": True,
                        "exportData": {
                            "version": 1,
                            "app": "MiSub",
                            "type": "misub-backup",
                            "scope": "dataAndSettings",
                            "source": {"storageType": "d1"},
                            "data": {"subscriptions": copy.deepcopy(state["subscriptions"]), "profiles": copy.deepcopy(state["profiles"]), "settings": {}, "ruleTemplates": []},
                        },
                    })
                if self.path == "/api/sba/guest-sync":
                    state["guest_saves"] += 1
                    if state["guest_saves"] == 1:
                        return self.send_json({"success": False, "code": "CONCURRENT_EDIT"}, status=409)
                    sub_diff = body["diff"]["subscriptions"]
                    updates = {row["id"]: row for row in sub_diff["updated"]}
                    state["subscriptions"] = [
                        updates.get(row["id"], row)
                        for row in state["subscriptions"]
                        if row["id"] not in set(sub_diff["removed"])
                    ] + sub_diff["added"]
                    state["profiles"] = body["diff"]["profiles"]["updated"]
                    return self.send_json({"success": True, "code": "SAVED"})
                return self.send_json({"success": False}, status=404)

            def do_GET(self):
                assert self.path == "/api/manifest/aggregator-global"
                assert self.headers["Authorization"] == "Bearer secret-manifest"
                manual_ids = state["profiles"][0]["manualNodes"]
                sub_map = {row["id"]: row for row in state["subscriptions"]}
                sources = [sub_map[sid] for sid in manual_ids if sid in sub_map]
                return self.send_json({"success": True, "profile": state["profiles"][0], "sources": sources})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            orig_send = guest_refresh.requests.Session.send

            def local_https_redirect(session_self, prepared, **kwargs):
                parsed = urllib.parse.urlsplit(prepared.url)
                prepared.url = f"http://127.0.0.1:{server.server_port}{parsed.path}"
                return orig_send(session_self, prepared, **kwargs)

            guest_refresh.requests.Session.send = local_https_redirect
            try:
                uris = [
                    "http://tokA@proxy.example:443?security=tls&sni=proxy.example#UR-STD-1",
                    "wireguard://privB@198.51.100.2:51820?address=10.0.0.2%2F32&publickey=pubB#UR-WG-1",
                ]
                summary = guest_refresh.sync_verified_guest_nodes_to_misub(
                    pages_origin="https://ep-main-misub.pages.dev",
                    admin_password="secret-admin",
                    manifest_token="secret-manifest",
                    source_sha="a" * 40,
                    verified_uris=uris,
                    audit_id="guest-test-1",
                )
            finally:
                guest_refresh.requests.Session.send = orig_send
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.assertEqual(state["guest_saves"], 2)
        self.assertEqual(summary, {
            "guest_nodes": 2,
            "agg_runtime_nodes": 1,
            "connectors": 2,
            "total_manifest_sources": 5,
        })


if __name__ == "__main__":
    unittest.main()
