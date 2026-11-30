package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

const maxConcurrentHealthProbes = 12

func existingInstances(ctx context.Context) []engineIdentity {
	ports := []int{38923, 38924, 38925, 38926, 38927, 38928, 39061, 39062, 39063, 39064, 39065, 39066}
	return existingInstancesOnPorts(ctx, ports)
}

// Probe independent localhost ports concurrently without changing the scan's
// ordering or safety rule: finish every probe before deciding which engine can
// be reused. A quick exact match cannot conceal a slower conflicting session.
func existingInstancesOnPorts(ctx context.Context, ports []int) []engineIdentity {
	if len(ports) == 0 {
		return nil
	}
	transport := &http.Transport{Proxy: nil, DisableKeepAlives: true}
	defer transport.CloseIdleConnections()
	client := &http.Client{
		Timeout:   350 * time.Millisecond,
		Transport: transport,
		CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	observed := make([]*engineIdentity, len(ports))
	jobs := make(chan int, len(ports))
	for index := range ports {
		jobs <- index
	}
	close(jobs)
	var workers sync.WaitGroup
	for worker := 0; worker < min(maxConcurrentHealthProbes, len(ports)); worker++ {
		workers.Add(1)
		go func() {
			defer workers.Done()
			for index := range jobs {
				if ctx.Err() != nil {
					continue
				}
				if identity, ok := probeLocalEngine(ctx, client, ports[index]); ok {
					observed[index] = &identity
				}
			}
		}()
	}
	workers.Wait()
	var found []engineIdentity
	for _, identity := range observed {
		if identity != nil {
			found = append(found, *identity)
		}
	}
	return found
}

func probeLocalEngine(ctx context.Context, client *http.Client, port int) (engineIdentity, bool) {
	url := fmt.Sprintf("http://127.0.0.1:%d/api/health", port)
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return engineIdentity{}, false
	}
	response, err := client.Do(request)
	if err != nil {
		return engineIdentity{}, false
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return engineIdentity{}, false
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, 2049))
	if err != nil || len(raw) > 2048 {
		return engineIdentity{}, false
	}
	var info map[string]any
	if json.Unmarshal(raw, &info) != nil || (info["app"] != "kareless" && info["app"] != "pinshift-studio") {
		return engineIdentity{}, false
	}
	return engineIdentityFromHealth(info, port), true
}
