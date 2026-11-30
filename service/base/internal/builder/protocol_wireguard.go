package builder

import (
	"encoding/base64"
	"errors"
	"fmt"
	"net/netip"
	"net/url"
	"strconv"
	"strings"

	"github.com/sagernet/sing-box/option"
	"github.com/sagernet/sing/common/json/badoption"
)

const (
	defaultWireGuardPort        = 51820
	defaultWireGuardIPv4Address = "172.16.0.2/32"
)

func buildWireGuardOptions(u *url.URL) (option.LegacyWireGuardOutboundOptions, error) {
	server, port, err := hostPort(u, defaultWireGuardPort)
	if err != nil {
		return option.LegacyWireGuardOutboundOptions{}, err
	}
	if port <= 0 || port > 65535 {
		return option.LegacyWireGuardOutboundOptions{}, fmt.Errorf("invalid wireguard port %d", port)
	}

	query := u.Query()
	privateKey := ""
	if u.User != nil {
		privateKey = strings.TrimSpace(u.User.Username())
	}
	if privateKey == "" {
		privateKey = firstNonEmpty(
			query.Get("private_key"),
			query.Get("privatekey"),
			query.Get("private-key"),
		)
	}
	if privateKey == "" {
		return option.LegacyWireGuardOutboundOptions{}, errors.New("wireguard uri missing private key")
	}

	peerPublicKey := firstNonEmpty(
		query.Get("publickey"),
		query.Get("public_key"),
		query.Get("public-key"),
		query.Get("peer_public_key"),
	)
	if peerPublicKey == "" {
		return option.LegacyWireGuardOutboundOptions{}, errors.New("wireguard uri missing peer public key")
	}
	if !validWireGuardKey(privateKey) || !validWireGuardKey(peerPublicKey) {
		return option.LegacyWireGuardOutboundOptions{}, errors.New("invalid wireguard private or peer public key")
	}

	rawAddress := firstNonEmpty(query.Get("address"), query.Get("ip"))
	localAddresses, err := parseWireGuardLocalAddresses(rawAddress)
	if err != nil {
		return option.LegacyWireGuardOutboundOptions{}, err
	}

	opts := option.LegacyWireGuardOutboundOptions{
		ServerOptions: option.ServerOptions{
			Server:     server,
			ServerPort: uint16(port),
		},
		PrivateKey:    privateKey,
		PeerPublicKey: peerPublicKey,
		LocalAddress:  badoption.Listable[netip.Prefix](localAddresses),
	}

	if psk := firstNonEmpty(
		query.Get("presharedkey"),
		query.Get("pre_shared_key"),
		query.Get("preshared-key"),
		query.Get("pre-shared-key"),
		query.Get("psk"),
	); psk != "" {
		if !validWireGuardKey(psk) {
			return option.LegacyWireGuardOutboundOptions{}, errors.New("invalid wireguard preshared key")
		}
		opts.PreSharedKey = psk
	}

	if mtuRaw := strings.TrimSpace(query.Get("mtu")); mtuRaw != "" {
		mtu, err := strconv.Atoi(mtuRaw)
		if err != nil || mtu < 576 || mtu > 65535 {
			return option.LegacyWireGuardOutboundOptions{}, fmt.Errorf("invalid wireguard mtu %q", mtuRaw)
		}
		opts.MTU = uint32(mtu)
	}

	if reservedRaw := strings.TrimSpace(query.Get("reserved")); reservedRaw != "" {
		reserved, err := parseWireGuardReserved(reservedRaw)
		if err != nil {
			return option.LegacyWireGuardOutboundOptions{}, err
		}
		opts.Reserved = reserved
	}

	if network := strings.ToLower(strings.TrimSpace(query.Get("network"))); network != "" {
		if network != "tcp" && network != "udp" {
			return option.LegacyWireGuardOutboundOptions{}, errors.New("invalid wireguard network")
		}
		opts.Network = option.NetworkList(network)
	}

	return opts, nil
}

func validWireGuardKey(value string) bool {
	if len(value) != base64.StdEncoding.EncodedLen(32) {
		return false
	}
	key, err := base64.StdEncoding.Strict().DecodeString(value)
	return err == nil && len(key) == 32
}

func parseWireGuardLocalAddresses(raw string) ([]netip.Prefix, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return []netip.Prefix{netip.MustParsePrefix(defaultWireGuardIPv4Address)}, nil
	}

	parts := strings.Split(trimmed, ",")
	prefixes := make([]netip.Prefix, 0, len(parts))
	for _, part := range parts {
		candidate := strings.TrimSpace(part)
		if candidate == "" {
			continue
		}
		if strings.Contains(candidate, "/") {
			prefix, err := netip.ParsePrefix(candidate)
			if err != nil {
				return nil, fmt.Errorf("invalid wireguard address prefix %q: %w", candidate, err)
			}
			prefixes = append(prefixes, prefix)
			continue
		}
		addr, err := netip.ParseAddr(candidate)
		if err != nil {
			return nil, fmt.Errorf("invalid wireguard address %q: %w", candidate, err)
		}
		prefixes = append(prefixes, netip.PrefixFrom(addr, addr.BitLen()))
	}
	if len(prefixes) == 0 {
		return nil, errors.New("wireguard address list is empty")
	}
	return prefixes, nil
}

func parseWireGuardReserved(raw string) ([]uint8, error) {
	if strings.Contains(raw, ",") {
		parts := strings.Split(raw, ",")
		if len(parts) != 3 {
			return nil, fmt.Errorf("wireguard reserved must have 3 comma-separated bytes, got %d", len(parts))
		}
		out := make([]uint8, 3)
		for i, part := range parts {
			val, err := strconv.Atoi(strings.TrimSpace(part))
			if err != nil || val < 0 || val > 255 {
				return nil, fmt.Errorf("invalid wireguard reserved byte %q", part)
			}
			out[i] = uint8(val)
		}
		return out, nil
	}

	decoded, err := base64.StdEncoding.DecodeString(raw)
	if err != nil {
		decoded, err = base64.RawStdEncoding.DecodeString(raw)
	}
	if err != nil || len(decoded) != 3 {
		return nil, fmt.Errorf("invalid wireguard reserved value %q", raw)
	}
	return []uint8{decoded[0], decoded[1], decoded[2]}, nil
}
