#!/usr/bin/env python3
"""Collect URnetwork guest-mode proxy candidates (HTTPS + WireGuard) without leaking secrets."""

from __future__ import annotations

import math
import random
import re
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any
from zoneinfo import available_timezones


API_BASE_URL = "https://api.bringyour.com"
CLIENTS_PER_GUEST_NETWORK = 5

LOCALE_PAIRS: tuple[list[str], ...] = (
    ["en-US", "en"],
    ["en-GB", "en"],
    ["es-ES", "es"],
    ["fr-FR", "fr"],
    ["de-DE", "de"],
    ["ja-JP", "ja"],
    ["pt-BR", "pt"],
    ["ko-KR", "ko"],
)


@dataclass(frozen=True)
class GuestCandidate:
    uri: str
    dedupe_key: str
    enable_wg: bool
    country_code: str


def generate_signup_body() -> tuple[dict[str, Any], str, list[str]]:
    zones = sorted(tz for tz in available_timezones() if "/" in tz and "etc" not in tz.lower())
    time_zone = random.choice(zones)
    locales = list(random.choice(LOCALE_PAIRS))
    return (
        {
            "time_zone": time_zone,
            "locales": locales,
            "guest_mode": True,
            "network_name": f"guest-{uuid.uuid4()}",
            "terms": True,
            "product_updates": False,
        },
        time_zone,
        locales,
    )


def generate_create_auth_body(tz: str, locales: list[str], location: dict[str, Any], *, enable_wg: bool) -> dict[str, Any]:
    protocol = "HTTPS"
    loc_name = str(location.get("name") or location.get("country_code") or "Global").strip()
    return {
        "description": f"{protocol.upper()} proxy · {loc_name}",
        "device_spec": f"ur.io proxy {protocol.lower()}",
        "proxy_config": {
            "enable_wg": bool(enable_wg),
            "initial_device_state": {
                "location": {
                    "connect_location_id": {
                        "location_id": location["country_location_id"],
                    }
                }
            },
        },
        "time_zone": tz,
        "locale": locales[0],
        "locales": locales,
    }


def convert_https_proxy_to_easyproxy_uri(https_proxy_url: str, display_name: str) -> tuple[str, str]:
    raw = str(https_proxy_url or "").strip()
    if not raw:
        raise ValueError("empty https_proxy_url")
    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ValueError(f"unsupported proxy URL scheme {parsed.scheme!r}")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("https_proxy_url missing hostname")
    port = parsed.port or (443 if scheme == "https" else 80)
    if port <= 0 or port > 65535:
        raise ValueError("https_proxy_url has invalid port")
    username = parsed.username or ""
    password = parsed.password
    if not username:
        raise ValueError("https_proxy_url missing authentication token")

    userinfo = urllib.parse.quote(username, safe="")
    if password is not None:
        userinfo += ":" + urllib.parse.quote(password, safe="")
    host_literal = f"[{host}]" if ":" in host and not host.startswith("[") else host
    netloc = f"{userinfo}@{host_literal}:{port}"

    query_params: list[tuple[str, str]] = []
    if scheme == "https":
        query_params.append(("security", "tls"))
        query_params.append(("sni", host.strip("[]")))
    query = urllib.parse.urlencode(query_params)
    fragment = urllib.parse.quote(display_name.strip(), safe="-_.")
    uri = urllib.parse.urlunsplit(("http", netloc, parsed.path or "", query, fragment))
    dedupe_key = f"http-tls:{host.lower()}:{port}:{username}"
    return uri, dedupe_key


def _split_endpoint(endpoint: str) -> tuple[str, int]:
    raw = endpoint.strip()
    if not raw:
        raise ValueError("wireguard Endpoint is empty")
    if raw.startswith("["):
        match = re.fullmatch(r"\[([^\]]+)\]:(\d{1,5})", raw)
        if not match:
            raise ValueError("invalid IPv6 wireguard Endpoint")
        host, port = match.group(1).strip(), int(match.group(2))
    else:
        if ":" not in raw:
            raise ValueError("wireguard Endpoint missing port")
        host, port_str = raw.rsplit(":", 1)
        host = host.strip()
        port = int(port_str.strip())
    if not host or port <= 0 or port > 65535:
        raise ValueError("wireguard Endpoint host/port out of range")
    return host, port


def parse_wireguard_ini_to_uri(wg_conf: str, display_name: str) -> tuple[str, str]:
    text = str(wg_conf or "").strip()
    if not text:
        raise ValueError("empty wg_config")

    section = ""
    interface_fields: dict[str, str] = {}
    peer_fields: dict[str, str] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        norm_key = key.strip().lower().replace("_", "").replace("-", "")
        norm_val = value.strip()
        if section == "interface":
            interface_fields[norm_key] = norm_val
        elif section == "peer":
            peer_fields[norm_key] = norm_val

    private_key = interface_fields.get("privatekey", "")
    address = interface_fields.get("address", "")
    mtu = interface_fields.get("mtu", "")
    public_key = peer_fields.get("publickey", "")
    preshared_key = peer_fields.get("presharedkey", "")
    endpoint = peer_fields.get("endpoint", "")
    reserved = peer_fields.get("reserved", "")

    if not private_key:
        raise ValueError("wg_config missing Interface.PrivateKey")
    if not public_key:
        raise ValueError("wg_config missing Peer.PublicKey")
    if not endpoint:
        raise ValueError("wg_config missing Peer.Endpoint")

    host, port = _split_endpoint(endpoint)
    host_literal = f"[{host}]" if ":" in host else host
    encoded_priv = urllib.parse.quote(private_key, safe="")

    params: list[tuple[str, str]] = [("publickey", public_key)]
    if address:
        cleaned_addrs = ",".join(part.strip() for part in address.split(",") if part.strip())
        if cleaned_addrs:
            params.append(("address", cleaned_addrs))
    if preshared_key:
        params.append(("presharedkey", preshared_key))
    if mtu and mtu.isdigit() and 576 <= int(mtu) <= 65535:
        params.append(("mtu", mtu))
    if reserved:
        params.append(("reserved", reserved))

    query = urllib.parse.urlencode(params)
    fragment = urllib.parse.quote(display_name.strip(), safe="-_.")
    uri = f"wireguard://{encoded_priv}@{host_literal}:{port}?{query}#{fragment}"
    dedupe_key = f"wireguard:{host.lower()}:{port}:{private_key}:{public_key}"
    return uri, dedupe_key


def filter_locations(locations: list[dict[str, Any]], *, strong_privacy_required: bool = False, country_codes: list[str] | None = None) -> list[dict[str, Any]]:
    wanted = {code.strip().upper() for code in (country_codes or []) if code and code.strip()}
    selected: list[dict[str, Any]] = []
    for loc in locations:
        if not isinstance(loc, dict) or not loc.get("country_location_id"):
            continue
        cc = str(loc.get("country_code") or "").strip().upper()
        if wanted and cc not in wanted:
            continue
        if strong_privacy_required and loc.get("strong_privacy") is not True:
            continue
        selected.append(loc)
    return selected


def collect_candidates_batch(
    *,
    count: int,
    enable_wg: bool,
    strong_privacy_required: bool = False,
    country_codes: list[str] | None = None,
    proxy: str = "",
    seen_keys: set[str] | None = None,
    sequence_offset: int = 0,
    session_factory: Any = None,
) -> list[GuestCandidate]:
    """Allocate up to `count` unique candidates from URnetwork guest networks."""
    if count <= 0:
        return []
    if session_factory is None:
        import curl_cffi

        def _default_session():
            kwargs: dict[str, Any] = {"impersonate": "chrome", "trust_env": False}
            if proxy.strip():
                kwargs["proxy"] = proxy.strip()
            return curl_cffi.Session(**kwargs)

        session_factory = _default_session

    known = set(seen_keys or set())
    collected: list[GuestCandidate] = []
    networks_budget = max(1, math.ceil(count / CLIENTS_PER_GUEST_NETWORK) + 2)

    for _ in range(networks_budget):
        if len(collected) >= count:
            break
        session = session_factory()
        try:
            signup_body, tz, locales = generate_signup_body()
            signup_resp = session.post(f"{API_BASE_URL}/auth/network-create", json=signup_body, timeout=25)
            signup_resp.raise_for_status()
            signup_payload = signup_resp.json()
            jwt = str(((signup_payload.get("network") or {}).get("by_jwt")) or "").strip()
            if not jwt:
                continue

            session.headers["authorization"] = f"Bearer {jwt}"
            loc_resp = session.get(f"{API_BASE_URL}/network/provider-locations", timeout=25)
            loc_resp.raise_for_status()
            raw_locations = (loc_resp.json() or {}).get("locations") or []
            choices = filter_locations(raw_locations, strong_privacy_required=strong_privacy_required, country_codes=country_codes)
            if not choices and country_codes:
                choices = filter_locations(raw_locations, strong_privacy_required=strong_privacy_required, country_codes=None)
            if not choices:
                continue

            slots = min(CLIENTS_PER_GUEST_NETWORK, count - len(collected) + 1)
            for _ in range(slots):
                if len(collected) >= count:
                    break
                loc = random.choice(choices)
                cc = str(loc.get("country_code") or "XX").strip().upper() or "XX"
                auth_body = generate_create_auth_body(tz, locales, loc, enable_wg=enable_wg)
                auth_resp = session.post(f"{API_BASE_URL}/network/auth-client", json=auth_body, timeout=25)
                if auth_resp.status_code != 200:
                    continue
                result = (auth_resp.json() or {}).get("proxy_config_result") or {}
                seq = sequence_offset + len(collected) + 1
                try:
                    if enable_wg:
                        wg_conf = str(((result.get("wg_config") or {}).get("config")) or "").strip()
                        label = f"UR-WG-{cc}-{seq}"
                        uri, dedupe_key = parse_wireguard_ini_to_uri(wg_conf, label)
                    else:
                        https_url = str(result.get("https_proxy_url") or "").strip()
                        label = f"UR-STD-{cc}-{seq}"
                        uri, dedupe_key = convert_https_proxy_to_easyproxy_uri(https_url, label)
                except ValueError:
                    continue

                if dedupe_key in known:
                    continue
                known.add(dedupe_key)
                collected.append(GuestCandidate(uri=uri, dedupe_key=dedupe_key, enable_wg=enable_wg, country_code=cc))
        except Exception:
            # Never echo exception bodies that could include tokens or response text.
            continue
        finally:
            close_fn = getattr(session, "close", None)
            if callable(close_fn):
                close_fn()

    return collected
