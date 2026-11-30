package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
)

const maxEmbeddedPayloadBytes int64 = 500 * 1024 * 1024

var payloadRequiredFiles = []string{
	"launcher.pyw", "app.py", "device.py", "keeper.py",
	"assets/index.html", "assets/app.js", "assets/style.css",
	"pathfinder.py", "copilot.py",
}

func payloadDigest(data []byte) string {
	digest := sha256.Sum256(data)
	return hex.EncodeToString(digest[:])
}

// rejectLinkedAncestors checks existing components before creating or reusing
// the per-payload runtime. A local stale symlink must not redirect extraction
// outside the reviewed LocalAppData runtime tree.
func rejectLinkedAncestors(target string) error {
	current := filepath.Clean(target)
	for {
		info, err := os.Lstat(current)
		if err == nil {
			if info.Mode()&os.ModeSymlink != 0 {
				return errors.New("payload runtime contains a linked path component")
			}
		} else if !errors.Is(err, os.ErrNotExist) {
			return err
		}
		parent := filepath.Dir(current)
		if parent == current {
			return nil
		}
		current = parent
	}
}

func ensurePayloadDirectory(root, target string) error {
	if !containedPayloadPath(root, target) {
		return errors.New("payload path escapes runtime root")
	}
	if err := rejectLinkedAncestors(target); err != nil {
		return err
	}
	if err := os.MkdirAll(target, 0700); err != nil {
		return err
	}
	current := filepath.Clean(target)
	root = filepath.Clean(root)
	for {
		info, err := os.Lstat(current)
		if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
			return errors.New("payload runtime directory is missing or unsafe")
		}
		if current == root {
			return nil
		}
		parent := filepath.Dir(current)
		if parent == current || !containedPayloadPath(root, parent) {
			return errors.New("payload directory escaped runtime root")
		}
		current = parent
	}
}

func containedPayloadPath(root, target string) bool {
	relative, err := filepath.Rel(filepath.Clean(root), filepath.Clean(target))
	return err == nil && relative != ".." && !filepath.IsAbs(relative) &&
		!strings.HasPrefix(relative, ".."+string(os.PathSeparator))
}

func safePayloadRegular(root, target string) bool {
	if !containedPayloadPath(root, target) || rejectLinkedAncestors(target) != nil {
		return false
	}
	info, err := os.Lstat(target)
	return err == nil && info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0
}

func removeReplaceablePayloadFile(root, target string) error {
	info, err := os.Lstat(target)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !containedPayloadPath(root, target) || info.Mode()&os.ModeSymlink != 0 ||
		!info.Mode().IsRegular() {
		return errors.New("payload destination is not a replaceable regular file")
	}
	return os.Remove(target)
}

func installPayloadFile(root, target string, source io.Reader, expected int64) error {
	if err := ensurePayloadDirectory(root, filepath.Dir(target)); err != nil {
		return err
	}
	temporary := target + ".new"
	if err := removeReplaceablePayloadFile(root, temporary); err != nil {
		return err
	}
	out, err := os.OpenFile(temporary, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	written, copyErr := io.Copy(out, io.LimitReader(source, expected+1))
	closeErr := out.Close()
	if copyErr != nil {
		_ = os.Remove(temporary)
		return copyErr
	}
	if closeErr != nil {
		_ = os.Remove(temporary)
		return closeErr
	}
	if written != expected {
		_ = os.Remove(temporary)
		return errors.New("embedded payload file length changed during extraction")
	}
	if err := removeReplaceablePayloadFile(root, target); err != nil {
		_ = os.Remove(temporary)
		return err
	}
	if err := os.Rename(temporary, target); err != nil {
		_ = os.Remove(temporary)
		return err
	}
	return nil
}

func extractPayloadArchive(root string, data []byte) error {
	if int64(len(data)) <= 0 || int64(len(data)) > maxEmbeddedPayloadBytes {
		return errors.New("embedded payload size is invalid")
	}
	if err := rejectLinkedAncestors(root); err != nil {
		return err
	}
	if err := ensurePayloadDirectory(root, root); err != nil {
		return err
	}
	currentHash := payloadDigest(data)
	marker := filepath.Join(root, "payload.sha256")
	if safePayloadRegular(root, marker) {
		recorded, err := os.ReadFile(marker)
		if err == nil && strings.TrimSpace(string(recorded)) == currentHash {
			complete := true
			for _, name := range payloadRequiredFiles {
				if !safePayloadRegular(root, filepath.Join(root, filepath.FromSlash(name))) {
					complete = false
					break
				}
			}
			if complete {
				return nil
			}
		}
	}

	reader, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		return err
	}
	if len(reader.File) == 0 || len(reader.File) > 10000 {
		return errors.New("embedded payload entry count is invalid")
	}
	seen := map[string]bool{}
	expanded := int64(0)
	for _, entry := range reader.File {
		name := entry.Name
		if name == "" || strings.ContainsAny(name, "\\\x00") {
			return errors.New("unsafe file in embedded app archive")
		}
		clean := filepath.Clean(filepath.FromSlash(name))
		if filepath.IsAbs(clean) || clean == "." || clean == ".." ||
			strings.HasPrefix(clean, ".."+string(os.PathSeparator)) {
			return errors.New("unsafe file in embedded app archive")
		}
		identity := strings.ToLower(filepath.ToSlash(clean))
		if seen[identity] {
			return errors.New("duplicate file in embedded app archive")
		}
		seen[identity] = true
		expanded += int64(entry.UncompressedSize64)
		if expanded > maxEmbeddedPayloadBytes {
			return errors.New("embedded payload expands beyond safety limit")
		}
		mode := entry.Mode()
		if entry.FileInfo().IsDir() {
			if err := ensurePayloadDirectory(root, filepath.Join(root, clean)); err != nil {
				return err
			}
			continue
		}
		if mode&os.ModeSymlink != 0 || !mode.IsRegular() {
			return errors.New("embedded payload contains a linked or special entry")
		}
		target := filepath.Join(root, clean)
		content, err := entry.Open()
		if err != nil {
			return err
		}
		err = installPayloadFile(root, target, content, int64(entry.UncompressedSize64))
		content.Close()
		if err != nil {
			return err
		}
	}
	for _, name := range payloadRequiredFiles {
		if !safePayloadRegular(root, filepath.Join(root, filepath.FromSlash(name))) {
			return errors.New("embedded payload is missing a required regular file")
		}
	}
	return installPayloadFile(root, marker, strings.NewReader(currentHash), int64(len(currentHash)))
}
