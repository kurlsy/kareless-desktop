//go:build linux || darwin

// Cross-process updater serialization on Unix. The OS automatically releases
// flock when an updater crashes. Keep the inode on disk after unlock: deleting
// a lock file would let two processes lock different inodes at the same path.
package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

func acquireUpdaterLock(install string) (func(), error) {
	lockPath := filepath.Clean(install) + ".updater.lock"
	fd, err := syscall.Open(lockPath, syscall.O_RDWR|syscall.O_CREAT|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, fmt.Errorf("cannot open trusted native updater lock: %w", err)
	}
	file := os.NewFile(uintptr(fd), lockPath)
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0022 != 0 {
		file.Close()
		return nil, errors.New("native updater lock path is not a protected regular file")
	}
	if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		file.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) || errors.Is(err, syscall.EAGAIN) {
			return nil, errors.New("another native updater or recovery process is already running")
		}
		return nil, fmt.Errorf("could not acquire native updater lock: %w", err)
	}
	return func() {
		_ = syscall.Flock(fd, syscall.LOCK_UN)
		_ = file.Close()
	}, nil
}
