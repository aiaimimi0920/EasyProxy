package config

import (
	"fmt"
	"net/url"
	"strconv"
	"strings"
)

func buildWireGuardURIFromSingbox(name string, outbound map[string]any) (string, error) {
	peer := outbound
	pubKeyField := "peer_public_key"
	if value, exists := outbound["peers"]; exists {
		peers, ok := value.([]any)
		if !ok || len(peers) > 1 {
			return "", fmt.Errorf("wireguard URI supports only one peer")
		}
		if len(peers) == 1 {
			peer, ok = peers[0].(map[string]any)
			if !ok || !fullWireGuardRoutes(peer["allowed_ips"]) {
				return "", fmt.Errorf("wireguard URI cannot represent this peer routing policy")
			}
			pubKeyField = "public_key"
		}
	}
	server, port, err := singboxServerPort(peer)
	if err != nil {
		return "", err
	}

	privateKey := singboxString(outbound, "private_key")
	if privateKey == "" {
		return "", fmt.Errorf("wireguard outbound missing private_key")
	}

	peerPublicKey := singboxString(peer, pubKeyField)
	preSharedKey := singboxString(peer, "pre_shared_key")
	if peerPublicKey == "" {
		return "", fmt.Errorf("wireguard outbound missing peer_public_key")
	}

	params := url.Values{}
	params.Set("publickey", peerPublicKey)
	if addrs := singboxStringList(outbound, "local_address"); len(addrs) > 0 {
		params.Set("address", strings.Join(addrs, ","))
	} else if addrs := singboxStringList(outbound, "address"); len(addrs) > 0 {
		params.Set("address", strings.Join(addrs, ","))
	}
	if preSharedKey != "" {
		params.Set("presharedkey", preSharedKey)
	}
	if mtu := singboxInt(outbound, "mtu"); mtu > 0 {
		params.Set("mtu", strconv.Itoa(mtu))
	}
	if !setWireGuardReserved(params, peer["reserved"]) {
		return "", fmt.Errorf("invalid wireguard reserved field")
	}

	u := &url.URL{
		Scheme:   "wireguard",
		User:     url.User(privateKey),
		Host:     netJoinHostPort(server, port),
		RawQuery: params.Encode(),
	}
	return appendFragment(u.String(), defaultOutboundDisplayName(name, server, port)), nil
}

// A single URI without a peer table routes both families to its one peer.
// Reject restricted or multi-peer imports rather than silently broadening them.
func fullWireGuardRoutes(value any) bool {
	ips := singboxStringList(map[string]any{"ips": value}, "ips")
	return len(ips) == 2 && ((ips[0] == "0.0.0.0/0" && ips[1] == "::/0") ||
		(ips[1] == "0.0.0.0/0" && ips[0] == "::/0"))
}

func setWireGuardReserved(params url.Values, value any) bool {
	if value == nil {
		return true
	}
	parts := singboxStringList(map[string]any{"reserved": value}, "reserved")
	_, scalar := value.(string)
	if len(parts) != 3 && !(scalar && len(parts) == 1) {
		return false
	}
	params.Set("reserved", strings.Join(parts, ","))
	return true
}

func buildClashWireGuardURI(p clashProxy) string {
	if p.Server == "" || p.Port <= 0 || p.PrivateKey == "" || p.PublicKey == "" ||
		p.WGPeers != nil || (p.AllowedIPs != nil && !fullWireGuardRoutes(p.AllowedIPs)) {
		return ""
	}
	params := url.Values{}
	params.Set("publickey", p.PublicKey)

	var addresses []string
	switch v := p.IP.(type) {
	case string:
		if s := strings.TrimSpace(v); s != "" {
			addresses = append(addresses, s)
		}
	case []any:
		for _, item := range v {
			if s := strings.TrimSpace(fmt.Sprint(item)); s != "" {
				addresses = append(addresses, s)
			}
		}
	case []string:
		for _, item := range v {
			if s := strings.TrimSpace(item); s != "" {
				addresses = append(addresses, s)
			}
		}
	}
	if s := strings.TrimSpace(p.IPv6); s != "" {
		already := false
		for _, existing := range addresses {
			if existing == s {
				already = true
				break
			}
		}
		if !already {
			addresses = append(addresses, s)
		}
	}
	if len(addresses) > 0 {
		params.Set("address", strings.Join(addresses, ","))
	}
	if p.PreSharedKey != "" {
		params.Set("presharedkey", p.PreSharedKey)
	}
	if p.MTU > 0 {
		params.Set("mtu", strconv.Itoa(p.MTU))
	}
	if !setWireGuardReserved(params, p.Reserved) {
		return ""
	}

	u := &url.URL{
		Scheme:   "wireguard",
		User:     url.User(p.PrivateKey),
		Host:     netJoinHostPort(p.Server, p.Port),
		RawQuery: params.Encode(),
		Fragment: p.Name,
	}
	return u.String()
}
