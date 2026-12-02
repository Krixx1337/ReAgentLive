"""Image snapshots and range captures through the agent's posted copies.

`copy_image` copies one loaded module, window by window (`mem.copy_image`),
into a flat file whose offset is the RVA, with a JSON sidecar holding the
module's key (name, base, size, PE timestamp) and the unreadable ranges.
Windows are bounded (`WINDOW`) and several are in flight at once
(`IN_FLIGHT`): the agent copies one at a time and queues the next while
the last is sent, and each lands straight in the file.

The snapshot cache (`SnapshotCache`, in `<home>/snapshots/`) is that folder
shared by every client process and every later injection into the same
game process: one file pair per build key, `<module>-<timestamp>-<size>-<base>`.

- **Never in place:** a pair is written to temporaries and published with a
  rename that refuses an existing name (Windows `MoveFileEx` without
  `REPLACE_EXISTING`), image first, sidecar last: the sidecar is the commit
  mark. Two clients that miss at once both stream; the one whose image rename
  fails drops its copy and takes the winner's once its sidecar lands.
- **Kept:** the newest two per module by last use (a reuse touches the
  sidecar); a third evicts the oldest, sidecar first. Each launch loads the
  image at a new base, so each launch's first code verb adds one, and the
  oldest goes. The one a capture fixture was taken from
  (`<home>/fixtures/<module>-<timestamp>-<size>.capture`, at the base its
  meta names) is pinned beside them. The helper maps snapshots sharing
  delete, so an evicted file it still has open goes away under it and its
  next request says `unavailable`. The helper's `<stem>.seeds` (its seed
  scan, keyed by the snapshot's bytes and holes) goes with the pair.

`copy_range` copies one range (`mem.copy`) the same way, for the live bytes a
code verb sends; `copy_ranges` copies several into one capture file: what a
chunk names (the pages a module reads, say), saved for tests.

**Holes fill in place.** A target may keep code pages no-access until it runs
them, so a snapshot holds holes that become readable later. `refresh` asks
which hole pages are readable now (`mem.regions`, off the tick), copies them
(`mem.copy`, off the tick, at most `REFRESH_CAP` a call) and writes them into
the image file at their offsets, then replaces the sidecar with the holes
left, under the snapshot's file lock (`<stem>.lock`). Readable bytes are never
rewritten, and a reader holding the old sidecar never reads a hole's bytes as
data, so this is safe beside the helper and other clients; the helper reopens
a snapshot whose sidecar changed. A file another process holds without sharing
write (an older helper) cannot be written: the filled bytes then go to that
one call as live ranges.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field

import msgpack

from ..paths import under

WINDOW = 1 << 20          # bounds the bytes copied into a Lua string in one tick
IN_FLIGHT = 3             # windows asked for at once: one copying, the next queued, the last being sent
HEADROOM = 64 << 10       # max_bytes over the window: the envelope and the unreadable list
KEEP = 2                  # snapshots kept per module
COMMIT_WAIT = 5.0         # a sidecar another client is about to publish; past it, its image is an orphan
PART_AGE = 3600.0         # a temporary older than this is a crashed copy's
CAPTURE_FORMAT = 'reagentlive-capture-1'
SIDECAR_FORMAT = 'flat, file offset = RVA; unreadable (rva, length) pairs read as zero'

REFRESH_CAP = 64 << 20    # hole bytes one refresh copies at most; the rest waits for the next
LOCK_SECONDS = 10.0       # a snapshot's file lock, at most (then the filled bytes go live for one call)
READABLE_RUNS = '''local from, to = ...
local out, at = {}, from
while at do
  local regions, next = mem.regions{at, to, 4096}
  for _, r in ipairs(regions) do
    if r.readable then out[#out + 1] = r.base; out[#out + 1] = r.size end
  end
  at = next
end
return out'''
COPY_IMAGE = 'local module, offset, n = ...\nreturn mem.copy_image{module, offset, n}'
COPY_RANGE = 'local a, n = ...\nreturn mem.copy{a, n}'
# A module's build key from its headers, on one tick (a posted copy takes two): all a reuse needs.
IMAGE_KEY = """local m = ...
local hit
for _, x in ipairs(mem.modules()) do
  if x.base == m or string.lower(x.name) == string.lower(tostring(m)) then hit = x break end
end
if not hit then error('no loaded module ' .. tostring(m), 0) end
local pe = mem.u32(hit.base + 0x3c)
return {module = hit.name, base = hit.base, size = mem.u32(hit.base + pe + 0x50), timestamp = mem.u32(hit.base + pe + 8)}"""


@dataclass
class Snapshot:
    path: str             # the flat image, offset = RVA
    meta_path: str        # the sidecar: key and unreadable ranges
    module: str
    base: int
    size: int
    timestamp: int
    unreadable: list[tuple[int, int]] = field(default_factory=list)   # (rva, length)
    reused: bool = False
    calls: int = 0
    seconds: float = 0.0

    @property
    def key(self) -> str:
        """The build key (no base): what a later per-build index is found by."""
        return build_key(self.module, self.timestamp, self.size)


def build_key(module: str, timestamp: int, size: int) -> str:
    """A module build's key, `<module>-<timestamp>-<image size>` (no base): the per-build files beside the
    snapshots (the SDK dump) are named by it."""
    return f'{module.lower()}-{timestamp:08x}-{size:x}'


class CopyFailed(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(f'{kind}: {message}')
        self.kind, self.message = kind, message


def _value(outcome):
    if not outcome.ok:
        error = outcome.envelope.get('error') or {}
        raise CopyFailed(error.get('kind', 'agent'), error.get('message', ''))
    return outcome.envelope.get('value')


def _pairs(flat) -> list[tuple[int, int]]:
    flat = list(flat or [])
    return [(flat[i] & 0xFFFFFFFFFFFFFFFF, flat[i + 1]) for i in range(0, len(flat) - 1, 2)]


def _stem(module: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]', '_', module) or 'module'


def snapshot_name(module: str, timestamp: int, size: int, base: int) -> str:
    return f'{_stem(module)}-{timestamp:08x}-{size:x}-{base & 0xFFFFFFFFFFFFFFFF:x}'


def default_directory() -> str:
    return under('snapshots')


def _unlink(path: str) -> bool:
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _publish(temp: str, path: str) -> bool:
    """Renames `temp` to `path` unless `path` exists (False then; `temp` is left for the caller)."""
    try:
        os.rename(temp, path)   # Windows: refuses an existing destination
        return True
    except FileExistsError:
        return False


def _write_atomic(path: str, data: bytes):
    directory = os.path.dirname(os.path.abspath(path))
    handle, temp = tempfile.mkstemp(prefix='.part-', dir=directory)
    try:
        with os.fdopen(handle, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        _unlink(temp)
        raise


async def _windows(client, chunk: str, args, start: int, size: int, land, *, window: int, in_flight: int,
                   timeout: float) -> int:
    """Asks for [start, size) in windows, `in_flight` at once; `land(offset, value)` gets each answer as it
    comes. The first failure cancels the rest and raises. Returns the calls made."""
    gate = asyncio.Semaphore(max(1, in_flight))
    calls = 0

    async def one(offset: int):
        nonlocal calls
        n = min(window, size - offset)
        async with gate:
            outcome = await client.run(chunk=chunk, args=args(offset, n), timeout=timeout, max_bytes=n + HEADROOM)
            calls += 1
            land(offset, n, _value(outcome))
    try:
        async with asyncio.TaskGroup() as group:
            for offset in range(start, size, window):
                group.create_task(one(offset))
    except* CopyFailed as failures:
        raise failures.exceptions[0] from None
    return calls


def _read_meta(meta_path: str) -> dict | None:
    try:
        with open(meta_path, encoding='utf-8') as handle:
            meta = json.load(handle)
        return meta if isinstance(meta, dict) else None
    except (OSError, ValueError):
        return None


def _existing(image_path: str, meta_path: str, base: int, size: int, timestamp: int) -> Snapshot | None:
    """The published snapshot for this key, or None; a broken one is discarded."""
    if not os.path.exists(meta_path):
        return None
    meta = _read_meta(meta_path)
    try:
        good = (meta is not None and (meta.get('base'), meta.get('size'), meta.get('timestamp')) == (base, size, timestamp)
                and os.path.getsize(image_path) == size)
    except OSError:
        good = False
    if not good:
        _unlink(meta_path)
        _unlink(image_path)
        _unlink(os.path.splitext(image_path)[0] + '.seeds')
        return None
    try:
        os.utime(meta_path)   # last use: eviction keeps the newest
    except OSError:
        pass
    return Snapshot(image_path, meta_path, meta['module'], base, size, timestamp,
                    [tuple(pair) for pair in meta.get('unreadable', [])], reused=True)


async def copy_image(client, module, directory: str | None = None, *, window: int = WINDOW, in_flight: int = IN_FLIGHT,
                     timeout: float = 60.0) -> Snapshot:
    """One snapshot of `module` (a name or a base) in `directory` (the cache's), reused when one for its key is
    published there; raises CopyFailed with the agent's kind."""
    started = time.monotonic()
    directory = directory or default_directory()
    os.makedirs(directory, exist_ok=True)
    first = _value(await client.run(chunk=IMAGE_KEY, args=[module], timeout=timeout))
    base, size, timestamp, name = first['base'], first['size'], first['timestamp'], first['module']
    stem = os.path.join(directory, snapshot_name(name, timestamp, size, base))
    image_path, meta_path = stem + '.img', stem + '.json'
    found = _existing(image_path, meta_path, base, size, timestamp)
    if found is None and os.path.exists(image_path) and not os.path.exists(meta_path):
        found = await _await_commit(image_path, meta_path, base, size, timestamp)
    if found is not None:
        found.calls, found.seconds = 1, time.monotonic() - started
        return found
    unreadable: list[tuple[int, int]] = []
    temp = os.path.join(directory, f'.part-{secrets.token_hex(6)}.img')
    try:
        with open(temp, 'w+b') as out:
            out.truncate(size)

            def land(offset, n, part):
                if (part['base'], part['size'], part['timestamp']) != (base, size, timestamp):
                    raise CopyFailed('stale_ref', f'{name} changed while it was copied (base, size or timestamp)')
                data = part['bytes']
                if part['offset'] != offset or len(data) != n:
                    raise CopyFailed('agent', f'window at {offset:#x}: got {len(data)} bytes at {part["offset"]:#x}')
                out.seek(offset)
                out.write(data)
                unreadable.extend((a - base, length) for a, length in _pairs(part.get('unreadable')))
            calls = 1 + await _windows(client, COPY_IMAGE, lambda offset, n: [base, offset, n], 0, size, land,
                                       window=window, in_flight=in_flight, timeout=timeout)
            out.flush()
            os.fsync(out.fileno())
        unreadable.sort()
        meta = {'module': name, 'base': base, 'size': size, 'timestamp': timestamp,
                'unreadable': [list(pair) for pair in unreadable], 'format': SIDECAR_FORMAT,
                'copied': dt.datetime.now().astimezone().isoformat(timespec='seconds')}
        if not _publish(temp, image_path):
            # Another client published this key's image first: its sidecar describes it, not ours.
            _unlink(temp)
            found = await _await_commit(image_path, meta_path, base, size, timestamp)
            if found is None:
                raise CopyFailed('agent', f'{image_path} was published by another client without its sidecar')
            found.calls, found.seconds = calls, time.monotonic() - started
            return found
        _write_atomic(meta_path, json.dumps(meta, indent=1).encode('utf-8'))
    except BaseException:
        _unlink(temp)
        raise
    return Snapshot(image_path, meta_path, name, base, size, timestamp, unreadable, calls=calls,
                    seconds=time.monotonic() - started)


async def _await_commit(image_path: str, meta_path: str, base: int, size: int, timestamp: int) -> Snapshot | None:
    """An image published without its sidecar yet: the sidecar another client is about to rename in, or an
    orphan (its client died between the renames), which is removed. None when it was an orphan."""
    while True:
        found = _existing(image_path, meta_path, base, size, timestamp)
        if found is not None:
            return found
        try:
            age = time.time() - os.path.getmtime(image_path)
        except OSError:
            return None
        if age > COMMIT_WAIT:
            _unlink(image_path)
            return None
        await asyncio.sleep(0.05)


def _merged(ranges) -> list[tuple[int, int]]:
    """(start, end) ranges sorted and merged where they touch."""
    out: list[list[int]] = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(start, end) for start, end in out]


def _minus(ranges, cuts) -> list[tuple[int, int]]:
    """(start, end) ranges less the (start, end) cuts."""
    cuts = _merged(cuts)
    out = []
    for start, end in _merged(ranges):
        for cut_start, cut_end in cuts:
            if cut_end <= start or cut_start >= end:
                continue
            if cut_start > start:
                out.append((start, cut_start))
            start = max(start, cut_end)
            if start >= end:
                break
        if start < end:
            out.append((start, end))
    return out


def _intersect(ranges, others) -> list[tuple[int, int]]:
    others = _merged(others)
    out = []
    for start, end in _merged(ranges):
        for other_start, other_end in others:
            lo, hi = max(start, other_start), min(end, other_end)
            if lo < hi:
                out.append((lo, hi))
    return out


@dataclass
class Refresh:
    filled: int = 0                  # hole bytes readable now and filled in
    left: int = 0                    # hole bytes still unreadable
    capped: bool = False             # REFRESH_CAP left some readable holes for the next refresh
    live: list[dict] = field(default_factory=list)   # [{address, bytes}] not written (file held): this call's live bytes
    why: str = ''                    # why they were not written


async def refresh(client, snapshot: Snapshot, *, cap: int = REFRESH_CAP, timeout: float = 60.0) -> Refresh:
    """Fills the snapshot's holes the target can read now (the module docstring); updates `snapshot.unreadable`."""
    base = snapshot.base
    holes = _merged((base + rva, base + rva + length) for rva, length in snapshot.unreadable)
    out = Refresh(left=sum(end - start for start, end in holes))
    if not holes:
        return out
    flat = _value(await client.run(chunk=READABLE_RUNS, args=[holes[0][0], holes[-1][1]], timeout=timeout))
    readable = [(flat[i], flat[i] + flat[i + 1]) for i in range(0, len(flat or []) - 1, 2)]
    wanted = _intersect(holes, readable)
    pieces: list[tuple[int, bytes]] = []
    taken = 0
    for start, end in wanted:
        if taken >= cap:
            out.capped = True
            break
        end = min(end, start + cap - taken)
        data, unreadable = await copy_range(client, start, end - start, timeout=timeout)
        taken += end - start
        for lo, hi in _minus([(start, end)], [(a, a + n) for a, n in unreadable]):
            pieces.append((lo, data[lo - start:hi - start]))
    if not pieces:
        return out
    filled = [(address, address + len(data)) for address, data in pieces]
    stem = snapshot.meta_path[:-len('.json')]
    from ..ida_store import LockTimeout, lock_file   # a plain file lock; no import cycle at load
    try:
        with lock_file(stem + '.lock', LOCK_SECONDS):
            meta = _read_meta(snapshot.meta_path)
            if meta is None:
                raise OSError(f'{snapshot.meta_path} is gone (evicted)')
            with open(snapshot.path, 'r+b') as image:
                for address, data in pieces:
                    image.seek(address - base)
                    image.write(data)
                image.flush()
                os.fsync(image.fileno())
            now = _minus(((base + rva, base + rva + n) for rva, n in meta.get('unreadable', [])), filled)
            meta['unreadable'] = [[start - base, end - start] for start, end in now]
            meta['filled'] = dt.datetime.now().astimezone().isoformat(timespec='seconds')
            _write_atomic(snapshot.meta_path, json.dumps(meta, indent=1).encode('utf-8'))
    except (OSError, LockTimeout) as error:
        out.live = [{'address': address, 'bytes': data} for address, data in pieces]
        out.why = str(error)
    if not out.live:
        snapshot.unreadable = [(start - base, end - start) for start, end in now]
    out.filled = sum(len(data) for _, data in pieces)
    out.left = sum(end - start for start, end in _minus(holes, filled))
    return out


def discard(snapshot: Snapshot):
    """Removes a snapshot (sidecar first, so it is never served half): the helper refused it."""
    _unlink(snapshot.meta_path)
    _unlink(snapshot.path)
    _unlink(os.path.splitext(snapshot.path)[0] + '.seeds')


_KEYED = re.compile(r'^(?P<stem>.+)-(?P<timestamp>[0-9a-f]{8})-(?P<size>[0-9a-f]+)-(?P<base>[0-9a-f]+)\.json$')


def _fixture_base(path: str) -> int | None:
    """The base a capture fixture was taken at (its meta, read without the ranges), or None."""
    try:
        with open(path, 'rb') as handle:
            unpacker = msgpack.Unpacker(handle, raw=False, strict_map_key=False)
            for _ in range(unpacker.read_map_header()):
                if unpacker.unpack() == 'meta':
                    base = unpacker.unpack().get('base')
                    return base & 0xFFFFFFFFFFFFFFFF if isinstance(base, int) else None
                unpacker.skip()
    except (OSError, ValueError, AttributeError, msgpack.UnpackException):
        pass
    return None


def evict(directory: str, module: str, *, keep: int = KEEP, fixtures: str | None = None) -> list[str]:
    """Keeps the newest `keep` snapshots of `module` (by last use) and removes the rest, and this module's
    orphan images and old temporaries; the snapshot a capture fixture was taken from (its build and base) is
    pinned. Returns the stems removed. A file that will not go (another process holds it without sharing delete) stays for next time."""
    stem = _stem(module)
    fixtures = fixtures if fixtures is not None else os.path.join(os.path.dirname(os.path.abspath(directory)), 'fixtures')
    now = time.time()
    found = []
    pins: dict[str, int | None] = {}
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    for name in names:
        path = os.path.join(directory, name)
        if name.startswith('.part-'):
            try:
                if now - os.path.getmtime(path) > PART_AGE:
                    _unlink(path)
            except OSError:
                pass
            continue
        if name.lower().startswith(stem.lower() + '-') and name.endswith('.img') and \
                not os.path.exists(path[:-4] + '.json'):
            try:
                if now - os.path.getmtime(path) > COMMIT_WAIT:
                    _unlink(path)
            except OSError:
                pass
            continue
        match = _KEYED.match(name)
        if not match or match['stem'].lower() != stem.lower():
            continue
        fixture = os.path.join(fixtures, f'{match["stem"]}-{match["timestamp"]}-{match["size"]}.capture')
        if fixture not in pins:
            pins[fixture] = _fixture_base(fixture)
        if pins[fixture] == int(match['base'], 16):
            continue
        try:
            found.append((os.path.getmtime(path), path[:-5]))
        except OSError:
            pass
    removed = []
    for _, old in sorted(found, reverse=True)[keep:]:
        if _unlink(old + '.json'):
            _unlink(old + '.img')
            _unlink(old + '.lock')
            _unlink(old + '.seeds')
            removed.append(os.path.basename(old))
    return removed


class SnapshotCache:
    """The snapshot folder of one client process: a snapshot per build key, streamed on a miss, then the
    oldest past `keep` evicted. One stream per module at a time within the process."""

    def __init__(self, directory: str | None = None, *, keep: int = KEEP, window: int = WINDOW,
                 in_flight: int = IN_FLIGHT, timeout: float = 60.0):
        self.directory = directory or default_directory()
        self.keep, self.window, self.in_flight, self.timeout = keep, window, in_flight, timeout
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, client, module) -> Snapshot:
        lock = self._locks.setdefault(str(module).lower(), asyncio.Lock())
        async with lock:
            snapshot = await copy_image(client, module, self.directory, window=self.window, in_flight=self.in_flight,
                                        timeout=self.timeout)
            if not snapshot.reused:
                evict(self.directory, snapshot.module, keep=self.keep)
            return snapshot

    def discard(self, snapshot: Snapshot):
        discard(snapshot)


async def copy_range(client, address: int, length: int, *, window: int = WINDOW, in_flight: int = IN_FLIGHT,
                     timeout: float = 60.0) -> tuple[bytes, list[tuple[int, int]]]:
    """`length` bytes at `address` (unreadable pages zero) and the unreadable (address, length) pairs."""
    data = bytearray(length)
    unreadable: list[tuple[int, int]] = []

    def land(offset, n, part):
        got = part['bytes']
        if len(got) != n:
            raise CopyFailed('agent', f'range at {address + offset:#x}: got {len(got)} bytes of {n}')
        data[offset:offset + n] = got
        unreadable.extend(_pairs(part.get('unreadable')))
    await _windows(client, COPY_RANGE, lambda offset, n: [address + offset, n], 0, length, land, window=window,
                   in_flight=in_flight, timeout=timeout)
    return bytes(data), sorted(unreadable)


async def copy_ranges(client, ranges, path: str, *, window: int = 1 << 20, timeout: float = 30.0,
                      meta: dict | None = None) -> dict:
    """Copies each `(address, length[, what])` into one capture file (MessagePack: `{format, meta, ranges: [{a,
    bytes, unreadable[, what]}]}`, unreadable as (address, length) pairs) and returns its summary. A window the
    target could not read at all is left out (`empty` counts them): it holds nothing a test could read, and
    mapping its address back could only collide with the reading process's own memory."""
    out = []
    copied = unreadable_bytes = calls = empty = 0
    for address, length, *rest in ranges:
        done = 0
        while done < length:
            n = min(window, length - done)
            part = _value(await client.run(chunk=COPY_RANGE, args=[address + done, n], timeout=timeout,
                                           max_bytes=n + HEADROOM))
            calls += 1
            pairs = _pairs(part.get('unreadable'))
            lost = sum(length for _, length in pairs)
            if lost >= len(part['bytes']):
                empty += 1
            else:
                record = {'a': address + done, 'bytes': part['bytes'], 'unreadable': [list(p) for p in pairs]}
                if rest:
                    record['what'] = rest[0]
                out.append(record)
                copied += len(part['bytes'])
                unreadable_bytes += lost
            done += n
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    _write_atomic(path, msgpack.packb({'format': CAPTURE_FORMAT, 'meta': meta or {}, 'ranges': out},
                                      use_bin_type=True))
    return {'path': path, 'ranges': len(out), 'bytes': copied, 'unreadable_bytes': unreadable_bytes, 'empty': empty,
            'calls': calls}


def read_capture(path: str) -> dict:
    with open(path, 'rb') as handle:
        capture = msgpack.unpackb(handle.read(), raw=False, strict_map_key=False)
    if capture.get('format') != CAPTURE_FORMAT:
        raise ValueError(f'{path} is not a {CAPTURE_FORMAT} file')
    return capture


__all__ = ['CAPTURE_FORMAT', 'COPY_IMAGE', 'COPY_RANGE', 'IMAGE_KEY', 'READABLE_RUNS', 'REFRESH_CAP', 'CopyFailed',
           'IN_FLIGHT', 'KEEP', 'Refresh', 'Snapshot', 'SnapshotCache', 'WINDOW', 'copy_image', 'copy_range',
           'copy_ranges', 'default_directory', 'discard', 'evict', 'read_capture', 'refresh', 'snapshot_name']
