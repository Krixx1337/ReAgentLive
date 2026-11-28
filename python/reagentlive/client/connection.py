"""One pipe connection to one agent generation: frames out under one writer
lock, results routed by request id as they arrive.

The connection is an asyncio protocol on the Proactor loop's pipe transport:
`data_received` is the one reader, and routes each joined result to the
future waiting on its request id. A request goes out whole (all of its
frames in one transport write) under the writer lock, which is then held
while the transport is paused, so a client never piles up bytes the agent is
not reading. A `cancel` frame skips the lock: one transport write never
interleaves with another, and a cancel must not wait behind a large send.
"""
from __future__ import annotations

import asyncio
import time

from .frames import FrameError, FrameReader, encode_cancel

RUNS_IN_FLIGHT = 256   # the agent's per-connection cap on runs whose results are not yet sent


class CallFailed(Exception):
    """A call that ends without an envelope from the agent: `kind` is one of the
    eight error kinds, `message` says why."""

    def __init__(self, kind: str, message: str):
        super().__init__(f'{kind}: {message}')
        self.kind, self.message = kind, message


class Connection(asyncio.Protocol):
    def __init__(self, generation: int, endpoint: str):
        self.generation, self.endpoint = generation, endpoint
        self.transport: asyncio.Transport | None = None
        self.pending: dict[int, asyncio.Future] = {}
        self.abandoned: set[int] = set()  # given up on (timeout, stall, cancelled task); the agent may still answer
        self.reader = FrameReader()
        self.closed: str | None = None    # why, once closed
        self.stray = 0                     # results for no waiting request
        self._lock = asyncio.Lock()
        self._writable = asyncio.Event()
        self._writable.set()
        self._progress = (0, time.monotonic())   # (write buffer size, when it last shrank or emptied)

    # asyncio.Protocol
    def connection_made(self, transport):
        self.transport = transport

    def data_received(self, data):
        try:
            for request_id, envelope, size in self.reader.feed_sized(data):
                self.abandoned.discard(request_id)
                future = self.pending.pop(request_id, None)
                if future is None or future.done():
                    self.stray += 1
                elif not isinstance(envelope, dict):
                    future.set_exception(CallFailed('agent', f'the agent sent a result that is not a map: '
                                                             f'{type(envelope).__name__}'))
                else:
                    future.set_result((envelope, size))
        except FrameError as error:
            self.abort(f'the agent sent a malformed frame ({error})')
        except Exception as error:  # A body that is not MessagePack.
            self.abort(f'the agent sent a result that does not decode ({type(error).__name__}: {error})')

    def connection_lost(self, exc):
        if self.closed is None:
            self.closed = 'the agent closed the connection' + (f' ({exc})' if exc else '')
        self._writable.set()
        self._fail_pending(self.closed)

    def pause_writing(self):
        self._writable.clear()

    def resume_writing(self):
        self._writable.set()

    # Use
    @property
    def alive(self) -> bool:
        return self.closed is None

    def in_flight(self) -> int:
        """Runs the agent may still hold for this connection: waiting ones and given-up ones."""
        return len(self.pending) + len(self.abandoned)

    def write_stalled_for(self) -> float:
        """Seconds the write buffer has held bytes without shrinking; 0 while it drains or is empty."""
        if self.transport is None or self.closed is not None:
            return 0.0
        size, since = self._progress
        now = time.monotonic()
        current = self.transport.get_write_buffer_size()
        if current == 0 or current < size:
            self._progress = (current, now)
            return 0.0
        if current > size:   # more was queued: the clock runs from the last shrink, not from now
            self._progress = (current, since)
        return now - since

    def _fail_pending(self, why: str):
        pending, self.pending = self.pending, {}
        self.abandoned.clear()
        for future in pending.values():
            if not future.done():
                future.set_exception(CallFailed('agent', why))
                future.exception()   # retrieved: a call that gave up on it never awaits it

    def abort(self, why: str):
        """Drops the connection; every waiting call fails with `agent` and `why`."""
        if self.closed is None:
            self.closed = why
        self._fail_pending(self.closed)
        if self.transport is not None:
            self.transport.abort()

    def close(self, why: str = 'the client closed the connection'):
        if self.closed is None:
            self.closed = why
        self._fail_pending(self.closed)
        if self.transport is not None:
            self.transport.close()

    async def send(self, data: bytes):
        """Writes one request's frames whole, then waits until the transport takes more."""
        async with self._lock:
            if self.closed is not None:
                raise CallFailed('agent', self.closed)
            if self.transport.get_write_buffer_size() == 0:
                self._progress = (0, time.monotonic())
            self.transport.write(data)
            await self._writable.wait()
        if self.closed is not None:
            raise CallFailed('agent', self.closed)

    def give_up(self, request_id: int) -> bool:
        """Stops waiting for `request_id` and sends its `cancel` at once (no lock, no wait).
        False when the connection is gone."""
        self.pending.pop(request_id, None)
        if self.closed is not None or self.transport is None:
            return False
        self.abandoned.add(request_id)
        self.transport.write(encode_cancel(request_id))
        return True

    def cancel(self, request_id: int) -> bool:
        """Sends `cancel` for a call still waited on (its future stays); False when the connection is gone."""
        if self.closed is not None or self.transport is None:
            return False
        self.transport.write(encode_cancel(request_id))
        return True
