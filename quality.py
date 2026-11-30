"""Deterministic, low-overhead GPS pacing and connection quality.

Never assumes developer service acknowledgements prove what other iPhone apps see.
This only provides sender-side adaptive pacing and visibility.
"""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass, field
from math import isfinite
import statistics


@dataclass
class RateController:
    rate_hz: float = 1.0
    mode: str = 'adaptive'  # adaptive | fixed
    latency_ms: deque = field(default_factory=lambda: deque(maxlen=60))
    errors: int = 0
    successes: int = 0

    def __post_init__(self):
        self.configure(self.rate_hz, self.mode)

    def configure(self, rate_hz, mode=None):
        value = float(rate_hz)
        if not isfinite(value) or not .25 <= value <= 10.0:
            raise ValueError('Rate must be between 0.25 and 10 Hz')
        if mode is None: mode=self.mode
        if mode not in ('fixed', 'adaptive'):
            raise ValueError('Rate policy must be fixed or adaptive')
        self.rate_hz, self.mode=value, mode

    def observe(self, latency_ms=None, failed=False):
        if failed:
            self.errors = min(self.errors + 1, 30)
            self.successes = 0
        else:
            if latency_ms is not None and isfinite(float(latency_ms)) and float(latency_ms)>=0:
                self.latency_ms.append(float(latency_ms))
            self.successes += 1
            if self.successes >= 5:
                self.errors = max(0, self.errors - 1)
                self.successes = 0

    @property
    def interval(self):
        base=1.0/self.rate_hz
        if self.mode == 'fixed': return base
        # Limit rate to bandwidth/round-trip capacity; avoid piling new requests
        # onto a congested tunnel. Back off after failures and recover gradually.
        p95=0.0
        if self.latency_ms:
            samples=sorted(self.latency_ms)
            p95=samples[int((len(samples)-1)*.95)]/1000.0
        return min(8.0, max(base, p95*1.7, base * (2 ** min(3, self.errors))))

    def snapshot(self):
        samples=sorted(self.latency_ms)
        p95=round(samples[int((len(samples)-1)*.95)],1) if samples else None
        return {'requestedRateHz':self.rate_hz,'rateMode':self.mode,
                'pacingIntervalSeconds':round(self.interval,3),
                'pacingRateHz':round(1.0/self.interval,2),
                'latencyP95Ms':p95,'backoffLevel':self.errors}


def summarize_events(events):
    events=list(events)
    return {'total':len(events), 'errors':sum(e.get('level')=='error' for e in events),
            'reconnects':sum(e.get('type')=='reconnect' for e in events),
            'latest':events[-1] if events else None}
