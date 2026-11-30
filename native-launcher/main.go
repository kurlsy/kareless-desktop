// Kareless native Windows launcher.
// This PE executable has no console window; it unpacks the GPL app locally
// and starts the background Python device engine + native WebView when available.
// It does NOT embed a Python interpreter; the Windows PyInstaller builder
// produces a fully bundled runtime on a Windows build host.
package main

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

//go:embed payload.zip
var payload []byte

const version = "2.22.0"

func dialog(title, message string, kind uintptr) int {
	user32 := syscall.NewLazyDLL("user32.dll")
	proc := user32.NewProc("MessageBoxW")
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(message)
	ret, _, _ := proc.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), kind)
	return int(ret)
}

func appendLog(path, message string) {
	_ = os.MkdirAll(filepath.Dir(path), 0700)
	f, e := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if e != nil {
		return
	}
	defer f.Close()
	_, _ = fmt.Fprintf(f, "%s: %s\n", time.Now().Format(time.RFC3339), message)
}

func extractPayload(root string) error {
	return extractPayloadArchive(root, payload)
}

// A native launcher should never claim success if the Python engine silently
// crashes before binding localhost (one cause of the UI's "Failed to fetch").
// This checks only Kareless's local /api/health endpoint; no external network.
func waitForEngine(expected, expectedPayload string, limit time.Duration) error {
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	for ctx.Err() == nil {
		observed := existingInstances(ctx)
		if ctx.Err() != nil {
			break
		}
		port, err := reusableEngine(observed, expected, expectedPayload)
		if err != nil {
			return err
		}
		if port != 0 {
			return nil
		}
		select {
		case <-ctx.Done():
		case <-time.After(250 * time.Millisecond):
		}
	}
	return fmt.Errorf("desktop engine did not start in %s; check %%USERPROFILE%%\\.kareless\\logs\\fatal.log and %%LOCALAPPDATA%%\\Kareless\\launcher.log", limit)
}

func findPython() (string, []string, error) {
	candidates := []struct {
		program string
		args    []string
	}{}
	if p := os.Getenv("KARELESS_PYTHON"); p != "" {
		candidates = append(candidates, struct {
			program string
			args    []string
		}{p, nil})
	}
	// Reuse dependencies from a prior source installation when present.
	user := os.Getenv("USERPROFILE")
	if user != "" {
		for _, folder := range []string{"Downloads", "Desktop", "Documents"} {
			root := filepath.Join(user, folder)
			entries, readErr := os.ReadDir(root)
			if readErr != nil {
				continue
			}
			for _, entry := range entries {
				if !entry.IsDir() || (strings.ToLower(entry.Name()) != "kareless" && !strings.HasPrefix(strings.ToLower(entry.Name()), "kareless-") && !strings.HasPrefix(strings.ToLower(entry.Name()), "pinshiftstudio")) {
					continue
				}
				for _, name := range []string{"pythonw.exe", "python.exe"} {
					candidate := filepath.Join(root, entry.Name(), ".venv", "Scripts", name)
					if _, err := os.Stat(candidate); err == nil {
						candidates = append(candidates, struct {
							program string
							args    []string
						}{candidate, nil})
					}
				}
			}
		}
	}
	local := os.Getenv("LOCALAPPDATA")
	if local != "" {
		// Python 3.15 is installed under LOCALAPPDATA\Python\pythoncore-3.15-64
		// on some Windows installations, not Programs\Python.
		for _, v := range []string{"pythoncore-3.15-64", "pythoncore-3.14-64", "pythoncore-3.13-64"} {
			for _, executable := range []string{"pythonw.exe", "python.exe"} {
				candidates = append(candidates, struct {
					program string
					args    []string
				}{filepath.Join(local, "Python", v, executable), nil})
			}
		}
		for _, v := range []string{"Python312", "Python313", "Python314", "Python315"} {
			candidates = append(candidates, struct {
				program string
				args    []string
			}{filepath.Join(local, "Programs", "Python", v, "pythonw.exe"), nil})
		}
	}
	for _, candidate := range []string{"pythonw.exe", "pyw.exe", "python.exe", "py.exe"} {
		candidates = append(candidates, struct {
			program string
			args    []string
		}{candidate, nil})
	}
	for _, v := range candidates {
		path := v.program
		if !strings.ContainsAny(path, `\/`) {
			result, err := exec.LookPath(path)
			if err != nil {
				continue
			}
			path = result
		} else if _, err := os.Stat(path); err != nil {
			continue
		}
		// Avoid Windows Store stub that doesn't run Python.
		if strings.Contains(strings.ToLower(path), `windowsapps\python`) {
			continue
		}
		// Verify this interpreter can import the paired device service, not
		// merely that python.exe exists. This prevents a silent blank launch.
		ctx, cancel := context.WithTimeout(context.Background(), 9*time.Second)
		checkArgs := append(append([]string{}, v.args...), "-c", "import pymobiledevice3")
		check := exec.CommandContext(ctx, path, checkArgs...)
		check.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
		err := check.Run()
		cancel()
		if err != nil {
			continue
		}
		return path, v.args, nil
	}
	return "", nil, errors.New("No Python installation with pymobiledevice3 was found. Run SETUP-WINDOWS.bat once, or INSTALL-WINDOWS-APP.bat to build a bundled desktop installation")
}

func openAppWindow(port int) error {
	url := fmt.Sprintf("http://127.0.0.1:%d", port)
	root := os.Getenv("PROGRAMFILES(X86)")
	if root != "" {
		edge := filepath.Join(root, "Microsoft", "Edge", "Application", "msedge.exe")
		if _, err := os.Stat(edge); err == nil {
			cmd := exec.Command(edge, "--app="+url, "--window-size=1450,900")
			cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
			return cmd.Start()
		}
	}
	return exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", url).Start()
}

func run() error {
	if runtime.GOOS != "windows" {
		return errors.New("Windows only")
	}
	home := os.Getenv("LOCALAPPDATA")
	if home == "" {
		return errors.New("LOCALAPPDATA is not available")
	}
	payloadHash := embeddedPayloadIdentity(payload)
	root, err := payloadRuntimeRoot(home, version, payloadHash)
	if err != nil {
		return err
	}
	logfile := filepath.Join(home, "Kareless", "launcher.log")
	appendLog(logfile, "Kareless Windows launcher v"+version)
	checkContext, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	existing := existingInstances(checkContext)
	scanError := checkContext.Err()
	cancel()
	if scanError != nil {
		return errors.New("Could not establish the identity of existing local sessions. " + restoreOldSessionInstruction)
	}
	port, err := reusableEngine(existing, version, payloadHash)
	if err != nil {
		return err
	}
	if port != 0 {
		appendLog(logfile, fmt.Sprintf("Reopening matching embedded payload on port %d", port))
		return openAppWindow(port)
	}
	if err := extractPayload(root); err != nil {
		appendLog(logfile, "Extraction error: "+err.Error())
		return err
	}
	python, args, err := findPython()
	if err != nil {
		return err
	}
	arglist := append(append([]string{}, args...), filepath.Join(root, "launcher.pyw"))
	command := exec.Command(python, arglist...)
	// Production launcher always invokes the server-enforced paid edition.
	// Local code is still modifiable (GPL); hosted AI and licenses are not.
	launchEnvironment, err := publicLaunchEnvironment(os.Environ(), payloadHash)
	if err != nil {
		return err
	}
	command.Env = launchEnvironment
	command.Dir = root
	command.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	command.Stdin = nil
	command.Stdout = nil
	command.Stderr = nil
	appendLog(logfile, "Launching background device engine using "+python)
	if err := command.Start(); err != nil {
		appendLog(logfile, "Launch error: "+err.Error())
		return err
	}
	appendLog(logfile, "Background process started; checking localhost readiness")
	if err := waitForEngine(version, payloadHash, 15*time.Second); err != nil {
		appendLog(logfile, "Desktop readiness check failed: "+err.Error())
		return err
	}
	appendLog(logfile, "Desktop engine ready")
	return nil
}

func main() {
	defer func() {
		if r := recover(); r != nil {
			dialog("Kareless Error", fmt.Sprint(r), 0x10)
		}
	}()
	if err := run(); err != nil {
		dialog("Kareless", "Unable to start Kareless:\n\n"+err.Error()+"\n\nCheck %LOCALAPPDATA%\\Kareless\\launcher.log.\n\nThe included Windows installer can build a self-contained version that does not need Python.", 0x10)
	}
}
