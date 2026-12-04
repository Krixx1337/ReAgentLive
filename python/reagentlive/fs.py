"""Files every writer shares: a whole-file replace and a file lock. Plain Python, standard library only (IDA's
side imports it too).

- `write_atomic(path, data)`: bytes (or text, as UTF-8 with its newlines as given) into a temporary file beside
  `path`, flushed to disk, then renamed over it: a reader sees the old file or the new one, never a part.
- `lock_file(path, timeout)`: an exclusive OS byte-range lock on `path` (made if missing) for a `with` block, or
  LockTimeout past `timeout` seconds (each caller has its own). A crashed holder releases it with its process.
  Two handles conflict even in one process, so two agents in one process exclude each other too.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
import time


class LockTimeout(Exception):
    """A lock not taken within its timeout: its holder is slow or hung."""


def write_atomic(path: str, data: bytes | str):
    """Replaces `path` whole (its folder made if missing); the temporary file is removed on any failure."""
    path = os.path.abspath(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix='.part-', dir=directory)
    try:
        with os.fdopen(handle, 'wb') as out:
            out.write(data.encode('utf-8') if isinstance(data, str) else data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _try_lock(handle) -> bool:
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle):
    with contextlib.suppress(OSError):
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def lock_file(path: str, timeout: float):
    """Holds an exclusive lock on the file `path` (made if missing) for the block; LockTimeout past `timeout`
    seconds."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    handle = open(path, 'a+b')
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise LockTimeout(f'{path} held by another writer for {timeout:g} s')
            time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


__all__ = ['LockTimeout', 'lock_file', 'write_atomic']
