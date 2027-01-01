"""Parse an offline Guest WireGuard configuration into a node URI."""
from __future__ import annotations

import re
import urllib.parse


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
