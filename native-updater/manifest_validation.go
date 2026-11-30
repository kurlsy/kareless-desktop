package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"strconv"
	"time"
	"unicode/utf16"
	"unicode/utf8"
)

var releaseTimestamp = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$`)

// Match the website's small signed-JSON contract before decoding Go structs.
// JSON objects with repeated field names must not mean different things to
// different clients. Numbers must have canonical unsigned integer spelling.
func decodeReleaseObject(raw []byte, target any, fields ...string) error {
	if len(raw) == 0 || len(raw) > 65536 || !utf8.Valid(raw) {
		return errors.New("invalid release JSON size or encoding")
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var readValue func(int) error
	readValue = func(depth int) error {
		if depth > 16 {
			return errors.New("release JSON nesting exceeds limit")
		}
		token, err := decoder.Token()
		if err != nil {
			return err
		}
		switch value := token.(type) {
		case json.Delim:
			switch value {
			case '{':
				seen := make(map[string]bool)
				for decoder.More() {
					keyToken, err := decoder.Token()
					if err != nil {
						return err
					}
					key, ok := keyToken.(string)
					if !ok || seen[key] {
						return errors.New("repeated release JSON field")
					}
					seen[key] = true
					if err := readValue(depth + 1); err != nil {
						return err
					}
				}
				closing, err := decoder.Token()
				if err != nil || closing != json.Delim('}') {
					return errors.New("invalid release JSON object")
				}
			case '[':
				for decoder.More() {
					if err := readValue(depth + 1); err != nil {
						return err
					}
				}
				closing, err := decoder.Token()
				if err != nil || closing != json.Delim(']') {
					return errors.New("invalid release JSON array")
				}
			default:
				return errors.New("invalid release JSON delimiter")
			}
		case json.Number:
			text := string(value)
			for _, c := range text {
				if c < '0' || c > '9' {
					return errors.New("release JSON number must be an unsigned integer")
				}
			}
			number, err := strconv.ParseUint(text, 10, 64)
			if err != nil || number > 9007199254740991 {
				return errors.New("release JSON integer exceeds safe range")
			}
		}
		return nil
	}
	if err := readValue(0); err != nil {
		return err
	}
	if _, err := decoder.Token(); err != io.EOF {
		return errors.New("trailing release JSON data")
	}
	var object map[string]json.RawMessage
	if err := json.Unmarshal(raw, &object); err != nil {
		return err
	}
	if len(object) != len(fields) {
		return errors.New("unexpected release JSON fields")
	}
	for _, field := range fields {
		value, ok := object[field]
		if !ok || bytes.Equal(bytes.TrimSpace(value), []byte("null")) {
			return errors.New("missing release JSON field")
		}
	}
	if _, isRelease := target.(*Release); isRelease {
		// encoding/json matches struct fields case-insensitively, including
		// nested fields. Require the same exact artifact keys as the website
		// and Python publisher before any Artifact struct is decoded.
		var artifacts map[string]json.RawMessage
		if err := json.Unmarshal(object["artifacts"], &artifacts); err != nil {
			return err
		}
		for _, rawArtifact := range artifacts {
			var artifact Artifact
			if err := decodeReleaseObject(rawArtifact, &artifact, "url", "sha256", "size", "format"); err != nil {
				return err
			}
		}
	}
	strict := json.NewDecoder(bytes.NewReader(raw))
	strict.DisallowUnknownFields()
	return strict.Decode(target)
}

func validateStableRelease(release *Release) error {
	if release.Schema != 1 || release.Product != "Kareless" || release.Channel != "stable" || !validVersion(release.Version) {
		return errors.New("invalid stable release identity")
	}
	published, err := time.Parse(time.RFC3339Nano, release.PublishedAt)
	if err != nil || published.Year() < 1 || !releaseTimestamp.MatchString(release.PublishedAt) {
		return errors.New("invalid release publication timestamp")
	}
	if len(utf16.Encode([]rune(release.Notes))) > 5000 || len(release.Artifacts) == 0 || len(release.Artifacts) > 3 {
		return errors.New("invalid release notes or artifact count")
	}
	for platform, artifact := range release.Artifacts {
		if platform != "windows-x64" && platform != "macos-x64" && platform != "macos-arm64" {
			return errors.New("unsupported release platform")
		}
		expectedURL := "https://kurlus.app/releases/Kareless-" + platform + "-" + release.Version + ".zip"
		digest, err := hex.DecodeString(artifact.SHA256)
		if artifact.URL != expectedURL || err != nil || len(digest) != sha256.Size || hex.EncodeToString(digest) != artifact.SHA256 || artifact.Size <= 0 || artifact.Size > maxZipBytes || artifact.Format != "kareless-app-zip-v1" {
			return errors.New("invalid stable release artifact")
		}
	}
	return nil
}
