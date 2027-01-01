"""Read already-issued hosted proxies without account creation or provider writes."""
from __future__ import annotations

import base64
import ipaddress
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

from refresh_misub_guest_pool_audit import GuestRefreshError
from urnetwork_guest_collect import GuestCandidate, convert_https_proxy_to_easyproxy_uri
from urnetwork_guest_wireguard import parse_wireguard_ini_to_uri


def _check_endpoint(uri: str) -> None:
    parsed = urlsplit(uri)
    host = parsed.hostname or ""
    if not host or not parsed.port or parsed.path or len(host) > 253 or len(uri) > 8192 or any(c.isspace() for c in uri):
        raise ValueError
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (len(labels) < 2 or not labels[-1].isalpha() or labels[-1] in {"local", "localhost", "internal"}
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
            raise ValueError from None
    else:
        if not ip.is_global or ip.is_multicast or "%" in host:
            raise ValueError


def _candidate(row: dict, index: int) -> GuestCandidate:
    if not isinstance(row, dict) or row.keys() - {"country_code", "https_proxy_url", "wg_config", "strong_privacy"}:
        raise ValueError
    cc = row.get("country_code", "XX")
    if not isinstance(cc, str) or not re.fullmatch(r"[a-zA-Z]{2}", cc) or not isinstance(row.get("strong_privacy", False), bool):
        raise ValueError
    cc = cc.upper()
    wg = "wg_config" in row
    if wg == ("https_proxy_url" in row):
        raise ValueError
    raw = row["wg_config" if wg else "https_proxy_url"]
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError
    if wg:
        sections = [s.strip().lower() for s in raw.splitlines() if s.strip().startswith("[")]
        if sections != ["[interface]", "[peer]"]:
            raise ValueError
        uri, key = parse_wireguard_ini_to_uri(raw, f"UR-WG-{cc}-{index}")
        parsed = urlsplit(uri)
        query = parse_qs(parsed.query, strict_parsing=True)
        keys = [unquote(parsed.username or ""), *query.get("publickey", []), *query.get("presharedkey", [])]
        if (parsed.netloc.count("@") != 1 or len(query.get("publickey", [])) != 1 or uri.count("#") != 1
                or uri.count("?") != 1 or any(len(base64.b64decode(k, validate=True)) != 32 for k in keys)):
            raise ValueError
    else:
        # Only the signed HTTPS URL. Never accept a plaintext proxy or a
        # caller-supplied query, name, alternate SNI, or embedded login.
        if not re.fullmatch(r"https://[A-Za-z0-9]{16,63}\.[A-Za-z0-9.-]+(?::[1-9][0-9]{0,4})?/?", raw):
            raise ValueError
        uri, key = convert_https_proxy_to_easyproxy_uri(raw.rstrip("/"), f"UR-STD-{cc}-{index}")
    _check_endpoint(uri)
    return GuestCandidate(uri=uri, dedupe_key=key, enable_wg=wg, country_code=cc)


def provisioned_inventory(raw: str, countries: list[str] | None, strong_privacy: bool) -> dict[bool, list[GuestCandidate]]:
    if not raw.strip():
        raise GuestRefreshError("EASYPROXY_GUEST_CONFIGS required: anonymous hosted proxies discontinued")
    inventory: dict[bool, list[GuestCandidate]] = {False: [], True: []}
    seen: set[str] = set()
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError
        for index, row in enumerate(rows, 1):
            item = _candidate(row, index)
            if item.dedupe_key in seen:
                raise ValueError
            seen.add(item.dedupe_key)
            if countries and item.country_code not in countries:
                continue
            if strong_privacy and row.get("strong_privacy") is not True:
                continue
            inventory[item.enable_wg].append(item)
    except (ValueError, TypeError, OverflowError):
        raise GuestRefreshError("invalid or duplicate provisioned guest configuration") from None
    return inventory
