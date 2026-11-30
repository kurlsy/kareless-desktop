"""Crash-resilient restore marker.

A developer GPS session can outlive a process crash or be left on a disconnected
phone. We record the *device ID* before starting a hold, never GPS coordinates.
We do not automatically resume a fake fix on startup. Instead, make it possible
to send the previous device a clear command and warn the user until it succeeds.
"""
from __future__ import annotations
import json
import os
import re
from pathlib import Path
import tempfile
import threading
from datetime import datetime, timezone


class RecoveryJournal:
    def __init__(self, filename):
        self.path = Path(filename)
        self._lock = threading.RLock()
        self.pending = None
        # A file that exists but cannot be understood is NOT proof that the
        # phone has real GPS again. Keep a visible recovery warning and block
        # new simulated locations rather than silently starting a new session.
        try:
            if self.path.is_symlink() or self.path.stat().st_size > 4096:
                raise ValueError('Unsafe recovery marker')
            value = json.loads(self.path.read_text(encoding='utf-8'))
            device = value.get('device') if isinstance(value, dict) else None
            if (not isinstance(device, str) or
                    not re.fullmatch(r'[A-Za-z0-9._:-]{1,256}', device)):
                raise ValueError('Recovery marker lacks a safe device identifier')
            state = value.get('status', 'unknown')
            if state not in ('hold', 'restore'):
                state = 'unknown'
            self.pending = {
                'device': device, 'status': state,
                'at': str(value.get('at', ''))[:64],
            }
            if state == 'unknown':
                self.pending['message'] = 'Older recovery marker; verify the phone and restore before starting another session.'
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError):
            self.pending = {
                'device': None, 'status': 'corrupt',
                'message': 'Recovery marker is unreadable. Verify real GPS manually; do not start a new simulation.',
            }
        self._live_key = (None, None)
        # The keeper normally removes its own marker during a successful
        # device clear. The Studio layer still needs a one-use acknowledgement
        # for the exact phone whose clear just finished.
        self._last_restored_device = None

    def snapshot(self):
        with self._lock:
            return dict(self.pending) if self.pending else None

    def track(self, udid, desired, restoring):
        """Called after keeper state transitions, not on every heartbeat.

        Fail closed: if the journal cannot be written, the keeper will refuse
        to hold a new fake location, so a crash cannot silently leave an
        unrecorded pending session.
        """
        with self._lock:
            key = (udid if desired is not None or restoring else None,
                   'restore' if restoring else 'hold' if desired is not None else None)
            if self.pending and self._live_key == (None, None) and key[0] is not None:
                # The file was loaded from a previous crashed process. Only
                # attempting a restore of that SAME known phone may replace
                # the marker. A new hold would erase the prior warning.
                if (self.pending.get('status') == 'corrupt' or
                        self.pending.get('device') != key[0] or
                        key[1] != 'restore'):
                    raise RuntimeError('Resolve the earlier GPS recovery record before starting another simulation.')
            if key == self._live_key:
                if key[0] is not None and not self.path.is_file():
                    raise OSError('Active GPS recovery marker was unexpectedly removed')
                return
            if key[0] is None:
                # Clear a previous-session warning only after successful restore
                # of the same phone (the studio explicitly handles that path).
                if self._live_key[0] is not None:
                    # Never silently forget restore intent if the marker cannot
                    # be removed: a crash would otherwise leave inconsistent state.
                    self.path.unlink(missing_ok=True)
                    self.pending = None
                    self._last_restored_device = (
                        self._live_key[0] if self._live_key[1] == 'restore'
                        else None
                    )
                self._live_key = key
                return
            record = {'device': key[0], 'status': key[1],
                      'at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix='.gps-recovery-', suffix='.tmp', dir=self.path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(record, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp, self.path)
            finally:
                if os.path.exists(temp): os.unlink(temp)
            self.pending = record
            self._live_key = key
            self._last_restored_device = None

    def acknowledge_restored(self, udid):
        """Only the known, successfully cleared phone may retire a marker.

        Corrupt/unknown-device journals require manual investigation; they
        must not be dismissed by passing an arbitrary selected phone. A
        failed filesystem removal also leaves the warning visible.
        """
        with self._lock:
            if not isinstance(udid, str) or not udid:
                return False
            if not self.pending:
                # The keeper may have removed the marker on a successful
                # device clear. Require a one-time exact-device proof that
                # journal.track() saw the completed restore transition.
                if (self._last_restored_device != udid or
                        self.path.exists() or self.path.is_symlink()):
                    return False
                self._last_restored_device = None
                return True
            if (self.pending.get('status') != 'restore' or
                    self.pending.get('device') != udid):
                return False
            try:
                self.path.unlink(missing_ok=False)
            except OSError:
                return False
            self.pending = None
            self._live_key = (None, None)
            self._last_restored_device = None
            return True
