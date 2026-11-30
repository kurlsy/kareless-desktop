// Kareless updater filesystem transaction recovery.
//
// A reserved sibling checkpoint retains the last working installation
// between renaming it out of the install path and committing the replacement.
// If the updater crashes in that interval, a later invocation can restore
// the previous version without trusting a user-provided backup path.
// This is process-interruption recovery, not a guarantee against disk/power
// loss or replacement of OS code-signature verification.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"syscall"
	"time"
)

// Windows may briefly retain an executable or scanner handle after a failed
// self-check exits. Keep the checkpoint intact while retrying only the common
// sharing/access errors; reject a destination already present at each check.
func quarantineApp(source, destination string) error {
	deadline := time.Now().Add(2 * time.Second)
	for {
		if err := requireAbsent(destination); err != nil {
			return err
		}
		err := os.Rename(source, destination)
		if err == nil {
			return nil
		}
		if runtime.GOOS != "windows" || !(errors.Is(err, syscall.Errno(5)) || errors.Is(err, syscall.Errno(32)) || errors.Is(err, syscall.Errno(33))) || time.Now().After(deadline) {
			return err
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func rollbackCheckpoint(install string) string {
	return install + ".rollback-pending"
}

func requireAbsent(path string) error {
	_, err := os.Lstat(path)
	if err == nil {
		return fmt.Errorf("updater reserved path already exists: %s", filepath.Base(path))
	}
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return fmt.Errorf("cannot inspect reserved updater path: %w", err)
}

func inspectAppDir(path, platform string) (Marker, error) {
	var marker Marker
	info, err := os.Lstat(path)
	if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
		return marker, errors.New("app folder missing or unsafe")
	}
	markerName := "release.json"
	executable := "Kareless.exe"
	if platform != "windows-x64" {
		markerName = filepath.Join("Contents", "Resources", "release.json")
		executable = filepath.Join("Contents", "MacOS", "Kareless")
		// A marker or executable can be an ordinary file beneath a malicious
		// *parent* symlink. Check every structural component with Lstat.
		for _, relative := range []string{
			"Contents", filepath.Join("Contents", "Resources"),
			filepath.Join("Contents", "MacOS"),
		} {
			folder, e := os.Lstat(filepath.Join(path, relative))
			if e != nil || !folder.IsDir() || folder.Mode()&os.ModeSymlink != 0 {
				return marker, errors.New("app bundle contains unsafe structural directory")
			}
		}
	}
	for _, relative := range []string{markerName, executable} {
		target := filepath.Join(path, relative)
		item, e := os.Lstat(target)
		if e != nil || !item.Mode().IsRegular() || item.Mode()&os.ModeSymlink != 0 {
			return marker, errors.New("app release marker or executable missing/unsafe")
		}
		if relative == executable && platform != "windows-x64" && item.Mode().Perm()&0111 == 0 {
			return marker, errors.New("macOS app executable is not marked executable")
		}
		if relative == markerName && item.Size() > 1024 {
			return marker, errors.New("app release marker oversized")
		}
	}
	body, err := os.ReadFile(filepath.Join(path, markerName))
	if err != nil || len(body) > 1024 {
		return marker, errors.New("app release marker missing or oversized")
	}
	if json.Unmarshal(body, &marker) != nil ||
		marker.Product != "Kareless" ||
		marker.Platform != platform ||
		!validVersion(marker.Version) {
		return marker, errors.New("app release marker identity invalid")
	}
	return marker, nil
}

func uniqueReservedPath(install, kind string) (string, error) {
	// Keep quarantine/backup next to the current per-user installation
	// so os.Rename stays on one filesystem. Never overwrite a prior backup.
	for i := 0; i < 16; i++ {
		candidate := fmt.Sprintf("%s.%s-%d-%d", install, kind,
			time.Now().UTC().UnixNano(), i)
		if err := requireAbsent(candidate); err == nil {
			return candidate, nil
		}
	}
	return "", errors.New("unable to reserve a unique updater backup path")
}

// recoverInterruptedInstall rolls back a previously interrupted file swap.
// A checkpoint is never discarded. If an updated app exists, it is moved
// to quarantine rather than deleted, before restoring the old installation.
// Returns true only when an interrupted transaction was actually recovered.
func recoverInterruptedInstall(install, platform string) (bool, error) {
	checkpoint := rollbackCheckpoint(install)
	_, err := os.Lstat(checkpoint)
	if errors.Is(err, os.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("cannot inspect previous updater transaction: %w", err)
	}
	if _, err := inspectAppDir(checkpoint, platform); err != nil {
		return false, fmt.Errorf("previous updater checkpoint is not a valid application: %w", err)
	}

	haveCurrent := false
	_, err = os.Lstat(install)
	if err == nil {
		// A crash may leave the new app incomplete or with an invalid marker.
		// Quarantine any ordinary app directory, not only a self-checkable one,
		// but never follow a substituted symlink or overwrite a non-directory.
		current, statErr := os.Lstat(install)
		if statErr != nil || !current.IsDir() || current.Mode()&os.ModeSymlink != 0 {
			return false, errors.New("existing app path is unsafe during rollback")
		}
		haveCurrent = true
	} else if !errors.Is(err, os.ErrNotExist) {
		return false, fmt.Errorf("cannot inspect current app during rollback: %w", err)
	}

	quarantined := ""
	if haveCurrent {
		quarantined, err = uniqueReservedPath(install, "failed-interrupted")
		if err != nil {
			return false, err
		}
		if err := quarantineApp(install, quarantined); err != nil {
			return false, fmt.Errorf("cannot quarantine interrupted updated app: %w", err)
		}
	}
	if err := os.Rename(checkpoint, install); err != nil {
		if quarantined != "" {
			if revertErr := os.Rename(quarantined, install); revertErr != nil {
				return false, fmt.Errorf("checkpoint restore failed (%v); current app is at %s and could not be replaced (%w)",
					err, quarantined, revertErr)
			}
		}
		return false, fmt.Errorf("cannot restore previous app from checkpoint: %w", err)
	}
	return true, nil
}

// activateWithRollback performs the destructive part of installation only
// after manifest, native-code-signature, archive, staged-binary and GPS gates.
// checkInstalled must run the actual *installed* executable self-check;
// a failing callback restores the previous install before returning.
func activateWithRollback(newApp, install, platform, installedVersion string,
	checkInstalled func(string, string) error) (string, error) {

	current, err := inspectAppDir(install, platform)
	if err != nil {
		return "", fmt.Errorf("existing app cannot be replaced: %w", err)
	}
	staged, err := inspectAppDir(newApp, platform)
	if err != nil {
		return "", fmt.Errorf("staged app cannot be activated: %w", err)
	}
	// Another updater may have completed its installation while this process
	// was checking/unpacking its download. Refuse a stale transaction instead
	// of overwriting a newer installed version with an older signed release.
	if current.Version != installedVersion {
		return "", fmt.Errorf("installed version changed since update was approved; retry after restarting Kareless")
	}
	if !versionGreater(staged.Version, current.Version) {
		return "", errors.New("staged release must be newer than the current installation")
	}
	checkpoint := rollbackCheckpoint(install)
	if err := requireAbsent(checkpoint); err != nil {
		return "", fmt.Errorf("unresolved prior updater checkpoint: %w", err)
	}
	backup, err := uniqueReservedPath(install, "backup-"+installedVersion)
	if err != nil {
		return "", err
	}
	if err := os.Rename(install, checkpoint); err != nil {
		return "", fmt.Errorf("could not checkpoint original app: %w", err)
	}
	if err := os.Rename(newApp, install); err != nil {
		if _, recoverErr := recoverInterruptedInstall(install, platform); recoverErr != nil {
			return "", fmt.Errorf("new app activation failed (%v), and previous app rollback failed: %w", err, recoverErr)
		}
		return "", fmt.Errorf("could not activate new app; previous version restored: %w", err)
	}
	if err := checkInstalled(install, platform); err != nil {
		if _, recoverErr := recoverInterruptedInstall(install, platform); recoverErr != nil {
			return "", fmt.Errorf("updated app failed self-check (%v), and previous app rollback failed: %w", err, recoverErr)
		}
		return "", fmt.Errorf("updated app failed health check; previous version restored: %w", err)
	}
	// A crash before this rename is conservative: a subsequent run finds
	// .rollback-pending and rolls back to the old version even if the new
	// executable had already passed its self-check.
	if err := os.Rename(checkpoint, backup); err != nil {
		if _, recoverErr := recoverInterruptedInstall(install, platform); recoverErr != nil {
			return "", fmt.Errorf("new app healthy but backup commit failed (%v); rollback failed: %w", err, recoverErr)
		}
		return "", fmt.Errorf("could not commit backup, previous app restored: %w", err)
	}
	return backup, nil
}
