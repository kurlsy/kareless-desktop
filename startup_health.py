"""Loopback startup HTTP with one deadline across connect, writes and reads.

A socket timeout alone restarts after each successful receive. An unrelated
local listener could otherwise keep startup waiting by returning one byte at
a time. This adapter recalculates the remaining monotonic budget before every
socket-backed read, while leaving HTTP parsing to the standard library.
"""
from __future__ import annotations

from functools import partial
from http.client import HTTPConnection, HTTPResponse
import io
import math
import time


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Local health response exceeded its startup deadline')
    return remaining


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock, deadline):
        self._socket = sock
        self._deadline = deadline
        self._source = None
        self._source = sock.makefile('rb', buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        self._socket.settimeout(_remaining(self._deadline))
        count = self._source.readinto(buffer)
        _remaining(self._deadline)
        return count

    def close(self):
        try:
            if not self.closed and self._source is not None:
                self._source.close()
        finally:
            super().close()


class _DeadlineSocket:
    def __init__(self, sock, deadline):
        self._socket = sock
        self._deadline = deadline

    def makefile(self, mode):
        if mode != 'rb':
            raise ValueError('Startup health responses require a binary reader')
        return io.BufferedReader(_DeadlineReader(self._socket, self._deadline))


class _DeadlineResponse(HTTPResponse):
    def __init__(self, sock, *args, deadline, **kwargs):
        self._deadline = deadline
        super().__init__(_DeadlineSocket(sock, deadline), *args, **kwargs)

    def begin(self):
        super().begin()
        _remaining(self._deadline)

    def read(self, amt=None):
        body = super().read(amt)
        _remaining(self._deadline)
        return body


class DeadlineHTTPConnection(HTTPConnection):
    """A single-use health connection to the numeric loopback address only."""
    def __init__(self, host, port, *, timeout):
        if host != '127.0.0.1':
            raise ValueError('Startup health checks must use numeric loopback')
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Startup health checks require a valid numeric port')
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('Startup health timeout must be positive and finite')
        self._deadline = time.monotonic() + timeout
        super().__init__(host, port, timeout=timeout)
        self.response_class = partial(_DeadlineResponse, deadline=self._deadline)

    def connect(self):
        if self._tunnel_host is not None:
            raise ValueError('Startup health requests cannot use a proxy tunnel')
        self.timeout = _remaining(self._deadline)
        super().connect()
        self.sock.settimeout(_remaining(self._deadline))

    def send(self, data):
        if self.sock is None:
            self.connect()
        self.sock.settimeout(_remaining(self._deadline))
        super().send(data)
        _remaining(self._deadline)
