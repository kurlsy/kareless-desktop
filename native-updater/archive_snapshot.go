package main

import (
	"archive/zip"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
)

// verifiedArchive owns the private bytes used by both validation and extraction.
// Nothing is executed here, and the caller's download remains untouched.
type verifiedArchive struct {
	file   *os.File
	reader *zip.Reader
	dir    string
}

func (archive *verifiedArchive) Close() {
	if archive.file != nil {
		_ = archive.file.Close()
		archive.file = nil
	}
	if archive.dir != "" {
		_ = os.RemoveAll(archive.dir)
		archive.dir = ""
	}
}

func snapshotVerifiedArchive(source string, item Artifact, version, platform string) (_ *verifiedArchive, err error) {
	if item.Format != "kareless-app-zip-v1" || item.Size <= 0 || item.Size > maxZipBytes {
		return nil, errors.New("invalid platform artifact")
	}
	digest, err := hex.DecodeString(item.SHA256)
	if err != nil || len(digest) != sha256.Size || hex.EncodeToString(digest) != item.SHA256 {
		return nil, errors.New("invalid artifact checksum")
	}
	input, err := os.Open(source)
	if err != nil {
		return nil, err
	}
	defer input.Close()
	info, err := input.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() != item.Size {
		return nil, errors.New("download size or file type differs from signed release")
	}
	dir, err := os.MkdirTemp("", "kareless-verified-update-")
	if err != nil {
		return nil, err
	}
	snapshot := &verifiedArchive{dir: dir}
	defer func() {
		if err != nil {
			snapshot.Close()
		}
	}()
	snapshot.file, err = os.OpenFile(filepath.Join(dir, "archive.zip"), os.O_CREATE|os.O_EXCL|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	hash := sha256.New()
	size, err := io.Copy(io.MultiWriter(snapshot.file, hash), io.LimitReader(input, item.Size+1))
	if err != nil {
		return nil, err
	}
	if size != item.Size || hex.EncodeToString(hash.Sum(nil)) != item.SHA256 {
		return nil, errors.New("download hash or size differs from signed release")
	}
	// Removing an open temporary file is supported on POSIX. On Windows the
	// private directory remains until Close; we still retain the same handle.
	_ = os.Remove(snapshot.file.Name())
	snapshot.reader, err = zip.NewReader(snapshot.file, size)
	if err != nil {
		return nil, err
	}
	if err = verifyZipReader(snapshot.reader, version, platform); err != nil {
		return nil, err
	}
	return snapshot, nil
}
