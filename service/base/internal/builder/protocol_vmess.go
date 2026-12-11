package builder

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"

	"easy_proxies/internal/config"

	C "github.com/sagernet/sing-box/constant"
	"github.com/sagernet/sing-box/option"
	"github.com/sagernet/sing/common/json/badoption"
)

type vmessJSON struct {
	V    interface{} `json:"v"`    // Version, can be string or int
	PS   string      `json:"ps"`   // Remarks/name
	Add  string      `json:"add"`  // Server address
	Port interface{} `json:"port"` // Server port, can be string or int
	ID   string      `json:"id"`   // UUID
	Aid  interface{} `json:"aid"`  // Alter ID, can be string or int
	Scy  string      `json:"scy"`  // Security/cipher
	Net  string      `json:"net"`  // Network type (tcp, ws, etc.)
	Type string      `json:"type"` // Header type
	Host string      `json:"host"` // Host header
	Path string      `json:"path"` // Path
	TLS  string      `json:"tls"`  // TLS (tls or empty)
	SNI  string      `json:"sni"`  // SNI
	ALPN string      `json:"alpn"` // ALPN
	FP   string      `json:"fp"`   // Fingerprint
}

func (v *vmessJSON) GetPort() int {
	switch p := v.Port.(type) {
	case float64:
		return int(p)
	case int:
		return p
	case string:
		port, _ := strconv.Atoi(p)
		return port
	}
	return 443
}

func (v *vmessJSON) GetAlterId() int {
	switch a := v.Aid.(type) {
	case float64:
		return int(a)
	case int:
		return a
	case string:
		aid, _ := strconv.Atoi(a)
		return aid
	}
	return 0
}

func buildVMessOptions(rawURI string, skipCertVerify bool) (option.VMessOutboundOptions, error) {
	// Remove vmess:// prefix
	encoded := strings.TrimPrefix(rawURI, "vmess://")

	// Try to decode as base64 JSON (standard format)
	decoded, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil {
		// Try URL-safe base64
		decoded, err = base64.RawURLEncoding.DecodeString(encoded)
		if err != nil {
			// Try as URL format: vmess://uuid@server:port?...
			return buildVMessOptionsFromURL(rawURI, skipCertVerify)
		}
	}

	var vmess vmessJSON
	if err := json.Unmarshal(decoded, &vmess); err != nil {
		return option.VMessOutboundOptions{}, fmt.Errorf("parse vmess json: %w", err)
	}

	if vmess.Add == "" {
		return option.VMessOutboundOptions{}, errors.New("vmess missing server address")
	}
	if vmess.ID == "" {
		return option.VMessOutboundOptions{}, errors.New("vmess missing uuid")
	}

	port := vmess.GetPort()
	if port == 0 {
		port = 443
	}

	opts := option.VMessOutboundOptions{
		ServerOptions: option.ServerOptions{
			Server:     vmess.Add,
			ServerPort: uint16(port),
		},
		UUID:     vmess.ID,
		AlterId:  vmess.GetAlterId(),
		Security: vmess.Scy,
	}

	// Default security
	if opts.Security == "" {
		opts.Security = "auto"
	}

	// Build transport options
	if transportType, ok := config.NormalizeV2RayTransport(vmess.Net); ok {
		if transportType != "" {
			transport := &option.V2RayTransportOptions{}
			switch transportType {
			case C.V2RayTransportTypeWebsocket:
				transport.Type = C.V2RayTransportTypeWebsocket
				wsPath, earlyDataSize, earlyDataHeader := parseWebSocketPathAndEarlyData(url.Values{"path": {vmess.Path}})
				if earlyDataSize > 0 {
					transport.WebsocketOptions.MaxEarlyData = earlyDataSize
					transport.WebsocketOptions.EarlyDataHeaderName = earlyDataHeader
				}
				transport.WebsocketOptions.Path = wsPath
				if vmess.Host != "" {
					transport.WebsocketOptions.Headers = badoption.HTTPHeader{"Host": {vmess.Host}}
				}
			case C.V2RayTransportTypeHTTP:
				transport.Type = C.V2RayTransportTypeHTTP
				transport.HTTPOptions.Path = vmess.Path
				if vmess.Host != "" {
					transport.HTTPOptions.Host = badoption.Listable[string]{vmess.Host}
				}
			case C.V2RayTransportTypeGRPC:
				transport.Type = C.V2RayTransportTypeGRPC
				transport.GRPCOptions.ServiceName = vmess.Path
			case C.V2RayTransportTypeHTTPUpgrade:
				transport.Type = C.V2RayTransportTypeHTTPUpgrade
				transport.HTTPUpgradeOptions.Path = vmess.Path
				if vmess.Host != "" {
					transport.HTTPUpgradeOptions.Headers = badoption.HTTPHeader{"Host": {vmess.Host}}
				}
			default:
				return option.VMessOutboundOptions{}, fmt.Errorf("unsupported vmess transport type %q", vmess.Net)
			}
			opts.Transport = transport
		}
	} else {
		return option.VMessOutboundOptions{}, fmt.Errorf("unsupported vmess transport type %q", vmess.Net)
	}

	// Build TLS options
	if strings.EqualFold(strings.TrimSpace(vmess.TLS), "tls") {
		tlsOptions := &option.OutboundTLSOptions{Enabled: true, Insecure: skipCertVerify}
		if vmess.SNI != "" {
			tlsOptions.ServerName = vmess.SNI
		} else if vmess.Host != "" {
			tlsOptions.ServerName = vmess.Host
		}
		if vmess.ALPN != "" {
			tlsOptions.ALPN = badoption.Listable[string](strings.Split(vmess.ALPN, ","))
		}
		if err := setUTLSFingerprint(tlsOptions, vmess.FP); err != nil {
			return option.VMessOutboundOptions{}, err
		}
		opts.OutboundTLSOptionsContainer = option.OutboundTLSOptionsContainer{TLS: tlsOptions}
	}

	return opts, nil
}

func buildVMessOptionsFromURL(rawURI string, skipCertVerify bool) (option.VMessOutboundOptions, error) {
	parsed, err := url.Parse(rawURI)
	if err != nil {
		return option.VMessOutboundOptions{}, fmt.Errorf("parse vmess url: %w", err)
	}

	uuid := parsed.User.Username()
	if uuid == "" {
		return option.VMessOutboundOptions{}, errors.New("vmess uri missing uuid")
	}

	server, port, err := hostPort(parsed, 443)
	if err != nil {
		return option.VMessOutboundOptions{}, err
	}

	query := parsed.Query()
	opts := option.VMessOutboundOptions{
		ServerOptions: option.ServerOptions{
			Server:     server,
			ServerPort: uint16(port),
		},
		UUID:     uuid,
		Security: query.Get("encryption"),
	}

	if opts.Security == "" {
		opts.Security = "auto"
	}

	if aid := query.Get("alterId"); aid != "" {
		opts.AlterId, _ = strconv.Atoi(aid)
	}
	if packetEncoding := firstNonEmpty(query.Get("packetEncoding"), query.Get("packet_encoding")); packetEncoding != "" {
		opts.PacketEncoding = packetEncoding
	}

	// Build transport
	if transport, err := buildV2RayTransport(query); err != nil {
		return option.VMessOutboundOptions{}, err
	} else if transport != nil {
		opts.Transport = transport
	}

	// Build TLS
	if tlsOptions, err := buildTLSOptions(query, skipCertVerify); err != nil {
		return option.VMessOutboundOptions{}, err
	} else if tlsOptions != nil {
		opts.OutboundTLSOptionsContainer = option.OutboundTLSOptionsContainer{TLS: tlsOptions}
	}

	return opts, nil
}
