"""One-owner iPhone DVT session with bounded retries and durable restore intent.

Device calls, heartbeats, restore, and route updates use one asyncio event loop.
Only device acknowledgement is observed: we cannot read or guarantee an app's GPS fix.
"""
from __future__ import annotations
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
import random
from collections import deque
import math
import threading
import time
import device
from quality import RateController, summarize_events


class LocationKeeper:
    def __init__(self, interval=1.5, open_session=None, journal=None):
        self.interval = max(0.1, min(4.0, float(interval)))
        self.pacer = RateController(1.0/self.interval, 'adaptive')
        self.retry_mode = 'balanced'
        self._events = deque(maxlen=150)
        self.open_session = open_session or device.session
        self.journal = journal
        self.lock = threading.RLock()
        self.desired = None
        self.udid = None
        self.restore_pending = False
        self.connection = 'idle'
        self.error = ''
        self.last_success = 0.0
        self._success_clock = 0.0
        self.refreshes = 0
        self._recent_successes = deque(maxlen=1024)
        self._recent_latencies = deque(maxlen=200)
        self._quality_samples = deque(maxlen=120)
        self._next_quality_sample = 0.0
        self._last_failure_at = 0.0
        self._last_successful_connection = None
        self.total_failures = 0
        self.reconnect_events = 0
        self.last_latency_ms = None
        self.session_start_clock = None
        self.failures = 0
        self.next_retry = 0.0
        self.closed = False
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._io_lock = None
        self._cm = None
        self._loc = None
        self._set_task = None
        self._heartbeat_send_task = None
        self._runner = threading.Thread(target=self._run, name='Kareless GPS worker', daemon=True)
        self._runner.start()
        if not self._ready.wait(5):
            raise RuntimeError('GPS worker failed to initialize')

    def _update(self, **fields):
        with self.lock:
            prospective = {
                'udid': fields.get('udid', self.udid),
                'desired': fields.get('desired', self.desired),
                'restore_pending': fields.get('restore_pending', self.restore_pending),
            }
            # Write durable recovery intent BEFORE sending a new simulated GPS fix.
            if self.journal is not None and any(k in fields for k in ('udid', 'desired', 'restore_pending')):
                self.journal.track(prospective['udid'], prospective['desired'], prospective['restore_pending'])
            for key, value in fields.items():
                setattr(self, key, value)

    def set_retry_mode(self, mode):
        if mode not in ('gentle', 'balanced', 'responsive'):
            raise ValueError('Reconnect policy must be gentle, balanced or responsive')
        with self.lock:
            self.retry_mode=mode
            self._events.append({'type':'settings','level':'info','at':time.time(),
                                 'message':'Reconnect policy changed to '+mode})

    def set_rate_policy(self, policy):
        with self.lock:
            self.pacer.configure(self.pacer.rate_hz, policy)
            self._events.append({'type':'settings','level':'info','at':time.time(),
                                 'message':'Rate policy changed to '+policy})

    def set_rate_hz(self, hertz):
        rate = float(hertz)
        if not math.isfinite(rate) or not 0.25 <= rate <= 10.0:
            raise ValueError('Update rate must be 0.25 to 10 Hz')
        with self.lock:
            self.interval = 1.0 / rate
            self.pacer.configure(rate)

    def snapshot(self):
        with self.lock:
            age = max(0, time.monotonic() - self._success_clock) if self._success_clock else None
            healthy = self.connection == 'connected' and not self.restore_pending and age is not None and age <= max(1.5, self.interval*3.5, (self.last_latency_ms or 0)/400)
            recent=[v for v in self._recent_successes if age is not None and v >= time.monotonic()-10.0]
            measured=round(len(recent)/10.0,2) if self.session_start_clock and time.monotonic()-self.session_start_clock>=10 else (
                round((len(recent)-1)/max(.1,recent[-1]-recent[0]),2) if len(recent)>1 else 0)
            latencies=sorted(self._recent_latencies)
            p95=latencies[min(len(latencies)-1,int(.95*(len(latencies)-1)))] if latencies else None
            slow=bool(p95 is not None and self.interval < p95/1000*1.15 and self.desired is not None)
            pacing=self.pacer.snapshot()
            # Health is a command-channel score, not confirmation of phone GPS.
            score=(100 if healthy else 45 if self.connection=='connected' else 10 if self.udid else 100)
            if slow:score-=20
            score=max(0,score-min(30,self.failures*8))
            quality = ('restoring' if self.restore_pending else
                       'idle' if self.desired is None else
                       'slow-link' if healthy and slow else
                       'live' if healthy else
                       'delayed' if self.connection == 'connected' else 'reconnecting')
            return dict(connection=self.connection, connected=healthy, quality=quality,
                        target=self.desired.copy() if self.desired is not None else None,
                        restorePending=self.restore_pending, device=self.udid,
                        lastError=self.error, lastSuccess=self.last_success,
                        lastSuccessAgeSeconds=round(age, 2) if age is not None else None,
                        refreshes=self.refreshes, failures=self.failures,
                        totalFailures=self.total_failures, reconnectEvents=self.reconnect_events,
                        lastLatencyMs=self.last_latency_ms,
                        sessionSeconds=round(max(0,time.monotonic()-self.session_start_clock),1) if self.session_start_clock else 0,
                        heartbeatSeconds=self.interval, updateRateHz=round(1/self.interval,2),
                        pacing=pacing, healthScore=score, eventsSummary=summarize_events(self._events),
                        recentEvents=list(self._events)[-20:],
                        effectiveRateHz=measured, latencyP95Ms=p95,
                        slowLink=slow, healthTrend=list(self._quality_samples), retryMode=self.retry_mode, lastFailureAt=self._last_failure_at,
                        nextRetrySeconds=max(0, round(self.next_retry-time.monotonic(), 1))
                        if self.connection in ('reconnecting', 'restore-pending') else 0)

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._io_lock = asyncio.Lock()
        self._loop.create_task(self._heartbeat())
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.close()

    async def _drop(self):
        cm = self._cm
        self._cm = None
        self._loc = None
        if cm is not None:
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=8)
            except (Exception, asyncio.CancelledError):
                pass

    async def _connect(self, udid, timeout=23):
        if self._loc is not None and self.udid == udid:
            return
        await self._drop()
        self._update(connection='connecting' if not self.restore_pending else 'restoring')
        cm = self.open_session(udid)
        try:
            loc = await asyncio.wait_for(cm.__aenter__(), timeout=timeout)
        except BaseException:
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5)
            except BaseException:
                pass
            raise
        self._cm, self._loc = cm, loc

    def _failed(self, exc, restoring=False):
        with self.lock:
            if self.failures == 0 and self.refreshes:
                self.reconnect_events += 1
            self.failures += 1
            self.total_failures += 1
            count = self.failures
            # Bounded exponential retry with jitter avoids multiple friends hammering mDNS.
            base, ceiling = {'gentle':(3.,90.),'balanced':(1.5,45.),'responsive':(.7,18.)}[self.retry_mode]
            delay = min(ceiling, base * 2 ** min(6, count - 1))
            self.next_retry = time.monotonic() + delay * random.uniform(.92, 1.08)
            self._last_failure_at=time.time()
            self.connection = 'restore-pending' if restoring else 'reconnecting'
            self.error = ('Restore not confirmed: ' if restoring else '') + str(exc)[:380]
            self.pacer.observe(failed=True)
            if time.monotonic() >= self._next_quality_sample:
                self._next_quality_sample=time.monotonic()+30
                self._quality_samples.append({'time':round(time.time()),'state':'offline',
                                              'latencyMs':None})
            self._events.append({'type':'reconnect','level':'error','at':time.time(),
                                 'message':('Restore: ' if restoring else 'GPS link: ')+type(exc).__name__})

    async def _send_locked(self, udid, coords):
        try:
            await self._connect(udid)
            sent_clock=time.monotonic()
            await asyncio.wait_for(self._loc.set(coords['lat'], coords['lng']), timeout=12)
            latency_ms=round((time.monotonic()-sent_clock)*1000,1)
            with self.lock:
                self.connection = 'connected'
                self.error = ''
                self.last_success = time.time()
                self._success_clock = time.monotonic()
                self.failures = 0
                self.next_retry = 0.
                self.refreshes += 1
                self.last_latency_ms=latency_ms
                self._recent_latencies.append(latency_ms)
                self._recent_successes.append(time.monotonic())
                self.pacer.observe(latency_ms)
                if self.session_start_clock is None:
                    self.session_start_clock=time.monotonic()
                if time.monotonic() >= self._next_quality_sample:
                    self._next_quality_sample=time.monotonic()+30
                    self._quality_samples.append({'time':round(time.time()),'state':'ok',
                                                  'latencyMs':latency_ms})
        except asyncio.CancelledError:
            await self._drop()
            raise
        except Exception as exc:
            self._failed(exc)
            await self._drop()
            raise

    async def _set(self, udid, coords):
        if self.closed:
            raise RuntimeError('GPS worker has shut down')
        task=asyncio.current_task()
        try:
            async with self._io_lock:
                self._set_task=task
                if self.desired is not None and self.udid != udid:
                    raise RuntimeError('Restore the previous iPhone before switching devices')
                self._update(desired=coords.copy(), udid=udid, restore_pending=False,
                             connection='connecting', next_retry=0.)
                self._success_clock = 0.0
                await self._send_locked(udid, coords)
        finally:
            if self._set_task is task:self._set_task=None

    async def _clear_locked(self, udid, timeout=23):
        try:
            await self._connect(udid, timeout=timeout)
            await asyncio.wait_for(self._loc.clear(), timeout=12)
            # The upstream stopLocationSimulation selector does not expect a
            # reply; allow transport write buffers to drain before closing DVT.
            await asyncio.sleep(.2)
            await self._drop()
            self._update(desired=None, udid=None, restore_pending=False, connection='idle',
                         error='', failures=0, next_retry=0., last_success=time.time(),
                         session_start_clock=None)
            self._events.append({'type':'restore','level':'info','at':time.time(),
                                 'message':'Device restore command sent and connection drained'})
            with self.lock:
                self._recent_successes.clear()
                self._recent_latencies.clear()
            return True
        except Exception as exc:
            self._failed(exc, restoring=True)
            await self._drop()
            raise

    async def _clear(self, udid):
        if self.closed:
            raise RuntimeError('GPS worker has shut down')
        # Set durable restore intent BEFORE waiting on a slow connection attempt.
        # Cancel an in-flight manual set, not a healthy ongoing heartbeat.
        if self.desired is not None and self.udid != udid:
            raise RuntimeError('Selected phone differs from active GPS phone')
        self._update(udid=udid, restore_pending=True, connection='restoring', next_retry=0.)
        # A stalled background heartbeat must not hold the one-owner I/O lock
        # while an urgent restore waits behind a 23-second tunnel reconnect.
        task=self._set_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
        heartbeat_send=self._heartbeat_send_task
        if heartbeat_send is not None and not heartbeat_send.done():
            heartbeat_send.cancel()
        async with self._io_lock:
            return await self._clear_locked(udid)

    async def _heartbeat(self):
        while not self.closed:
            try:
                # Short, bounded polling while active supports 10 Hz without busy-spinning.
                # When idle, avoid unnecessary wakeups during multi-day uptime.
                with self.lock:
                    active=self.udid is not None
                    wait=min(.075,max(.02,self.pacer.interval/4)) if active else .4
                await asyncio.sleep(wait)
                with self.lock:
                    coords = self.desired.copy() if self.desired is not None else None
                    udid = self.udid
                    restoring = self.restore_pending
                    last = self._success_clock
                    retry = self.next_retry
                    connected = self.connection == 'connected'
                if udid is None or (coords is None and not restoring):
                    continue
                now = time.monotonic()
                with self.lock:
                    current_interval=self.pacer.interval
                if now < retry or (connected and not restoring and now-last < current_interval):
                    continue
                async with self._io_lock:
                    if self.udid != udid:
                        continue
                    if self.restore_pending:
                        try:
                            await self._clear_locked(udid)
                        except Exception:
                            pass
                    elif self.desired is not None:
                        task=asyncio.create_task(self._send_locked(udid, self.desired.copy()))
                        self._heartbeat_send_task=task
                        try:
                            await task
                        except asyncio.CancelledError:
                            # Priority Restore cancels only this send, not the
                            # heartbeat loop; subsequent sessions keep working.
                            if self.closed:return
                        except Exception:
                            pass
                        finally:
                            if self._heartbeat_send_task is task:
                                self._heartbeat_send_task=None
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._failed(exc, restoring=self.restore_pending)

    def _submit(self, coro, timeout=38):
        if self.closed:
            coro.close()
            raise RuntimeError('GPS worker has shut down')
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            future.cancel()
            raise RuntimeError('GPS command timed out. Check the iPhone connection and logs.') from exc

    def set(self, udid, coords):
        # Immediately invalidate the previous pin's positive acknowledgement;
        # it must not appear as proof that a newly requested pin was applied.
        # The durable journal and target coordinate are updated by _set on the
        # worker loop before any device command is sent.
        with self.lock:
            if self.closed:
                raise RuntimeError('GPS worker has shut down')
            if self.desired is not None and self.udid != udid:
                raise RuntimeError('Restore the previous iPhone before switching devices')
            self._success_clock = 0.0
            if self.connection == 'connected':
                self.connection = 'connecting'
        return self._submit(self._set(udid, coords))

    def clear(self, udid):
        # Allow bounded setup, clear and graceful socket drain to finish.
        # The desktop action itself runs in the background so UI remains live.
        return self._submit(self._clear(udid), timeout=48)

    async def aset(self, udid, coords):
        return await asyncio.to_thread(self.set, udid, coords)

    async def aclear(self, udid):
        return await asyncio.to_thread(self.clear, udid)

    async def _finish(self, restore=True):
        async with self._io_lock:
            udid = self.udid
            has_location = self.desired is not None or self.restore_pending
            if restore and has_location and udid:
                self._update(restore_pending=True, connection='restoring')
                try:
                    # Shutdown is deliberately bounded so a missing phone cannot hang forever.
                    await self._clear_locked(udid, timeout=8)
                except Exception:
                    pass
            await self._drop()
            return not self.restore_pending

    def wait_stopped(self, timeout=5):
        """Utility for launch/quit integration tests."""
        self._runner.join(timeout)
        return not self._runner.is_alive()

    async def _renew_link(self):
        if self.closed:
            return False
        async with self._io_lock:
            if self.restore_pending:
                raise RuntimeError('Restore is pending; do not reset the connection while recovering GPS.')
            if self.desired is None:
                return False
            self._update(connection='reconnecting', next_retry=0.)
            await self._drop()
            self._events.append({'type':'network','level':'info','at':time.time(),
                                 'message':'User requested a fresh authenticated link'})
            return True

    def renew_link(self):
        """Drop a stale tunnel and retry without deleting GPS target or pairing."""
        # Asynchronous at the desktop layer; avoid blocking the HTTP server.
        return self._submit(self._renew_link(), timeout=16)

    def retry_now(self):
        """Immediately retry the currently held pin or pending restore."""
        with self.lock:
            if self.udid is None:
                return False
            self.next_retry = 0.
            return True

    def close(self, restore=True):
        if self.closed:
            return not self.restore_pending
        confirmed = False
        try:
            confirmed = bool(self._submit(self._finish(restore), timeout=22))
        except Exception:
            pass
        self.closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        if threading.current_thread() != self._runner:
            self._runner.join(timeout=5)
        return confirmed
