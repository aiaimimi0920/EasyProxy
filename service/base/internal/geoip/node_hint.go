package geoip

import (
	"encoding/base64"
	"encoding/json"
	"net"
	"net/url"
	"regexp"
	"strings"
)

var urNetworkNodePattern = regexp.MustCompile(`(?i)^UR-(?:STD|WG)-([A-Z]{2})-\d+$`)

var isoCountryNames = map[string]string{
	"AE": "United Arab Emirates",
	"AR": "Argentina",
	"AT": "Austria",
	"AU": "Australia",
	"BE": "Belgium",
	"BG": "Bulgaria",
	"BR": "Brazil",
	"CA": "Canada",
	"CH": "Switzerland",
	"CL": "Chile",
	"CN": "China",
	"CO": "Colombia",
	"CZ": "Czechia",
	"DE": "Germany",
	"DK": "Denmark",
	"EE": "Estonia",
	"ES": "Spain",
	"FI": "Finland",
	"FR": "France",
	"GB": "United Kingdom",
	"GR": "Greece",
	"HK": "Hong Kong",
	"HR": "Croatia",
	"HU": "Hungary",
	"ID": "Indonesia",
	"IE": "Ireland",
	"IL": "Israel",
	"IN": "India",
	"IS": "Iceland",
	"IT": "Italy",
	"JP": "Japan",
	"KR": "South Korea",
	"LT": "Lithuania",
	"LU": "Luxembourg",
	"LV": "Latvia",
	"MO": "Macao",
	"MX": "Mexico",
	"MY": "Malaysia",
	"NL": "The Netherlands",
	"NO": "Norway",
	"NZ": "New Zealand",
	"PH": "Philippines",
	"PL": "Poland",
	"PT": "Portugal",
	"RO": "Romania",
	"RU": "Russia",
	"SE": "Sweden",
	"SG": "Singapore",
	"SI": "Slovenia",
	"SK": "Slovakia",
	"TH": "Thailand",
	"TR": "Turkey",
	"TW": "Taiwan",
	"UA": "Ukraine",
	"US": "United States",
	"VN": "Vietnam",
	"ZA": "South Africa",
}

// RegionFromURNetworkHint extracts the explicit egress country encoded in
// URnetwork guest relay names/fragments (UR-STD-<CC>-<N> / UR-WG-<CC>-<N>),
// preventing shared US ingress endpoints from misclassifying non-US exits as US.
func RegionFromURNetworkHint(name, rawURI string) (RegionInfo, bool) {
	if iso := parseURNetworkCountryISO(name); iso != "" {
		return regionFromISO(iso), true
	}
	if frag := extractURIFragment(rawURI); frag != "" {
		if iso := parseURNetworkCountryISO(frag); iso != "" {
			return regionFromISO(iso), true
		}
	}
	return RegionInfo{}, false
}

func parseURNetworkCountryISO(label string) string {
	trimmed := strings.TrimSpace(label)
	matches := urNetworkNodePattern.FindStringSubmatch(trimmed)
	if len(matches) != 2 {
		return ""
	}
	iso := strings.ToUpper(matches[1])
	if iso == "XX" || iso == "ZZ" {
		return ""
	}
	return iso
}

func regionFromISO(iso string) RegionInfo {
	upper := strings.ToUpper(strings.TrimSpace(iso))
	country := isoCountryNames[upper]
	if country == "" {
		country = upper
	}
	return RegionInfo{
		Code:    isoCodeToRegion(upper),
		Country: country,
		ISOCode: upper,
	}
}

func extractURIFragment(rawURI string) string {
	idx := strings.LastIndex(rawURI, "#")
	if idx < 0 || idx+1 >= len(rawURI) {
		return ""
	}
	frag := rawURI[idx+1:]
	if unescaped, err := url.PathUnescape(frag); err == nil {
		return unescaped
	}
	return frag
}

func extractVMessHost(uri string) string {
	trimmed := strings.TrimSpace(uri)
	payload := trimmed[len("vmess://"):]
	if idx := strings.Index(payload, "#"); idx != -1 {
		payload = payload[:idx]
	}
	if strings.Contains(payload, "@") {
		if parsed, err := url.Parse(trimmed); err == nil && parsed.Hostname() != "" {
			return parsed.Hostname()
		}
	}
	decoded, err := decodeBase64Flexible(payload)
	if err != nil {
		return ""
	}
	var doc struct {
		Add string `json:"add"`
	}
	if err := json.Unmarshal(decoded, &doc); err != nil {
		return ""
	}
	host := strings.TrimSpace(doc.Add)
	if strings.HasPrefix(host, "[") && strings.HasSuffix(host, "]") {
		host = host[1 : len(host)-1]
	}
	if h, _, splitErr := net.SplitHostPort(host); splitErr == nil && net.ParseIP(host) == nil {
		return h
	}
	return host
}

func decodeBase64Flexible(s string) ([]byte, error) {
	cleaned := strings.TrimSpace(s)
	for _, enc := range []*base64.Encoding{
		base64.StdEncoding,
		base64.RawStdEncoding,
		base64.URLEncoding,
		base64.RawURLEncoding,
	} {
		if b, err := enc.DecodeString(cleaned); err == nil {
			return b, nil
		}
	}
	return nil, base64.CorruptInputError(0)
}
