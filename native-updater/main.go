// Kareless cross-platform native updater. Standalone Go binary, executed outside
// the running app installation after the desktop engine finishes GPS restoration.
// It independently checks the pinned publisher signature and download hash.
package main

import (
	"archive/zip"
	"crypto/ed25519"
	"crypto/sha256"
	"context"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"path"
	"unicode/utf8"
	"runtime"
	"strconv"
	"sync"
	"strings"
	"time"
)

var publisherPublicKey = "785c87c881b1399da06cde0c1399e2b96f58056873623e95724fff2c7daee3fc" // pinned public publisher key
// Containment only: future reviewed pins may change, but this exposed key must
// never authorize another update. Local recovery does not depend on this key.
const revokedPublisherPublicKey = "b87f5f79ade4c306906282f0aed799c99445c026331fc766210a7ce8cfd0eb14"
const maxZipBytes int64 = 1500000000
const maxExpandedBytes int64 = 3000000000

type Envelope struct {
	Payload   string `json:"payload"`
	Signature string `json:"signature"`
}
type Artifact struct {
	URL    string `json:"url"`
	SHA256 string `json:"sha256"`
	Size   int64  `json:"size"`
	Format string `json:"format"`
}
type Release struct {
	Schema    int                 `json:"schema"`
	Product   string              `json:"product"`
	Channel   string              `json:"channel"`
	Version   string              `json:"version"`
	PublishedAt string            `json:"publishedAt"`
	Notes     string              `json:"notes"`
	Artifacts map[string]Artifact `json:"artifacts"`
}
type Marker struct {
	Product  string `json:"product"`
	Version  string `json:"version"`
	Platform string `json:"platform"`
}

func verifySignedManifest(path string) (*Release, error) {
	pk, err := hex.DecodeString(publisherPublicKey)
	if err != nil || len(pk) != ed25519.PublicKeySize {
		return nil, errors.New("invalid embedded publisher key")
	}
	if hex.EncodeToString(pk) == revokedPublisherPublicKey {
		return nil, errors.New("publisher trust root was revoked; signed updates are unavailable until key rotation")
	}
	manifestFile, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer manifestFile.Close()
	body, err := io.ReadAll(io.LimitReader(manifestFile, 65537))
	if err != nil {
		return nil, err
	}
	if len(body) > 65536 {
		return nil, errors.New("signed manifest too large")
	}
	var env Envelope
	if err := decodeReleaseObject(body, &env, "payload", "signature"); err != nil {
		return nil, err
	}
	payload, err := base64.StdEncoding.Strict().DecodeString(env.Payload)
	if err != nil || base64.StdEncoding.EncodeToString(payload) != env.Payload {
		return nil, errors.New("invalid release payload encoding")
	}
	sig, err := base64.StdEncoding.Strict().DecodeString(env.Signature)
	if err != nil || base64.StdEncoding.EncodeToString(sig) != env.Signature {
		return nil, errors.New("invalid release signature encoding")
	}
	if !ed25519.Verify(ed25519.PublicKey(pk), payload, sig) {
		return nil, errors.New("publisher signature verification failed")
	}
	var release Release
	if err := decodeReleaseObject(payload, &release, "schema", "product", "channel", "version", "publishedAt", "notes", "artifacts"); err != nil {
		return nil, err
	}
	if err := validateStableRelease(&release); err != nil {
		return nil, err
	}
	return &release, nil
}
func validVersion(v string) bool {
	parts := strings.Split(v, ".")
	if len(parts) != 3 {
		return false
	}
	for _, p := range parts {
		if len(p) == 0 || len(p) > 6 || (len(p) > 1 && p[0] == '0') {
			return false
		}
		for _, c := range p {
			if c < '0' || c > '9' {
				return false
			}
		}
	}
	return true
}
func versionGreater(a, b string) bool {
	pa, pb := strings.Split(a, "."), strings.Split(b, ".")
	for i := 0; i < 3; i++ {
		aa, _ := strconv.Atoi(pa[i])
		bb, _ := strconv.Atoi(pb[i])
		if aa != bb {
			return aa > bb
		}
	}
	return false
}
func checksum(path string) (string, int64, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", 0, err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, maxZipBytes+1))
	if err != nil {
		return "", 0, err
	}
	return hex.EncodeToString(h.Sum(nil)), n, nil
}
func contained(root, p string) bool {
	rel, err := filepath.Rel(root, p)
	if err != nil {
		return false
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(os.PathSeparator)) && !filepath.IsAbs(rel)
}
func markerPath(platform string) string {
	if platform == "windows-x64" {
		return "Kareless/release.json"
	}
	return "Kareless.app/Contents/Resources/release.json"
}
func exePath(platform string) string {
	if platform == "windows-x64" {
		return "Kareless/Kareless.exe"
	}
	return "Kareless.app/Contents/MacOS/Kareless"
}
func archiveRoot(platform string) string {
	if platform == "windows-x64" {
		return "Kareless"
	}
	return "Kareless.app"
}
// checkSafeMacLinks applies POSIX path-component resolution, including any
// intermediate symlink, before approving an archive for installation.
func checkSafeMacLinks(found map[string]*zip.File, links map[string]string, archiveRoot string) error {
	for name := range links {
		for other := range found {
			if strings.HasPrefix(other, name+"/") {
				return errors.New("archive contains files nested under symlink")
			}
		}
	}
	for name, target := range links {
		parts := strings.Split(path.Dir(name), "/")
		pending := strings.Split(target, "/")
		followed := map[string]bool{name: true}
		for len(pending) > 0 {
			part := pending[0]
			pending = pending[1:]
			switch part {
			case "", ".":
				continue
			case "..":
				if len(parts) <= 1 {
					return errors.New("macOS symlink escapes application bundle")
				}
				parts = parts[:len(parts)-1]
			default:
				parts = append(parts, part)
				current := strings.Join(parts, "/")
				if next, ok := links[current]; ok {
					if followed[current] || len(followed) >= 40 {
						return errors.New("macOS symlink loop")
					}
					followed[current] = true
					parts = parts[:len(parts)-1]
					pending = append(strings.Split(next, "/"), pending...)
				}
			}
		}
		resolved := strings.Join(parts, "/")
		if resolved == archiveRoot || strings.HasPrefix(name, resolved+"/") {
			return errors.New("macOS symlink target recursively points to parent")
		}
		if _, exists := found[resolved]; !exists {
			present := false
			for other := range found {
				if strings.HasPrefix(other, resolved+"/") {
					present = true
					break
				}
			}
			if !present {
				return errors.New("macOS symlink target not in archive")
			}
		}
	}
	return nil
}

func verifyZip(path, version, platform string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	if st.Size() > maxZipBytes {
		return errors.New("archive exceeds safety limit")
	}
	r, err := zip.NewReader(f, st.Size())
	if err != nil {
		return err
	}
	return verifyZipReader(r, version, platform)
}

func verifyZipReader(r *zip.Reader, version, platform string) error {
	if len(r.File) > 50000 {
		return errors.New("too many archive entries")
	}
	found := map[string]*zip.File{}
	total := int64(0)
	for _, entry := range r.File {
		name := entry.Name
		if len(name) > 400 || strings.Contains(name, "\\") || strings.Contains(name, "\x00") || !strings.HasPrefix(name, archiveRoot(platform)+"/") {
			return errors.New("invalid archive path")
		}
		for _, part := range strings.Split(strings.TrimSuffix(name, "/"), "/") {
			if part == "" || part == "." || part == ".." {
				return errors.New("unsafe archive path component")
			}
		}
		if _, exists := found[name]; exists {
			return errors.New("duplicate archive path")
		}
		found[name] = entry
		total += int64(entry.UncompressedSize64)
		if total > maxExpandedBytes {
			return errors.New("archive decompression limit exceeded")
		}
		if platform == "windows-x64" && entry.Mode()&os.ModeSymlink != 0 {
			return errors.New("Windows symlink rejected")
		}
	}
	marker := found[markerPath(platform)]
	executable := found[exePath(platform)]
	if marker == nil || executable == nil {
		return errors.New("archive missing release marker or executable")
	}
	if marker.Mode()&os.ModeSymlink != 0 || executable.Mode()&os.ModeSymlink != 0 || marker.FileInfo().IsDir() || executable.FileInfo().IsDir() {
		return errors.New("release marker and executable must be regular files")
	}
	if platform != "windows-x64" && executable.Mode().Perm()&0111 == 0 {
		return errors.New("macOS executable is not marked executable")
	}
	if marker.UncompressedSize64 > 1024 {
		return errors.New("oversized release marker")
	}
	rc, err := marker.Open()
	if err != nil {
		return err
	}
	markBytes, readErr := io.ReadAll(io.LimitReader(rc, 1025))
	rc.Close()
	if readErr != nil {
		return readErr
	}
	var mk Marker
	if err := json.Unmarshal(markBytes, &mk); err != nil {
		return err
	}
	if mk.Product != "Kareless" || mk.Version != version || mk.Platform != platform {
		return errors.New("artifact is not signed target version and platform")
	}
	// Native ZIP verifier must apply the same safe-link contract as Python.
	// Real macOS frameworks commonly use Versions/Current -> A.
	links := map[string]string{}
	for _, entry := range r.File {
		if entry.Mode()&os.ModeSymlink == 0 {
			continue
		}
		if platform == "windows-x64" || entry.UncompressedSize64 == 0 || entry.UncompressedSize64 > 1024 || strings.HasSuffix(entry.Name, "/") {
			return errors.New("unsupported or oversized archive symlink")
		}
		rc, err := entry.Open()
		if err != nil {
			return err
		}
		bytes, readErr := io.ReadAll(io.LimitReader(rc, 1025))
		rc.Close()
		if readErr != nil {
			return readErr
		}
		if !utf8.Valid(bytes) {
			return errors.New("invalid macOS symlink encoding")
		}
		target := string(bytes)
		if target == "" || strings.HasPrefix(target, "/") || strings.Contains(target, "\\") {
			return errors.New("unsafe macOS symlink path")
		}
		for _, c := range target {
			if c < 32 || c == 127 {
				return errors.New("unsafe macOS symlink control character")
			}
		}
		links[entry.Name] = target
	}
	if err := checkSafeMacLinks(found, links, archiveRoot(platform)); err != nil {
		return err
	}
	return nil
}
func unpack(path, dest, platform string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return err
	}
	r, err := zip.NewReader(f, st.Size())
	if err != nil {
		return err
	}
	return unpackReader(r, dest, platform)
}

func unpackReader(r *zip.Reader, dest, platform string) error {
	links := []*zip.File{}
	for _, entry := range r.File {
		clean := filepath.FromSlash(entry.Name)
		target := filepath.Join(dest, clean)
		if !contained(dest, target) {
			return errors.New("unsafe extraction target")
		}
		if entry.Mode()&os.ModeSymlink != 0 {
			links = append(links, entry)
			continue
		}
		if entry.FileInfo().IsDir() {
			if err := os.MkdirAll(target, 0755); err != nil {
				return err
			}
			continue
		}
		if err := os.MkdirAll(filepath.Dir(target), 0755); err != nil {
			return err
		}
		src, err := entry.Open()
		if err != nil {
			return err
		}
		mode := entry.Mode().Perm()
		if mode == 0 {
			mode = 0644
		}
		dst, err := os.OpenFile(target, os.O_CREATE|os.O_EXCL|os.O_WRONLY, mode)
		if err != nil {
			src.Close()
			return err
		}
		n, copyErr := io.Copy(dst, io.LimitReader(src, int64(entry.UncompressedSize64)+1))
		closeErr := dst.Close()
		src.Close()
		if copyErr != nil {
			return copyErr
		}
		if closeErr != nil {
			return closeErr
		}
		if n != int64(entry.UncompressedSize64) {
			return errors.New("corrupt archive file length")
		}
		if err := os.Chmod(target, mode); err != nil {
			return err
		}
	}
	for _, entry := range links {
		destLink := filepath.Join(dest, filepath.FromSlash(entry.Name))
		src, err := entry.Open()
		if err != nil {
			return err
		}
		content, err := io.ReadAll(io.LimitReader(src, 1025))
		src.Close()
		if err != nil {
			return err
		}
		if err := os.Symlink(string(content), destLink); err != nil {
			return err
		}
	}
	return nil
}
func approvedInstall(path, platform string) bool {
	path = filepath.Clean(path)
	home, _ := os.UserHomeDir()
	if platform == "windows-x64" {
		local := os.Getenv("LOCALAPPDATA")
		if local == "" {
			return false
		}
		expected := filepath.Join(local, "Programs", "Kareless")
		return strings.EqualFold(path, expected)
	}
	return path == filepath.Join(home, "Applications", "Kareless.app")
}
func logLine(message string) {
	home, _ := os.UserHomeDir()
	logdir := filepath.Join(home, ".kareless", "logs")
	_ = os.MkdirAll(logdir, 0700)
	f, err := os.OpenFile(filepath.Join(logdir, "updater.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0600)
	if err != nil {
		return
	}
	defer f.Close()
	fmt.Fprintln(f, time.Now().UTC().Format(time.RFC3339), message)
}
const maxSelfCheckOutput = 64 * 1024

// Bounded diagnostic capture; even a buggy binary writing gigabytes cannot
// exhaust updater memory while we wait for its self-check. Stdout and stderr
// can be copied concurrently by os/exec, so the collector is synchronized.
type boundedSelfCheckOutput struct {
	mu       sync.Mutex
	data     []byte
	overflow bool
}

func (b *boundedSelfCheckOutput) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	remaining := maxSelfCheckOutput - len(b.data)
	if remaining > 0 {
		take := len(p)
		if take > remaining {
			take = remaining
		}
		b.data = append(b.data, p[:take]...)
	}
	if len(p) > remaining {
		b.overflow = true
	}
	return len(p), nil
}

func (b *boundedSelfCheckOutput) snapshot() (string, bool) {
	b.mu.Lock()
	defer b.mu.Unlock()
	length := min(len(b.data), 500)
	return string(b.data[:length]), b.overflow
}

func healthCheck(install, platform string) error {
	return healthCheckWithTimeout(install, platform, 30*time.Second)
}

func healthCheckWithTimeout(install, platform string, limit time.Duration) error {
	if limit <= 0 {
		return errors.New("bundled self-check must have a positive timeout")
	}
	bin := filepath.Join(install, "Kareless.exe")
	if platform != "windows-x64" {
		bin = filepath.Join(install, "Contents", "MacOS", "Kareless")
	}
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "--self-check")
	cmd.WaitDelay = 2*time.Second // Avoid hanging on inherited child pipes.
	cmd.Env = append(os.Environ(), "KARELESS_DEMO=1")
	out := &boundedSelfCheckOutput{}
	cmd.Stdout = out
	cmd.Stderr = out
	err := cmd.Run()
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return errors.New("bundled self-check timed out; updater must restore the previous installation")
	}
	diagnostic, exceeded := out.snapshot()
	if exceeded {
		return errors.New("bundled self-check produced excessive output; updater must restore the previous installation")
	}
	if err != nil {
		return fmt.Errorf("bundled self-check failed: %s", diagnostic)
	}
	return nil
}
func apply(manifest, archive, install, platform string, waitPID int, restart bool) error {
	// The normal installer must be given the desktop engine PID it was
	// handed off from. Windows otherwise treats PID=0 as invalid/no process
	// and would allow a binary swap without checking an active app.
	// Manual --recover-only has a separate explicit confirmation gate.
	if waitPID <= 0 || waitPID > 2147483647 {
		return errors.New("native installation requires a valid previous desktop process PID")
	}
	if platform != "windows-x64" && platform != "macos-x64" && platform != "macos-arm64" {
		return errors.New("unsupported platform")
	}
	if runtime.GOOS == "windows" && platform != "windows-x64" {
		return errors.New("incorrect operating system")
	}
	if runtime.GOOS == "darwin" && platform == "windows-x64" {
		return errors.New("incorrect operating system")
	}
	if !approvedInstall(install, platform) {
		return errors.New("updater may only replace a per-user Kareless installation")
	}
	release, err := verifySignedManifest(manifest)
	if err != nil { return err }
	item, ok := release.Artifacts[platform]
	if !ok || item.Format != "kareless-app-zip-v1" || item.Size <= 0 || item.Size > maxZipBytes {
		return errors.New("invalid platform artifact")
	}
	// Retain one private, verified byte snapshot through the process wait and
	// extraction. The public download pathname is never reopened for install.
	verified, err := snapshotVerifiedArchive(archive, item, release.Version, platform)
	if err != nil {
		return err
	}
	defer verified.Close()
	// Native install and recovery are serialized across OS processes.
	unlock, err := acquireUpdaterLock(install)
	if err != nil {
		return err
	}
	defer unlock()
	// No GPS device state is migrated or modified. The desktop controller must
	// restore and terminate before this standalone process changes binaries.
	if err := waitForExit(waitPID, 60*time.Second); err != nil {
		return err
	}
	// Never switch binaries until the old app process has exited. A previous
	// updater could have crashed in the rename window; repair that first and
	// abort this upgrade so the restored old version can start normally.
	if recovered, err := recoverInterruptedInstall(install, platform); err != nil {
		return err
	} else if recovered {
		return errors.New("earlier interrupted update restored previous version; relaunch Kareless before attempting another update")
	}
	installed, err := inspectAppDir(install, platform)
	if err != nil {
		return fmt.Errorf("current installed app missing or unsafe: %w", err)
	}
	if !versionGreater(release.Version, installed.Version) {
		return errors.New("update version must exceed installed version")
	}
	stage := install + fmt.Sprintf(".stage-%d", os.Getpid())
	if err := os.Mkdir(stage, 0700); err != nil {
		// A pre-existing or attacker-created sibling directory must never be
		// cleaned up by this run. We own the staging folder only after Mkdir.
		return err
	}
	defer os.RemoveAll(stage)
	if err := unpackReader(verified.reader, stage, platform); err != nil {
		return err
	}
	newApp := filepath.Join(stage, archiveRoot(platform))
	if platform != "windows-x64" {
		cmd := exec.Command(macSystemCommand("codesign"), "--verify", "--deep", "--strict", newApp)
		if out, err := cmd.CombinedOutput(); err != nil {
			return fmt.Errorf("macOS code signature verification failed: %s", string(out))
		}
	}
	if err := healthCheck(newApp, platform); err != nil {
		return err
	}
	backup, err := activateWithRollback(newApp, install, platform, installed.Version, healthCheck)
	if err != nil {
		return err
	}
	logLine("Update succeeded to v" + release.Version + "; previous installation saved at " + backup)
	if restart {
		var cmd *exec.Cmd
		if platform == "windows-x64" {
			cmd = exec.Command(filepath.Join(install, "Kareless.exe"))
		} else {
			cmd = exec.Command(macSystemCommand("open"), "-a", install)
		}
		if err := cmd.Start(); err != nil {
			logLine("Restart failed: " + err.Error())
		} else {
			_ = cmd.Process.Release()
		}
	}
	return nil
}
// Resolve OS tools from the macOS system directory. The Linux
// integration harness supplies stand-ins for the simulated Mac bundle.
func macSystemCommand(name string) string {
	if runtime.GOOS == "darwin" {
		return filepath.Join("/usr/bin", name)
	}
	return name
}

func main() {
	manifest := flag.String("manifest", "", "Signed manifest path")
	archive := flag.String("archive", "", "Verified release zip")
	install := flag.String("install", "", "Per-user Kareless install path")
	platform := flag.String("platform", "", "Update target platform")
	pid := flag.Int("wait-pid", 0, "Existing Kareless engine PID")
	restart := flag.Bool("restart", false, "Relaunch after successful installation")
	verifyOnly := flag.Bool("verify-only", false, "Validate signed manifest and archive without installing")
	recoverOnly := flag.Bool("recover-only", false, "Restore previous version from interrupted updater checkpoint")
	confirmStopped := flag.Bool("confirm-stopped", false, "Operator confirms Kareless is closed for manual recovery")
	flag.Parse()
	if *recoverOnly {
		// Manual repair and signed installation are mutually exclusive. A
		// recovery-only invocation must never also schedule a new upgrade.
		if *verifyOnly || *restart || *manifest != "" || *archive != "" || *pid < 0 {
			fmt.Fprintln(os.Stderr, "Manual recovery cannot be combined with installation or verification flags")
			os.Exit(2)
		}
		if *install == "" || *platform == "" || !*confirmStopped || !approvedInstall(*install, *platform) ||
			(*platform != "windows-x64" && *platform != "macos-x64" && *platform != "macos-arm64") ||
			(runtime.GOOS == "windows" && *platform != "windows-x64") ||
			(runtime.GOOS == "darwin" && *platform == "windows-x64") {
			fmt.Fprintln(os.Stderr, "Recovery requires approved per-user path, platform and explicit --confirm-stopped")
			os.Exit(2)
		}
		// The recovery lock must also cover the process exit wait.
		// Otherwise a normal updater can rename the app before manual
		// recovery has acquired its lock.
		unlock, err := acquireUpdaterLock(*install)
		if err != nil {
			fmt.Fprintln(os.Stderr, "Updater recovery lock unavailable:", err)
			os.Exit(1)
		}
		defer unlock()
		if *pid > 0 {
			if err := waitForExit(*pid, 60*time.Second); err != nil {
				fmt.Fprintln(os.Stderr, "App is not confirmed closed:", err)
				os.Exit(1)
			}
		}
		recovered, err := recoverInterruptedInstall(*install, *platform)
		if err != nil {
			fmt.Fprintln(os.Stderr, "Manual restore failed:", err)
			os.Exit(1)
		}
		if !recovered {
			fmt.Fprintln(os.Stderr, "No interrupted update checkpoint was present; nothing was changed")
			os.Exit(1)
		}
		fmt.Println("Previous Kareless version restored; verify the app before installing another update")
		return
	}
	if *manifest == "" || *archive == "" || *platform == "" {
		fmt.Fprintln(os.Stderr, "Manifest, archive, platform required")
		os.Exit(2)
	}
	if *verifyOnly {
		rel, err := verifySignedManifest(*manifest)
		if err == nil {
			a, ok := rel.Artifacts[*platform]
			if !ok {
				err = errors.New("target not in signed manifest")
			} else {
				var verified *verifiedArchive
				verified, err = snapshotVerifiedArchive(*archive, a, rel.Version, *platform)
				if verified != nil {
					verified.Close()
				}
			}
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, "Verification failed:", err)
			os.Exit(1)
		}
		fmt.Println("Publisher signature, checksum and archive structure verified")
		return
	}
	if *install == "" || *pid <= 0 {
		fmt.Fprintln(os.Stderr, "Install path and running app PID required")
		os.Exit(2)
	}
	if err := apply(*manifest, *archive, *install, *platform, *pid, *restart); err != nil {
		logLine("Update rejected/failed: " + err.Error())
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
