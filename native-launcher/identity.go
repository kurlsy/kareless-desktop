package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"path/filepath"
	"regexp"
	"strings"
)

const payloadEnvironmentKey = "KARELESS_PAYLOAD_SHA256"
const officialLicenseOrigin = "https://kurlus.app"
const restoreOldSessionInstruction = "A different or unidentified location-control session is already running. Open it, choose Quit & restore GPS, and close the old session before starting this Kareless build."

var launcherVersionPattern = regexp.MustCompile(`^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$`)

type engineIdentity struct {
	product string
	version string
	payload string
	port    int
}

func embeddedPayloadIdentity(content []byte) string {
	digest := sha256.Sum256(content)
	return hex.EncodeToString(digest[:])
}

func validPayloadIdentity(value string) bool {
	if len(value) != 64 {
		return false
	}
	for _, character := range value {
		if !((character >= '0' && character <= '9') || (character >= 'a' && character <= 'f')) {
			return false
		}
	}
	return true
}

func payloadRuntimeRoot(localData, version, payloadHash string) (string, error) {
	if localData == "" || !launcherVersionPattern.MatchString(version) || !validPayloadIdentity(payloadHash) {
		return "", errors.New("valid local runtime location, version and embedded payload identity are required")
	}
	return filepath.Join(localData, "Kareless", "runtime", version, payloadHash), nil
}

func engineIdentityFromHealth(info map[string]any, port int) engineIdentity {
	product, _ := info["app"].(string)
	version, _ := info["version"].(string)
	payloadHash, _ := info["payloadSha256"].(string)
	return engineIdentity{product, version, payloadHash, port}
}

// Inspect every recognized controller before reusing one. An exact match on an
// early port must not hide an unidentified or different build on another port.
func reusableEngine(engines []engineIdentity, version, payloadHash string) (int, error) {
	matchingPort := 0
	for _, engine := range engines {
		if engine.product != "kareless" && engine.product != "pinshift-studio" {
			continue
		}
		if engine.product != "kareless" || engine.version != version ||
			!validPayloadIdentity(payloadHash) || !validPayloadIdentity(engine.payload) ||
			engine.payload != payloadHash || engine.port < 1 || engine.port > 65535 {
			return 0, errors.New(restoreOldSessionInstruction)
		}
		if matchingPort == 0 {
			matchingPort = engine.port
		}
	}
	return matchingPort, nil
}

func environmentWithPayloadIdentity(environment []string, payloadHash string) ([]string, error) {
	if !validPayloadIdentity(payloadHash) {
		return nil, errors.New("invalid embedded payload identity")
	}
	result := make([]string, 0, len(environment)+1)
	for _, entry := range environment {
		name, _, _ := strings.Cut(entry, "=")
		if !strings.EqualFold(name, payloadEnvironmentKey) {
			result = append(result, entry)
		}
	}
	return append(result, payloadEnvironmentKey+"="+payloadHash), nil
}

// Set the production contract once, replacing inherited case variants rather
// than relying on platform-specific handling of duplicate environment names.
func publicLaunchEnvironment(environment []string, payloadHash string) ([]string, error) {
	withIdentity, err := environmentWithPayloadIdentity(environment, payloadHash)
	if err != nil {
		return nil, err
	}
	result := make([]string, 0, len(withIdentity)+2)
	for _, entry := range withIdentity {
		name, _, _ := strings.Cut(entry, "=")
		if strings.EqualFold(name, "KARELESS_PUBLIC_BUILD") || strings.EqualFold(name, "KARELESS_LICENSE_URL") {
			continue
		}
		result = append(result, entry)
	}
	return append(result, "KARELESS_PUBLIC_BUILD=true", "KARELESS_LICENSE_URL="+officialLicenseOrigin), nil
}
