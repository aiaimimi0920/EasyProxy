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
