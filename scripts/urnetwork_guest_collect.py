#!/usr/bin/env python3
"""Collect URnetwork guest-mode proxy candidates (HTTPS + WireGuard) without leaking secrets."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import math
import random
import re
import threading
from typing import Any
import urllib.parse
import uuid
from zoneinfo import available_timezones


API_BASE_URL = "https://api.bringyour.com"
CLIENTS_PER_GUEST_NETWORK = 1
SIGNUPS_PER_EXIT_IP = 5

FALLBACK_TIMEZONES: tuple[str, ...] = (
    "America/New_York", "America/Los_Angeles", "America/Chicago",
    "Europe/London", "Europe/Berlin", "Europe/Paris", "Asia/Tokyo", "Asia/Singapore",
)

LOCALE_PAIRS: tuple[list[str], ...] = (
    ["en-US", "en"], ["en-GB", "en"], ["es-ES", "es"], ["fr-FR", "fr"],
    ["de-DE", "de"], ["ja-JP", "ja"], ["pt-BR", "pt"], ["ko-KR", "ko"],
)


@dataclass(frozen=True)
class GuestCandidate:
    uri: str
    dedupe_key: str
    enable_wg: bool
    country_code: str


class GuestProxyRotator:
    """Thread-safe upstream proxy rotator that retires 429/dead exits and harvests new exits."""

    def __init__(self, initial_proxies: list[str] | None = None) -> None:
        self._lock = threading.Lock()
        self._proxies: list[str] = []
        self._seen: set[str] = set()
        self._exhausted: set[str] = set()
        self._signups: dict[str, int] = {}
        self._inflight: dict[str, int] = {}
        self._failures: dict[str, int] = {}
        self._cursor = 0
        self._locations: list[dict[str, Any]] | None = None
        self._wg_supported_hits = 0
        self._wg_unsupported_hits = 0
        seed = initial_proxies if initial_proxies is not None else [""]
        for raw in seed:
            self.add_proxy(raw)

    def add_proxy(self, proxy_url: str) -> None:
        cleaned = str(proxy_url or "").strip()
        with self._lock:
            if cleaned in self._seen:
                return
            self._seen.add(cleaned)
            self._proxies.append(cleaned)

    def acquire(self) -> str | None:
        with self._lock:
            total = len(self._proxies)
            if total == 0:
                return None
            for offset in range(total):
                idx = (self._cursor + offset) % total
                candidate = self._proxies[idx]
                if candidate in self._exhausted:
                    continue
                used = self._signups.get(candidate, 0) + self._inflight.get(candidate, 0)
                if used >= SIGNUPS_PER_EXIT_IP:
                    continue
                self._inflight[candidate] = self._inflight.get(candidate, 0) + 1
                self._cursor = (idx + 1) % total
                return candidate
            return None

    def release(self, proxy_url: str, *, signed_up: bool = False, rate_limited: bool = False, failed: bool = False) -> None:
        with self._lock:
            cur = self._inflight.get(proxy_url, 0)
            self._inflight[proxy_url] = max(0, cur - 1)
            if rate_limited:
                self._exhausted.add(proxy_url)
                return
            if signed_up:
                count = self._signups.get(proxy_url, 0) + 1
                self._signups[proxy_url] = count
                self._failures[proxy_url] = 0
                if count >= SIGNUPS_PER_EXIT_IP:
                    self._exhausted.add(proxy_url)
                return
            if failed:
                fails = self._failures.get(proxy_url, 0) + 1
                self._failures[proxy_url] = fails
                max_fails = 3 if proxy_url == "" else 2
                if fails >= max_fails:
                    self._exhausted.add(proxy_url)

    def get_locations(self) -> list[dict[str, Any]] | None:
        with self._lock:
            return list(self._locations) if self._locations is not None else None

    def set_locations(self, locations: list[dict[str, Any]]) -> None:
        if not locations:
            return
        with self._lock:
            if self._locations is None:
                self._locations = list(locations)

    def record_wg_support(self, *, has_wg_config: bool) -> None:
        with self._lock:
            if has_wg_config:
                self._wg_supported_hits += 1
            else:
                self._wg_unsupported_hits += 1

    @property
    def wg_unavailable_on_free_tier(self) -> bool:
        with self._lock:
            return self._wg_supported_hits == 0 and self._wg_unsupported_hits >= 3

    def has_available_capacity(self) -> bool:
        with self._lock:
            if any(v > 0 for v in self._inflight.values()):
                return True
            return any(
                p not in self._exhausted and self._signups.get(p, 0) < SIGNUPS_PER_EXIT_IP
                for p in self._proxies
            )


def generate_signup_body() -> tuple[dict[str, Any], str, list[str]]:
    zones = sorted(tz for tz in available_timezones() if "/" in tz and "etc" not in tz.lower())
    time_zone = random.choice(zones) if zones else random.choice(FALLBACK_TIMEZONES)
    locales = list(random.choice(LOCALE_PAIRS))
    body = {
        "time_zone": time_zone, "locales": locales, "guest_mode": True,
        "network_name": f"guest-{uuid.uuid4()}", "terms": True, "product_updates": False,
    }
    return body, time_zone, locales


def generate_create_auth_body(tz: str, locales: list[str], location: dict[str, Any], *, enable_wg: bool) -> dict[str, Any]:
    protocol = "HTTPS"
    loc_name = str(location.get("name") or location.get("country_code") or "Global").strip()
    return {
        "description": f"{protocol.upper()} proxy · {loc_name}",
        "device_spec": f"ur.io proxy {protocol.lower()}",
        "proxy_config": {
            "lock_caller_ip": False, "https_require_auth": False, "enable_wg": bool(enable_wg),
            "initial_device_state": {"location": {"connect_location_id": {"location_id": location["country_location_id"]}}},
        },
        "time_zone": tz, "locale": locales[0], "locales": locales,
    }


def _extract_subdomain_token(host: str) -> str:
    parts = [p for p in host.strip("[]").split(".") if p]
    if len(parts) >= 3 and len(parts[0]) >= 16 and parts[0].isalnum():
        return parts[0]
    return ""


def convert_https_proxy_to_easyproxy_uri(
    https_proxy_url: str,
    display_name: str,
    *,
    auth_token: str = "",
) -> tuple[str, str]:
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
    token = str(auth_token or "").strip()
    subdomain_token = _extract_subdomain_token(host)
    host_literal = f"[{host}]" if ":" in host and not host.startswith("[") else host

    if username:
        userinfo = urllib.parse.quote(username, safe="")
        if password is not None:
            userinfo += ":" + urllib.parse.quote(password, safe="")
        netloc = f"{userinfo}@{host_literal}:{port}"
        dedupe_token = username
    elif scheme == "https" and subdomain_token and (not token or subdomain_token.lower() == token.lower()):
        # URnetwork default https_proxy_url embeds the signed proxy ID in TLS SNI (<signedProxyId>.<proxyHost>).
        netloc = f"{host_literal}:{port}"
        dedupe_token = (token or subdomain_token).lower()
    elif token:
        userinfo = urllib.parse.quote(token, safe="") + ":x"
        netloc = f"{userinfo}@{host_literal}:{port}"
        dedupe_token = token.lower()
    else:
        raise ValueError("https_proxy_url missing authentication token")

    query_params: list[tuple[str, str]] = []
    if scheme == "https":
        query_params.append(("security", "tls"))
        query_params.append(("sni", host.strip("[]")))
    query = urllib.parse.urlencode(query_params)
    fragment = urllib.parse.quote(display_name.strip(), safe="-_.")
    uri = urllib.parse.urlunsplit(("http", netloc, parsed.path or "", query, fragment))
    dedupe_key = f"http-tls:{host.lower()}:{port}:{dedupe_token}"
    return uri, dedupe_key


def _build_harvest_upstream_proxy(result: dict[str, Any]) -> str:
    """Build a plain-HTTP CONNECT upstream URL from a newly provisioned URnetwork proxy client."""
    token = str(result.get("auth_token") or "").strip()
    http_url = str(result.get("http_proxy_url") or "").strip()
    if http_url and token:
        parsed = urllib.parse.urlsplit(http_url)
        host = (parsed.hostname or "").strip()
        port = parsed.port or 80
        if parsed.scheme.lower() == "http" and host and 0 < port <= 65535:
            host_literal = f"[{host}]" if ":" in host and not host.startswith("[") else host
            encoded_token = urllib.parse.quote(token, safe="")
            return f"http://{encoded_token}:x@{host_literal}:{port}"
    return ""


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


def filter_locations(
    locations: list[dict[str, Any]],
    *,
    strong_privacy_required: bool = False,
    country_codes: list[str] | None = None,
) -> list[dict[str, Any]]:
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
    if not wanted:
        stable_only = [loc for loc in selected if loc.get("stable") is True]
        if stable_only:
            return stable_only
    return selected


def _pick_weighted_location(choices: list[dict[str, Any]]) -> dict[str, Any]:
    weights = [min(25.0, math.sqrt(max(1, int(loc.get("provider_count") or 1)))) for loc in choices]
    return random.choices(choices, weights=weights, k=1)[0]


def _make_session(session_factory: Any, proxy_url: str) -> Any:
    if session_factory is not None:
        try:
            return session_factory(proxy_url)
        except TypeError:
            return session_factory()
    import curl_cffi

    kwargs: dict[str, Any] = {"impersonate": "chrome", "trust_env": False}
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return curl_cffi.Session(**kwargs)


def collect_candidates_batch(
    *,
    count: int,
    enable_wg: bool,
    strong_privacy_required: bool = False,
    country_codes: list[str] | None = None,
    proxy: str = "",
    proxies: list[str] | None = None,
    rotator: GuestProxyRotator | None = None,
    seen_keys: set[str] | None = None,
    sequence_offset: int = 0,
    session_factory: Any = None,
) -> list[GuestCandidate]:
    """Allocate up to `count` unique candidates from URnetwork guest networks."""
    if count <= 0:
        return []

    if rotator is None:
        seed_proxies = proxies if proxies is not None else [proxy.strip()]
        rotator = GuestProxyRotator(seed_proxies)

    known_lock = threading.Lock()
    known = set(seen_keys or set())
    collected: list[GuestCandidate] = []
    fallback_std: list[GuestCandidate] = []
    seq_counter = sequence_offset

    # Pre-warm provider locations once if not cached (endpoint is unauthenticated).
    if rotator.get_locations() is None:
        init_proxy = proxy.strip() if proxy.strip() else ""
        session = _make_session(session_factory, init_proxy)
        try:
            loc_resp = session.get(f"{API_BASE_URL}/network/provider-locations", timeout=15)
            if loc_resp.status_code == 200:
                raw_locs = (loc_resp.json() or {}).get("locations") or []
                if raw_locs:
                    rotator.set_locations(raw_locs)
        except Exception:
            pass
        finally:
            close_fn = getattr(session, "close", None)
            if callable(close_fn):
                close_fn()

    attempts_budget = max(count + 4, math.ceil(count * 1.8))

    def _allocate_one() -> None:
        nonlocal seq_counter
        with known_lock:
            if len(collected) >= count:
                return
        if enable_wg and rotator.wg_unavailable_on_free_tier:
            return

        chosen_proxy = rotator.acquire()
        if chosen_proxy is None:
            return

        req_timeout = 14 if chosen_proxy else 20
        session = _make_session(session_factory, chosen_proxy)
        signed_up = False
        rate_limited = False
        failed = False
        try:
            signup_body, tz, locales = generate_signup_body()
            signup_resp = session.post(f"{API_BASE_URL}/auth/network-create", json=signup_body, timeout=req_timeout)
            if signup_resp.status_code == 429:
                rate_limited = True
                return
            if signup_resp.status_code != 200:
                failed = True
                return
            signup_payload = signup_resp.json() or {}
            jwt = str(((signup_payload.get("network") or {}).get("by_jwt")) or "").strip()
            if not jwt:
                failed = True
                return
            signed_up = True

            session.headers["authorization"] = f"Bearer {jwt}"
            raw_locations = rotator.get_locations()
            if not raw_locations:
                loc_resp = session.get(f"{API_BASE_URL}/network/provider-locations", timeout=req_timeout)
                loc_resp.raise_for_status()
                raw_locations = (loc_resp.json() or {}).get("locations") or []
                rotator.set_locations(raw_locations)

            choices = filter_locations(raw_locations, strong_privacy_required=strong_privacy_required, country_codes=country_codes)
            if not choices and country_codes:
                choices = filter_locations(raw_locations, strong_privacy_required=strong_privacy_required, country_codes=None)
            if not choices:
                return

            slots = min(CLIENTS_PER_GUEST_NETWORK, max(1, count - len(collected)))
            for _ in range(slots):
                with known_lock:
                    if len(collected) >= count:
                        break
                loc = _pick_weighted_location(choices)
                cc = str(loc.get("country_code") or "XX").strip().upper() or "XX"
                auth_body = generate_create_auth_body(tz, locales, loc, enable_wg=enable_wg)
                auth_resp = session.post(f"{API_BASE_URL}/network/auth-client", json=auth_body, timeout=req_timeout)
                if auth_resp.status_code != 200:
                    break
                auth_payload = auth_resp.json() or {}
                if auth_payload.get("error"):
                    break
                result = auth_payload.get("proxy_config_result") or {}
                if not result:
                    break

                harvest_proxy = _build_harvest_upstream_proxy(result)
                if harvest_proxy and not proxy.strip():
                    rotator.add_proxy(harvest_proxy)

                auth_token = str(result.get("auth_token") or "").strip()
                https_url = str(result.get("https_proxy_url") or "").strip()

                if enable_wg:
                    wg_conf = str(((result.get("wg_config") or {}).get("config")) or "").strip()
                    rotator.record_wg_support(has_wg_config=bool(wg_conf))
                    if not wg_conf:
                        if https_url:
                            with known_lock:
                                seq_counter += 1
                                seq = seq_counter
                            try:
                                std_uri, std_key = convert_https_proxy_to_easyproxy_uri(
                                    https_url, f"UR-STD-{cc}-{seq}", auth_token=auth_token
                                )
                                with known_lock:
                                    if std_key not in known:
                                        known.add(std_key)
                                        fallback_std.append(
                                            GuestCandidate(uri=std_uri, dedupe_key=std_key, enable_wg=False, country_code=cc)
                                        )
                            except ValueError:
                                pass
                        break

                with known_lock:
                    if len(collected) >= count:
                        break
                    seq_counter += 1
                    seq = seq_counter

                try:
                    if enable_wg:
                        wg_conf = str(((result.get("wg_config") or {}).get("config")) or "").strip()
                        uri, dedupe_key = parse_wireguard_ini_to_uri(wg_conf, f"UR-WG-{cc}-{seq}")
                    else:
                        uri, dedupe_key = convert_https_proxy_to_easyproxy_uri(
                            https_url, f"UR-STD-{cc}-{seq}", auth_token=auth_token
                        )
                except ValueError:
                    continue

                with known_lock:
                    if len(collected) >= count or dedupe_key in known:
                        continue
                    known.add(dedupe_key)
                    collected.append(GuestCandidate(uri=uri, dedupe_key=dedupe_key, enable_wg=enable_wg, country_code=cc))
        except Exception:
            # Never echo exception bodies that could include tokens or response text.
            if not signed_up:
                failed = True
        finally:
            rotator.release(chosen_proxy, signed_up=signed_up, rate_limited=rate_limited, failed=failed)
            close_fn = getattr(session, "close", None)
            if callable(close_fn):
                close_fn()

    worker_count = 1 if session_factory is not None or count <= 1 else min(6, count)
    if worker_count == 1:
        for _ in range(attempts_budget):
            if (
                len(collected) >= count
                or not rotator.has_available_capacity()
                or (enable_wg and rotator.wg_unavailable_on_free_tier)
            ):
                break
            _allocate_one()
    else:
        remaining = attempts_budget
        while (
            remaining > 0
            and len(collected) < count
            and rotator.has_available_capacity()
            and not (enable_wg and rotator.wg_unavailable_on_free_tier)
        ):
            wave = min(remaining, max(worker_count, (count - len(collected)) + 2))
            remaining -= wave
            with ThreadPoolExecutor(max_workers=min(worker_count, wave)) as pool:
                futures = [pool.submit(_allocate_one) for _ in range(wave)]
                for fut in as_completed(futures):
                    fut.result()

    if enable_wg and not collected and rotator.wg_unavailable_on_free_tier and fallback_std:
        return fallback_std[:count]
    return collected
