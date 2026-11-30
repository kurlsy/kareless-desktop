//go:build !windows

package main

import (
	"errors"
	"syscall"
	"time"
)

func waitForExit(pid int, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	for time.Now().Before(deadline) {
		err := syscall.Kill(pid, 0)
		if errors.Is(err, syscall.ESRCH) {
			return nil
		}
		if err != nil {
			return err
		}
		time.Sleep(250 * time.Millisecond)
	}
	return errors.New("Kareless has not exited; updater left installed app unchanged")
}
