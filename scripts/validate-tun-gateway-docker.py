#!/usr/bin/env python3
"""Run an isolated dual-stack native-TUN data-plane validation with Docker."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from ipaddress import ip_address
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time


ROOT = Path(__file__).resolve().parents[1]
SERVICE_ROOT = ROOT / "service" / "base"
CURRENT_STAGE = "startup"


def stage(name: str) -> None:
    global CURRENT_STAGE
    CURRENT_STAGE = name
    print(f"E2E_STAGE {name}", flush=True)


def run(*args: str, capture: bool = False, check: bool = True, cwd: Path | None = None) -> str:
    result = subprocess.run(
        list(args),
        cwd=cwd,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and result.returncode != 0:
        if capture:
            sys.stderr.write(result.stdout)
            sys.stderr.write(result.stderr)
        raise subprocess.CalledProcessError(result.returncode, args, output=result.stdout, stderr=result.stderr)
    return (result.stdout + result.stderr).strip() if capture else ""


def docker(*args: str, capture: bool = False, check: bool = True) -> str:
    return run("docker", *args, capture=capture, check=check)


def try_docker(*args: str) -> tuple[int, str]:
    result = subprocess.run(
        ["docker", *args],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.returncode, (result.stdout + result.stderr).strip()


def write_text(path: Path, value: str) -> None:
    path.write_text(textwrap.dedent(value).lstrip(), encoding="utf-8", newline="\n")


def build_quic_probe(work: Path) -> Path:
    source = work / "quic_probe.go"
    binary = work / "quic-probe"
    write_text(
        source,
        r'''
        package main

        import (
            "context"
            "crypto/rand"
            "crypto/rsa"
            "crypto/tls"
            "crypto/x509"
            "crypto/x509/pkix"
            "fmt"
            "io"
            "math/big"
            "net"
            "os"
            "time"

            quic "github.com/sagernet/quic-go"
        )

        const protocol = "easyproxy-quic-probe"

        func must(err error) {
            if err != nil { panic(err) }
        }

        func serverTLS() *tls.Config {
            key, err := rsa.GenerateKey(rand.Reader, 2048)
            must(err)
            template := x509.Certificate{
                SerialNumber: big.NewInt(1),
                Subject: pkix.Name{CommonName: "easyproxy-quic-probe"},
                NotBefore: time.Now().Add(-time.Hour),
                NotAfter: time.Now().Add(time.Hour),
                KeyUsage: x509.KeyUsageKeyEncipherment | x509.KeyUsageDigitalSignature,
                ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
            }
            der, err := x509.CreateCertificate(rand.Reader, &template, &template, &key.PublicKey, key)
            must(err)
            return &tls.Config{
                Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: key}},
                NextProtos: []string{protocol},
            }
        }

        func server() {
            listener, err := quic.ListenAddr("[::]:443", serverTLS(), &quic.Config{})
            must(err)
            defer listener.Close()
            must(os.WriteFile("/tmp/quic-ready", []byte("ready\n"), 0644))
            fmt.Println("QUIC_SERVER_READY")
            for index := 0; index < 2; index++ {
                conn, err := listener.Accept(context.Background())
                must(err)
                stream, err := conn.AcceptStream(context.Background())
                must(err)
                request, err := io.ReadAll(stream)
                must(err)
                _, err = stream.Write(append([]byte("QUIC-ECHO:"), request...))
                must(err)
                must(stream.Close())
                select {
                case <-conn.Context().Done():
                case <-time.After(3 * time.Second):
                }
            }
        }

        func client(host string) {
            ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
            defer cancel()
            conn, err := quic.DialAddr(ctx, net.JoinHostPort(host, "443"), &tls.Config{
                InsecureSkipVerify: true,
                NextProtos: []string{protocol},
            }, &quic.Config{})
            must(err)
            stream, err := conn.OpenStreamSync(ctx)
            must(err)
            _, err = stream.Write([]byte("hello"))
            must(err)
            must(stream.Close())
            response := make([]byte, len("QUIC-ECHO:hello"))
            _, err = io.ReadFull(stream, response)
            must(err)
            if string(response) != "QUIC-ECHO:hello" { panic(fmt.Sprintf("unexpected response %q", response)) }
            must(conn.CloseWithError(0, "done"))
            fmt.Println("PASS real-quic", host)
        }

        func main() {
            if len(os.Args) < 2 { panic("usage: server|client host...") }
            if os.Args[1] == "server" { server(); return }
            for _, host := range os.Args[2:] { client(host) }
        }
        ''',
    )
    env = os.environ.copy()
    env.update({"CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "amd64"})
    result = subprocess.run(
        ["go", "build", "-o", str(binary), str(source)],
        cwd=SERVICE_ROOT,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, result.args)
    return binary


def write_fixtures(work: Path, client_ipv4_cidr: str, client_ipv6_cidr: str) -> None:
    write_text(
        work / "config.yaml",
        """
        mode: pool
        log_level: debug
        database_path: /var/lib/easyproxy/data/data.db
        dns:
          enabled: true
          remote_servers: [https://cloudflare-dns.com/dns-query]
          strategy: as_is
        listener:
          address: 0.0.0.0
          port: 22323
          protocol: mixed
        management:
          enabled: true
          address: 127.0.0.1
          port: 29888
          password: e2e-validation-only
        subscription_refresh: {enabled: false}
        source_sync: {enabled: false}
        geoip: {enabled: false}
        routing:
          enabled: false
          default_strategy: stable
          use_default_rules: true
          final_policy: PROXY
        gateway:
          enabled: true
          mode: tun
          listen: 0.0.0.0:15001
          ingress:
            interfaces: [lan0]
            trusted_cidrs: [__CLIENT_IPV4_CIDR__, "__CLIENT_IPV6_CIDR__"]
          capture: {tcp: disabled, udp: disabled, preserve_original_destination: true}
          routing: {final_policy: PROXY, no_available_proxy_policy: DIRECT}
          dns: {enabled: true, listen: "0.0.0.0:53"}
          tun:
            interface_name: easyproxy0
            addresses: [172.31.255.1/30, "fd31:255::1/126"]
            stack: mixed
            mtu: 1500
            ipv4: true
            ipv6: true
            udp: true
            strict_route: true
            dns_hijack: true
            fake_ip: true
            fake_ipv4_range: 198.18.0.0/16
            fake_ipv6_range: "fc00::/18"
        nodes: []
        subscriptions: []
        """.replace("__CLIENT_IPV4_CIDR__", client_ipv4_cidr).replace("__CLIENT_IPV6_CIDR__", client_ipv6_cidr),
    )
    write_text(
        work / "origin.py",
        r'''
        import socket, threading, time

        def tcp_server(family, address, ready):
            server = socket.socket(family, socket.SOCK_STREAM)
            if family == socket.AF_INET6:
                server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((address, 18080)); server.listen(16); ready.set()
            while True:
                client, _ = server.accept()
                try:
                    client.sendall(b"TCP-ECHO:" + client.recv(4096))
                finally:
                    client.close()

        def udp_server(family, address, ready):
            server = socket.socket(family, socket.SOCK_DGRAM)
            if family == socket.AF_INET6:
                server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            server.bind((address, 444)); ready.set()
            while True:
                data, peer = server.recvfrom(65535)
                server.sendto(b"UDP-ECHO:" + data, peer)

        ready_events = []
        for family, address in [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")]:
            for target in (tcp_server, udp_server):
                ready = threading.Event(); ready_events.append(ready)
                threading.Thread(target=target, args=(family, address, ready), daemon=True).start()
        if not all(ready.wait(5) for ready in ready_events): raise RuntimeError("origin listeners did not become ready")
        with open("/tmp/origin-ready", "w", encoding="utf-8") as marker: marker.write("ready\n")
        print("ORIGIN_READY", flush=True)
        while True: time.sleep(3600)
        ''',
    )
    write_text(
        work / "client.py",
        r'''
        import ipaddress, os, socket, struct, time

        def tcp(host, family):
            conn = socket.socket(family, socket.SOCK_STREAM); conn.settimeout(8)
            conn.connect((host, 18080)); conn.sendall(b"hello")
            response = conn.recv(1024); conn.close()
            assert response == b"TCP-ECHO:hello", response

        def udp(host, family):
            conn = socket.socket(family, socket.SOCK_DGRAM); conn.settimeout(8)
            conn.sendto(b"datagram", (host, 444)); response, _ = conn.recvfrom(1024); conn.close()
            assert response == b"UDP-ECHO:datagram", response

        def dns_query(qtype, conn):
            qname = b"".join(bytes([len(part)]) + part.encode() for part in "example.com".split(".")) + b"\0"
            last = "no response"
            for attempt in range(10):
                txid = 0x4550 + attempt
                packet = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", qtype, 1)
                try:
                    conn.sendto(packet, ("1.1.1.1", 53)); data, _ = conn.recvfrom(4096)
                except TimeoutError: last = f"attempt={attempt + 1} timeout"; continue
                rid, flags, _, answers, _, _ = struct.unpack("!HHHHHH", data[:12])
                if qtype in (12, 15) and rid == txid and flags & 0x8000:
                    assert flags & 0xF == 5 and answers == 0, (qtype, flags, answers)
                    return
                if rid != txid or not flags & 0x8000 or answers == 0:
                    last = f"attempt={attempt + 1} id={rid:#x} rcode={flags & 0xF} answers={answers}"
                    time.sleep(0.5)
                    continue
                offset = 12
                while data[offset]: offset += 1 + data[offset]
                offset += 5
                answer_types = []
                for _ in range(answers):
                    if data[offset] & 0xC0 == 0xC0: offset += 2
                    else:
                        while data[offset]: offset += 1 + data[offset]
                        offset += 1
                    answer_type, _, _, length = struct.unpack("!HHIH", data[offset:offset + 10]); offset += 10
                    raw = data[offset:offset + length]; offset += length
                    answer_types.append(answer_type)
                    if answer_type == qtype: return ipaddress.ip_address(raw)
                last = f"attempt={attempt + 1} rcode={flags & 0xF} answer_types={answer_types}"
            raise AssertionError(f"missing DNS answer qtype={qtype}; {last}")

        def fake_ip_http(address, family):
            conn = socket.socket(family, socket.SOCK_STREAM); conn.settimeout(12)
            conn.connect((str(address), 80))
            conn.sendall(b"GET / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n")
            response = conn.recv(256); conn.close()
            assert response.startswith(b"HTTP/1.1"), response

        origin_ipv4 = os.environ["EASYPROXY_E2E_ORIGIN_IPV4"]
        origin_ipv6 = os.environ["EASYPROXY_E2E_ORIGIN_IPV6"]
        tcp(origin_ipv4, socket.AF_INET); print("PASS ipv4-tcp")
        udp(origin_ipv4, socket.AF_INET); print("PASS ipv4-udp")
        tcp(origin_ipv6, socket.AF_INET6); print("PASS ipv6-tcp")
        udp(origin_ipv6, socket.AF_INET6); print("PASS ipv6-udp")
        dns_ipv4 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); dns_ipv4.settimeout(10); dns_ipv4.bind(("0.0.0.0", 0))
        # Validate an AAAA result through the hijacked IPv4 resolver; IPv6 transport is covered above.
        dns_aaaa = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); dns_aaaa.settimeout(10); dns_aaaa.bind(("0.0.0.0", 0))
        try:
            ipv4_answer = dns_query(1, dns_ipv4); assert ipv4_answer in ipaddress.ip_network("198.18.0.0/16"); print("PASS dns-a", ipv4_answer)
            ipv6_answer = dns_query(28, dns_aaaa); assert ipv6_answer in ipaddress.ip_network("fc00::/18"); print("PASS dns-aaaa", ipv6_answer)
            dns_query(12, dns_ipv4); print("PASS dns-ptr-refused")
            dns_query(15, dns_ipv4); print("PASS dns-mx-refused")
        finally:
            dns_ipv4.close(); dns_aaaa.close()
        fake_ip_http(ipv4_answer, socket.AF_INET); print("PASS fake-ipv4-connect")
        fake_ip_http(ipv6_answer, socket.AF_INET6); print("PASS fake-ipv6-connect")
        ''',
    )
    write_text(
        work / "socks_udp.py",
        r'''
        import os, socket, struct

        def receive(conn, length):
            result = b""
            while len(result) < length:
                part = conn.recv(length - len(result))
                if not part: raise RuntimeError("unexpected SOCKS EOF")
                result += part
            return result

        def receive_address(conn, address_type):
            if address_type == 1: host = socket.inet_ntop(socket.AF_INET, receive(conn, 4))
            elif address_type == 4: host = socket.inet_ntop(socket.AF_INET6, receive(conn, 16))
            elif address_type == 3: host = receive(conn, receive(conn, 1)[0]).decode()
            else: raise RuntimeError(f"unsupported ATYP {address_type}")
            return host, struct.unpack("!H", receive(conn, 2))[0]

        gateway_ipv4 = os.environ["EASYPROXY_E2E_GATEWAY_IPV4"]
        origin_ipv4 = os.environ["EASYPROXY_E2E_ORIGIN_IPV4"]
        control = socket.create_connection((gateway_ipv4, 22323), 8); control.settimeout(8)
        control.sendall(b"\x05\x01\x00"); assert receive(control, 2) == b"\x05\x00"
        control.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
        header = receive(control, 4); assert header[:2] == b"\x05\x00", header
        relay_host, relay_port = receive_address(control, header[3])
        if relay_host in ("0.0.0.0", "::"): relay_host = gateway_ipv4
        conn = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); conn.settimeout(10)
        request = b"\x00\x00\x00\x01" + socket.inet_aton(origin_ipv4) + struct.pack("!H", 444) + b"socks-udp"
        conn.sendto(request, (relay_host, relay_port)); response, _ = conn.recvfrom(4096)
        assert response[:3] == b"\x00\x00\x00" and response.endswith(b"UDP-ECHO:socks-udp"), response
        print("PASS socks5-udp-associate")
        ''',
    )

def copy_into(container: str, source: Path, target: str) -> None:
    docker("cp", str(source), f"{container}:{target}")

def wait_gateway(container: str) -> None:
    for _ in range(30):
        rules = docker("exec", container, "nft", "list", "table", "inet", "easyproxy_gateway", capture=True, check=False)
        if "table inet easyproxy_gateway" in rules:
            return
        status = docker("inspect", "-f", "{{.State.Running}}", container, capture=True, check=False)
        if status != "true":
            break
        time.sleep(1)
    docker("logs", "--tail", "150", container, check=False)
    raise RuntimeError("native TUN gateway did not become ready")

def wait_origin(container: str) -> None:
    for _ in range(30):
        ready = docker(
            "exec",
            container,
            "sh",
            "-c",
            "test -f /tmp/origin-ready && test -f /tmp/quic-ready && echo ready",
            capture=True,
            check=False,
        )
        if ready == "ready":
            return
        status = docker("inspect", "-f", "{{.State.Running}}", container, capture=True, check=False)
        if status != "true":
            break
        time.sleep(1)
    raise RuntimeError("origin TCP, UDP, and QUIC listeners did not become ready")

def wait_gateway_status(container: str) -> dict[str, object]:
    code = "import json,urllib.request; r=urllib.request.Request('http://127.0.0.1:29888/api/gateway/status',headers={'Authorization':'e2e-validation-only'}); print(json.dumps(json.load(urllib.request.urlopen(r))))"
    raw = ""
    for _ in range(30):
        raw = docker("exec", container, "python3", "-c", code, capture=True, check=False)
        try:
            status = json.loads(raw)
            if all(status.get(key) for key in ("enabled", "applied", "tun_ready")): return status
        except json.JSONDecodeError:
            pass
        time.sleep(1)
    state = docker("inspect", "-f", "{{.State.Status}}/{{.State.ExitCode}}", container, capture=True, check=False)
    raise RuntimeError(f"gateway management API did not become ready; container={state}; last={raw.splitlines()[-1:]}")



def assert_gateway_interfaces(gateway: str, attachments: list[tuple[str, str, str, str]]) -> None:
    addresses = json.loads(docker("exec", gateway, "ip", "-j", "address", "show", capture=True))
    by_name = {item["ifname"]: {ip_address(entry["local"]) for entry in item.get("addr_info", [])}
               for item in addresses}
    for network, ipv4, ipv6, interface in attachments:
        actual = by_name.get(interface, set())
        if not {ip_address(ipv4), ip_address(ipv6)}.issubset(actual):
            raise RuntimeError(f"gateway network {network} expected {ipv4},{ipv6} on {interface}; actual={by_name}")
        print(f"E2E_INTERFACE network={network} interface={interface} ipv4={ipv4} ipv6={ipv6}", flush=True)


def install_packet_counters(gateway: str, client_ipv4: str, origin_ipv4: str) -> None:
    # These accept-only chains observe the fixture namespace; they do not mark,
    # redirect, accept early, or drop packets in the production gateway chains.
    table = "easyproxy_e2e_diag"
    docker("exec", gateway, "nft", "add", "table", "inet", table)
    for chain, hook, priority in (("before", "prerouting", "-151"),
                                  ("after", "prerouting", "-149"),
                                  ("outgoing", "output", "-151")):
        docker("exec", gateway, "nft", "add", "chain", "inet", table, chain,
               "{", "type", "filter", "hook", hook, "priority", priority + ";", "policy", "accept;", "}")
    addresses = json.loads(docker("exec", gateway, "ip", "-j", "address", "show", capture=True))
    for interface in addresses:
        docker("exec", gateway, "nft", "add", "rule", "inet", table, "before",
               "iifname", interface["ifname"], "ip", "saddr", client_ipv4,
               "ip", "daddr", origin_ipv4, "tcp", "dport", "18080", "counter")
    docker("exec", gateway, "nft", "add", "rule", "inet", table, "after",
           "ip", "saddr", client_ipv4, "ip", "daddr", origin_ipv4,
           "tcp", "dport", "18080", "meta", "mark", "0x1", "counter")
    docker("exec", gateway, "nft", "add", "rule", "inet", table, "outgoing",
           "ip", "daddr", origin_ipv4, "tcp", "dport", "18080", "counter")
    docker("exec", gateway, "nft", "add", "rule", "inet", table, "before",
           "ip", "saddr", origin_ipv4, "tcp", "sport", "18080", "counter")


def dump_network_diagnostics(containers: list[str]) -> None:
    # Best effort, so diagnostics never replace the original exception.
    commands = (
        ("ip", "-j", "address", "show"),
        ("ip", "-4", "route", "show", "table", "all"),
        ("ip", "-6", "route", "show", "table", "all"),
        ("ip", "-4", "rule", "show"),
        ("ip", "-6", "rule", "show"),
        ("ip", "neigh", "show"),
        ("nft", "-a", "list", "table", "inet", "easyproxy_gateway"),
        ("nft", "-a", "list", "table", "inet", "easyproxy_e2e_diag"),
    )
    for container in containers:
        for command in commands:
            if command[0] == "nft" and "tun-gateway-" not in container:
                continue
            try:
                code, output = try_docker("exec", container, *command)
                print(f"E2E_DIAG {container} {' '.join(command)} exit={code}\n{output}", flush=True)
            except Exception as error:
                print(f"E2E_DIAG {container} diagnostic failed: {type(error).__name__}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="easyproxy-native-tun:e2e")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--gateway-network-order", choices=("client-first", "origin-first"), default="client-first")
    args = parser.parse_args()
    if shutil.which("docker") is None or shutil.which("go") is None:
        raise RuntimeError("docker and go are required")
    stage("docker-capability")
    docker("info", capture=True)
    if args.build:
        stage("image-build")
        docker("build", "-f", str(ROOT / "deploy/service/base/Dockerfile"), "-t", args.image, str(ROOT))
    else:
        stage("image-inspect")
        docker("image", "inspect", args.image, capture=True)

    suffix = f"{os.getpid()}-{time.time_ns()}"
    gateway = f"easyproxy-tun-gateway-{suffix}"
    origin = f"easyproxy-tun-origin-{suffix}"
    client = f"easyproxy-tun-client-{suffix}"
    containers = [client, gateway, origin]
    networks: list[str] = []
    work: Path | None = None
    try:
        with nullcontext(tempfile.mkdtemp(prefix="easyproxy-tun-e2e-")) as temp:
            work = Path(temp)
            (work / "data").mkdir()

            stage("network-create")
            last_network_error = "no candidate attempted"
            # Docker rejects overlapping subnets, so scan deterministic documentation ranges.
            for offset in range(14):
                block = (os.getpid() + offset) % 14
                host = block * 16
                client_ipv4_cidr = f"192.0.2.{host}/28"
                client_ipv4_gateway = f"192.0.2.{host + 1}"
                gateway_client_ipv4 = f"192.0.2.{host + 2}"
                client_ipv4 = f"192.0.2.{host + 3}"
                origin_ipv4_cidr = f"203.0.113.{host}/28"
                origin_ipv4_gateway = f"203.0.113.{host + 1}"
                origin_ipv4 = f"203.0.113.{host + 2}"
                gateway_origin_ipv4 = f"203.0.113.{host + 3}"
                client_ipv6_cidr = f"2001:db8:1:{block:x}::/64"
                client_ipv6_gateway = f"2001:db8:1:{block:x}::1"
                gateway_client_ipv6 = f"2001:db8:1:{block:x}::2"
                client_ipv6 = f"2001:db8:1:{block:x}::3"
                origin_ipv6_cidr = f"2001:db8:2:{block:x}::/64"
                origin_ipv6_gateway = f"2001:db8:2:{block:x}::1"
                origin_ipv6 = f"2001:db8:2:{block:x}::2"
                gateway_origin_ipv6 = f"2001:db8:2:{block:x}::3"
                client_network = f"easyproxy-tun-client-{suffix}-{block}"
                origin_network = f"easyproxy-tun-origin-{suffix}-{block}"

                returncode, output = try_docker(
                    "network", "create", "--ipv6",
                    "--subnet", client_ipv4_cidr, "--gateway", client_ipv4_gateway,
                    "--subnet", client_ipv6_cidr, "--gateway", client_ipv6_gateway,
                    client_network,
                )
                if returncode != 0:
                    last_network_error = output
                    continue
                networks.append(client_network)
                returncode, output = try_docker(
                    "network", "create", "--ipv6",
                    "--subnet", origin_ipv4_cidr, "--gateway", origin_ipv4_gateway,
                    "--subnet", origin_ipv6_cidr, "--gateway", origin_ipv6_gateway,
                    origin_network,
                )
                if returncode == 0:
                    networks.append(origin_network)
                    break
                last_network_error = output
                docker("network", "rm", client_network, capture=True, check=False)
            else:
                raise RuntimeError(f"could not allocate isolated Docker subnets: {last_network_error[-500:]}")

            print(f"E2E_NETWORK client={client_ipv4_cidr},{client_ipv6_cidr} origin={origin_ipv4_cidr},{origin_ipv6_cidr}", flush=True)
            write_fixtures(work, client_ipv4_cidr, client_ipv6_cidr)
            stage("quic-probe-build")
            quic_probe = build_quic_probe(work)

            stage("origin-start")
            docker("run", "-d", "--name", origin, "--network", origin_network, "--ip", origin_ipv4, "--ip6", origin_ipv6, "--entrypoint", "sleep", args.image, "600")
            for fixture in ("origin.py",): copy_into(origin, work / fixture, f"/tmp/{fixture}")
            copy_into(origin, quic_probe, "/tmp/quic-probe")
            docker("exec", origin, "chmod", "755", "/tmp/quic-probe")
            docker("exec", "-d", origin, "python3", "/tmp/origin.py")
            docker("exec", "-d", origin, "/tmp/quic-probe", "server")
            stage("origin-ready")
            wait_origin(origin)

            stage("gateway-create")
            attachments = [
                (client_network, gateway_client_ipv4, gateway_client_ipv6, "lan0"),
                (origin_network, gateway_origin_ipv4, gateway_origin_ipv6, "wan0"),
            ]
            if args.gateway_network_order == "origin-first":
                attachments.reverse()
            first, second = attachments
            first_network = f"name={first[0]},ip={first[1]},ip6={first[2]},driver-opt=com.docker.network.endpoint.ifname={first[3]}"
            docker("create", "--name", gateway, "--network", first_network, "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW", "--device", "/dev/net/tun", "--sysctl", "net.ipv4.ip_forward=1", "--sysctl", "net.ipv6.conf.all.forwarding=1", "-e", "EASY_PROXY_RUN_AS_ROOT=1", "-v", f"{work / 'config.yaml'}:/etc/easyproxy/config.yaml:ro", "-v", f"{work / 'data'}:/var/lib/easyproxy/data", args.image)
            docker("network", "connect", "--ip", second[1], "--ip6", second[2],
                   "--driver-opt", f"com.docker.network.endpoint.ifname={second[3]}", second[0], gateway)
            docker("start", gateway)
            stage("gateway-interfaces")
            assert_gateway_interfaces(gateway, attachments)
            stage("gateway-ready")
            wait_gateway(gateway)

            stage("gateway-status")
            status = wait_gateway_status(gateway)
            expected = {"applied": True, "tun_ready": True, "ipv4": True, "ipv6": True, "udp": True, "dns": True}
            if any(status.get(key) != value for key, value in expected.items()):
                raise RuntimeError(f"unexpected gateway status: {status}")

            stage("client-start")
            docker("run", "-d", "--name", client, "--network", client_network, "--ip", client_ipv4, "--ip6", client_ipv6, "--cap-add", "NET_ADMIN", "--entrypoint", "sleep", args.image, "600")
            for fixture in ("client.py", "socks_udp.py"): copy_into(client, work / fixture, f"/tmp/{fixture}")
            copy_into(client, quic_probe, "/tmp/quic-probe")
            docker("exec", client, "chmod", "755", "/tmp/quic-probe")
            docker("exec", client, "sh", "-c", f"ip route replace default via {gateway_client_ipv4} && ip -6 route replace default via {gateway_client_ipv6}")
            stage("network-diagnostics")
            install_packet_counters(gateway, client_ipv4, origin_ipv4)
            dump_network_diagnostics(containers)
            stage("client-tcp-udp-dns-fakeip")
            print(docker("exec", "-e", f"EASYPROXY_E2E_ORIGIN_IPV4={origin_ipv4}", "-e", f"EASYPROXY_E2E_ORIGIN_IPV6={origin_ipv6}", client, "python3", "/tmp/client.py", capture=True), flush=True)
            dump_network_diagnostics(containers)
            stage("client-quic")
            print(docker("exec", client, "/tmp/quic-probe", "client", origin_ipv4, origin_ipv6, capture=True), flush=True)
            stage("client-socks-udp")
            print(docker("exec", "-e", f"EASYPROXY_E2E_GATEWAY_IPV4={gateway_client_ipv4}", "-e", f"EASYPROXY_E2E_ORIGIN_IPV4={origin_ipv4}", client, "python3", "/tmp/socks_udp.py", capture=True), flush=True)
            stage("gateway-log-check")
            logs = docker("logs", gateway, capture=True)
            if "panic:" in logs:
                raise RuntimeError("gateway panicked during E2E validation")
            print("ALL_TUN_E2E_PASS")
            return 0
    except Exception:
        dump_network_diagnostics(containers)
        logs = docker("logs", gateway, capture=True, check=False)
        if logs:
            print("E2E_GATEWAY_LOG_TAIL", file=sys.stderr, flush=True)
            print("\n".join(logs.splitlines()[-200:]), file=sys.stderr, flush=True)
        raise
    finally:
        for container in containers:
            docker("rm", "-f", container, check=False)
        for network in networks:
            docker("network", "rm", network, check=False)
        if work is not None and work.exists():
            docker("run", "--rm", "--entrypoint", "chmod", "-v", f"{work}:/cleanup", args.image, "-R", "a+rwx", "/cleanup", capture=True, check=False)
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as error:
        tail = ((error.stderr or "") + (error.output or "")).splitlines()[-1:]
        print(f"::error title=Native TUN E2E failed::{CURRENT_STAGE}: command exited with {error.returncode}; last={tail}", file=sys.stderr, flush=True)
        raise
    except Exception as error:
        detail = str(error).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error title=Native TUN E2E failed::{CURRENT_STAGE}: {detail}", file=sys.stderr, flush=True)
        raise
