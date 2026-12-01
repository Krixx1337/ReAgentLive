"""The process runtime every frontend shares: the event loop, and the watch on the process that started us.

**The loop** is asyncio's Proactor loop (named pipes need it) with one fix. CPython wakes that loop from
other threads through a loopback socket pair (the self-pipe) and re-posts its read without checking for
end of file or an error (`BaseProactorEventLoop._loop_self_reading`, unfixed through 3.14). Once something
closes the pair's peer (a loopback filter such as a WFP network driver, after sleep or a network change),
every read completes at once with no bytes and the loop pins a core, idle; a reset instead leaves no read
posted, so a thread's wakeup (the MCP SDK reads stdin in a thread) never arrives. `Loop` rebuilds the pair
when its read ends either way, at most once a second (a timer stands in for the read in between).

**The parent watch** ends a server whose parent process is gone even when its stdin never reaches end of
file (a pipe handle another process inherited): `ParentWatch` holds a handle to the parent opened at start,
so a reused pid cannot fool it, and checks it every `PARENT_POLL` seconds.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import socket
import sys
import threading
import time
from ctypes import wintypes

REBUILD_GAP = 1.0      # seconds between self-pipe rebuilds: a filter that closes every new pair costs a timer
PARENT_POLL = 1.0      # seconds between looks at the parent process


def _read_ended(future) -> bool:
    """The self-pipe read completed with no bytes (its peer closed) or failed (reset)."""
    if not future.done() or future.cancelled():
        return False
    if future.exception() is not None:
        return True
    return not future.result()


if sys.platform == 'win32':
    class Loop(asyncio.ProactorEventLoop):
        """The Proactor loop with a self-pipe that is rebuilt when its peer closes (see the module doc)."""

        self_pipe_rebuilds = 0
        _rebuilt_at = -REBUILD_GAP

        def _loop_self_reading(self, f=None):
            if f is not None and f is self._self_reading_future and _read_ended(f):
                self._self_reading_future = None
                self._rebuild_self_pipe()
                return
            super()._loop_self_reading(f)

        def _rebuild_self_pipe(self):
            if self.is_closed() or self._ssock is None:
                return
            now = time.monotonic()
            if now - self._rebuilt_at < REBUILD_GAP:   # the last pair died at once too: wait, never spin
                self.call_later(REBUILD_GAP, self._rebuild_self_pipe)
                return
            self._rebuilt_at = now
            try:
                ssock, csock = socket.socketpair()
            except OSError:
                self.call_later(REBUILD_GAP, self._rebuild_self_pipe)   # the timer wakes the loop meanwhile
                return
            ssock.setblocking(False)
            csock.setblocking(False)
            old = (self._ssock, self._csock)
            self._ssock, self._csock = ssock, csock   # a thread's _write_to_self reads _csock once
            for sock in old:
                try:
                    sock.close()
                except OSError:
                    pass
            if threading.current_thread() is threading.main_thread():
                try:
                    signal.set_wakeup_fd(csock.fileno())
                except (ValueError, OSError):
                    pass
            self.self_pipe_rebuilds += 1
            if self.self_pipe_rebuilds == 1:
                print("reagentlive: the event loop's self-pipe closed (a loopback filter?); rebuilt it",
                      file=sys.stderr, flush=True)
            self._loop_self_reading()
else:  # pragma: no cover - the agent and its pipes are Windows-only
    Loop = asyncio.SelectorEventLoop


def run(main):
    """Runs a coroutine to its end on a fresh `Loop`."""
    with asyncio.Runner(loop_factory=Loop) as runner:
        return runner.run(main)


SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 0x102

if sys.platform == 'win32':
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
else:  # pragma: no cover
    _k32 = None


class ParentWatch:
    """The process that started this one, held open from the start. `alive` is None when there is none to
    watch (it could not be opened, or had already exited: a launcher that does not wait), so nothing is
    ended for it."""

    def __init__(self, pid: int | None = None):
        self.pid = os.getppid() if pid is None else pid
        self._handle = _k32.OpenProcess(SYNCHRONIZE, False, self.pid) if _k32 is not None and self.pid else None
        if self._handle and not self.alive:
            self.close()

    @property
    def alive(self) -> bool | None:
        if not self._handle:
            return None
        return _k32.WaitForSingleObject(self._handle, 0) == WAIT_TIMEOUT

    async def wait_gone(self, poll: float = PARENT_POLL):
        """Returns once the parent has exited; never, when there is none to watch."""
        if not self._handle:
            await asyncio.Event().wait()
        while self.alive:
            await asyncio.sleep(poll)

    def close(self):
        if self._handle:
            _k32.CloseHandle(self._handle)
            self._handle = None

    def __del__(self):
        self.close()


__all__ = ['Loop', 'ParentWatch', 'run']
