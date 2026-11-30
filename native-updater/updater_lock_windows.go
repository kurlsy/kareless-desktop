//go:build windows

// An OS-owned named mutex prevents concurrent installation and recovery.
// Windows releases it automatically when the owning process/thread dies.
// A per-user approved installation path is hashed into the global name,
// avoiding untrusted filesystem lock-file deletion or collision.
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"path/filepath"
	"os"
	"runtime"
	"strings"
	"syscall"
	"unsafe"
)

var (
	updaterKernel32 = syscall.NewLazyDLL("kernel32.dll")
	createUpdaterMutex = updaterKernel32.NewProc("CreateMutexW")
	waitUpdaterMutex = updaterKernel32.NewProc("WaitForSingleObject")
	releaseUpdaterMutex = updaterKernel32.NewProc("ReleaseMutex")
	closeUpdaterMutex = updaterKernel32.NewProc("CloseHandle")
)

func acquireUpdaterLock(install string) (func(), error) {
	key := sha256.Sum256([]byte(strings.ToLower(filepath.Clean(install))))
	name := "Global\\KarelessUpdater-" + hex.EncodeToString(key[:16])
	utf16Name, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return nil, fmt.Errorf("invalid updater mutex name: %w", err)
	}

	// Win32 mutex ownership is THREAD-specific. The release closure must
	// execute on the same main goroutine, even if the Go scheduler is active.
	runtime.LockOSThread()
	handle, _, createErr := createUpdaterMutex.Call(0, 0, uintptr(unsafe.Pointer(utf16Name)))
	if handle == 0 {
		runtime.UnlockOSThread()
		return nil, fmt.Errorf("cannot open native updater mutex: %w", createErr)
	}
	const (
		waitObject0 = uintptr(0)
		waitAbandoned = uintptr(0x80)
		waitTimeout = uintptr(258)
	)
	result, _, waitErr := waitUpdaterMutex.Call(handle, 0)
	if result != waitObject0 && result != waitAbandoned {
		closeUpdaterMutex.Call(handle)
		runtime.UnlockOSThread()
		if result == waitTimeout {
			return nil, errors.New("another native updater or recovery process is already running")
		}
		return nil, fmt.Errorf("cannot acquire native updater mutex: %w", waitErr)
	}

	return func() {
		ok, _, _ := releaseUpdaterMutex.Call(handle)
		if ok == 0 {
			fmt.Fprintln(os.Stderr, "WARNING: native updater mutex release failed")
		}
		closeUpdaterMutex.Call(handle)
		runtime.UnlockOSThread()
	}, nil
}
