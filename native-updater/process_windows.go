//go:build windows

package main

import (
	"errors"
	"syscall"
	"time"
)

var procOpenProcess = syscall.NewLazyDLL("kernel32.dll").NewProc("OpenProcess")
var procWaitForSingleObject = syscall.NewLazyDLL("kernel32.dll").NewProc("WaitForSingleObject")
var procCloseHandle = syscall.NewLazyDLL("kernel32.dll").NewProc("CloseHandle")

func waitForExit(pid int, limit time.Duration) error {
	// SYNCHRONIZE access; a process started by another parent can still be waited on.
	h, _, e := procOpenProcess.Call(0x00100000, 0, uintptr(uint32(pid)))
	if h == 0 {
		if e == syscall.Errno(87) {
			return nil
		}
		return errors.New("cannot inspect running Kareless process")
	}
	defer procCloseHandle.Call(h)
	ms := uintptr(uint32(limit.Milliseconds()))
	result, _, _ := procWaitForSingleObject.Call(h, ms)
	if result == 0 {
		return nil
	}
	if result == 0x102 {
		return errors.New("Kareless did not exit; update cancelled")
	}
	return errors.New("could not wait for Kareless to exit")
}
