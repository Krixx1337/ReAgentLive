"""The code helper's supervisor: `reagentlive-code.exe` as a child process of this client.

    helper = Helper()                    # uses REAGENTLIVE_CODE or finds the checkout's helper
    answer = await helper.call('disasm', {'addr': '0x7ff6...'}, modules, live, timeout=60)
    answer['ok'], answer.get('value'), answer.get('error')

- **A hash-named copy runs, never the build's file:** the DLLs beside the helper
  (Rizin's and the VC++ runtime; not the agent's) are copied once per set to
  `<home>\\bin\\reagentlive-libs-<stamp>\\` (the stamp: their names, sizes and
  write times, so a start hashes none of them), and the helper to
  `<home>\\bin\\reagentlive-code-<hash>\\` (the exe's SHA-256 and the stamp) beside
  hard links to that set (copies where a link fails). Each folder is made under a
  temporary name, then a rename that refuses an existing name, so a rebuild never
  meets a locked file and two clients of one build share one copy. Copies of other
  builds are removed when no process runs them.
- **`hello` first:** a helper of another protocol is refused (`helper`).
- **One request at a time,** in order; frames are a 4-byte little-endian length
  and a MessagePack map.
- **Restarted only when its process exits:** a crash (its stderr's last lines are
  the message), or a timeout or a cancelled call, which kill it (its answer would
  arrive for no one). The call that saw it is answered `helper`; the next call
  starts a new one. Every other error answer comes from a helper still serving.
"""
from __future__ import annotations

import asyncio
import collections
import glob
import hashlib
import os
import secrets
import shutil
import struct
import subprocess

import msgpack

from .._resources import source_checkout
from ..client.connection import CallFailed
from ..paths import under

PROTOCOL = 1
HELLO_TIMEOUT = 10.0
EXE = 'reagentlive-code.exe'
_LENGTH = struct.Struct('<I')


def find_helper() -> str:
    """Use `REAGENTLIVE_CODE`, or the checkout's `bin/`."""
    named = os.environ.get('REAGENTLIVE_CODE')
    if named:
        if not os.path.isfile(named):
            raise CallFailed('helper', f'REAGENTLIVE_CODE names {named}, which is not a file')
        return named
    checkout = source_checkout()
    if checkout is not None:
        bundled = checkout / 'bin' / EXE
        if bundled.is_file():
            return str(bundled)
    raise CallFailed('helper', f'set REAGENTLIVE_CODE to the path to {EXE} from your release or development build')


def _libraries(source: str) -> list[str]:
    """The DLLs the helper loads from its own folder: every DLL beside it but the agent's."""
    folder = os.path.dirname(os.path.abspath(source))
    return sorted(path for path in glob.glob(os.path.join(folder, '*.dll'))
                  if not os.path.basename(path).lower().startswith('reagentlive'))


def _publish(folder: str, target: str, fill) -> None:
    """`target` made whole once: `fill(temp)` fills a temporary folder, then a rename that refuses an existing name
    (another client made it first)."""
    if os.path.isdir(target):
        return
    temp = os.path.join(folder, f'.part-{secrets.token_hex(6)}')
    os.makedirs(temp)
    try:
        fill(temp)
        os.rename(temp, target)
    except OSError:
        shutil.rmtree(temp, ignore_errors=True)
        if not os.path.isdir(target):
            raise


def _library_set(libraries: list[str], folder: str) -> str:
    """The DLLs copied once into `<folder>/reagentlive-libs-<stamp>/`, the stamp from their names, sizes and write
    times (no hashing: they change only with a new Rizin or runtime)."""
    stamp = hashlib.sha256()
    for path in libraries:
        info = os.stat(path)
        stamp.update(f'{os.path.basename(path).lower()}|{info.st_size}|{info.st_mtime_ns}\n'.encode())
    target = os.path.join(folder, f'reagentlive-libs-{stamp.hexdigest()[:16]}')

    def fill(temp):
        for path in libraries:
            shutil.copyfile(path, os.path.join(temp, os.path.basename(path)))
    _publish(folder, target, fill)
    return target


def _remove_unused(folder: str, keep: set[str]) -> None:
    """Other builds' copies, where no process runs them. An exe folder: its exe first (refused while a process runs
    it, and then all stays). A library set: renamed away first (refused while one of its DLLs is loaded), then
    deleted; what a running helper still holds stays under the new name for a later call to delete."""
    keep = {os.path.normcase(path) for path in keep}
    found = glob.glob(os.path.join(folder, 'reagentlive-code-*')) + glob.glob(os.path.join(folder, 'reagentlive-libs-*'))
    for old in found:
        if os.path.normcase(old) in keep or not os.path.isdir(old):
            continue
        try:
            if os.path.basename(old).startswith('reagentlive-code-'):
                for name in os.listdir(old):
                    if name.lower().endswith('.exe'):
                        os.unlink(os.path.join(old, name))
            else:
                trash = os.path.join(folder, f'.trash-{secrets.token_hex(6)}')
                os.rename(old, trash)
                old = trash
        except OSError:
            continue
        shutil.rmtree(old, ignore_errors=True)
    for trash in glob.glob(os.path.join(folder, '.trash-*')):
        shutil.rmtree(trash, ignore_errors=True)


def hashed_copy(source: str, folder: str | None = None) -> str:
    """`source` and its DLLs copied to `<folder>/reagentlive-code-<hash>/` once (the DLLs linked from their library
    set); returns the copied exe's path. Another client of another build may remove this build's set or copy as
    unused between the steps (its own start's clean-up): then the whole is made once more."""
    folder = folder or under('bin')
    os.makedirs(folder, exist_ok=True)
    libraries = _libraries(source)
    with open(source, 'rb') as handle:
        exe_digest = hashlib.file_digest(handle, 'sha256').digest()
    for attempt in range(2):
        library_set = _library_set(libraries, folder)
        digest = hashlib.sha256(os.path.basename(library_set).encode() + bytes(1) + exe_digest)
        target = os.path.join(folder, f'reagentlive-code-{digest.hexdigest()[:16]}')
        exe = os.path.join(target, os.path.basename(source))

        def fill(temp):
            shutil.copyfile(source, os.path.join(temp, os.path.basename(source)))
            for path in libraries:
                name = os.path.basename(path)
                try:
                    os.link(os.path.join(library_set, name), os.path.join(temp, name))
                except OSError:
                    shutil.copyfile(os.path.join(library_set, name), os.path.join(temp, name))
        try:
            _publish(folder, target, fill)
        except OSError:
            if attempt:
                raise
            continue
        if os.path.isfile(exe) or attempt:
            break
        shutil.rmtree(target, ignore_errors=True)   # its exe removed under us: made again
    _remove_unused(folder, {target, library_set})
    return exe


class Helper:
    """One helper process for this client, started on the first call."""

    def __init__(self, path: str | None = None, *, folder: str | None = None):
        self.source, self.folder = path, folder
        self.process: asyncio.subprocess.Process | None = None
        self.hello: dict | None = None
        self.starts = 0
        self._stderr: collections.deque[str] = collections.deque(maxlen=20)
        self._drain: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None
        self._next = 1

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    async def _start(self):
        source = self.source or find_helper()
        copy = hashed_copy(source, self.folder)
        self._stderr.clear()
        self.process = await asyncio.create_subprocess_exec(
            copy, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=1 << 20, creationflags=subprocess.CREATE_NO_WINDOW)
        self.starts += 1
        self._drain = asyncio.ensure_future(self._read_stderr(self.process))
        answer = await self._exchange({'id': 0, 'verb': 'hello'}, HELLO_TIMEOUT, 'hello')
        value = answer.get('value') or {}
        if not answer.get('ok') or value.get('helper') != 'reagentlive-code' or value.get('protocol') != PROTOCOL:
            await self._kill()
            raise CallFailed('helper', f'{copy} answered hello with {value or answer.get("error")}; this client '
                                       f'speaks protocol {PROTOCOL}: rebuild the helper with this checkout')
        self.hello = value

    async def _read_stderr(self, process):
        try:
            while line := await process.stderr.readline():
                self._stderr.append(line.decode('utf-8', 'replace').rstrip())
        except (OSError, asyncio.CancelledError):
            pass

    async def _kill(self):
        process, self.process = self.process, None
        if process is None:
            return
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            pass
        if self._drain is not None:
            try:
                await asyncio.wait_for(self._drain, 1)
            except (TimeoutError, asyncio.CancelledError):
                pass

    async def _why_stopped(self, process) -> str:
        try:
            code = await asyncio.wait_for(process.wait(), 2)
        except TimeoutError:
            code = None
        if self._drain is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._drain), 1)
            except (TimeoutError, asyncio.CancelledError):
                pass
        said = ' / '.join(self._stderr) or 'nothing on stderr'
        return f'the helper stopped (exit code {code}: {said})'

    async def _exchange(self, request: dict, timeout: float | None, verb: str) -> dict:
        process = self.process
        body = msgpack.packb(request, use_bin_type=True)
        try:
            process.stdin.write(_LENGTH.pack(len(body)) + body)
            await process.stdin.drain()

            async def answer():
                length, = _LENGTH.unpack(await process.stdout.readexactly(4))
                return await process.stdout.readexactly(length)
            raw = await asyncio.wait_for(answer(), timeout)
        except TimeoutError:
            await self._kill()
            raise CallFailed('helper', f'{verb}: no answer within {timeout:g} s; the helper was stopped and starts '
                                       'again on the next call') from None
        except (asyncio.IncompleteReadError, ConnectionError, BrokenPipeError, OSError):
            why = await self._why_stopped(process)
            await self._kill()
            raise CallFailed('helper', f'{verb}: {why}; it starts again on the next call') from None
        except asyncio.CancelledError:
            await self._kill()   # its answer would come to no one, and the next request would read it
            raise
        try:
            decoded = msgpack.unpackb(raw, raw=False, strict_map_key=False)
        except Exception as error:   # noqa: BLE001 - a broken answer: the stream cannot be trusted further
            await self._kill()
            raise CallFailed('helper', f'{verb}: the helper sent an answer that does not decode ({error})') from None
        if not isinstance(decoded, dict) or decoded.get('id') != request.get('id'):
            await self._kill()
            raise CallFailed('helper', f'{verb}: the helper answered another request ({str(decoded)[:200]})')
        return decoded

    async def call(self, verb: str, args: dict, modules: list[dict], live: list[dict] | None = None, *,
                   timeout: float | None = None) -> dict:
        """The helper's answer `{id, ok, value | error: {kind, reason, message}}`; raises CallFailed('helper')
        when it crashed, timed out (None: no bound) or could not start."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not self.running:
                await self._kill()
                await self._start()
            request_id, self._next = self._next, self._next + 1
            request = {'id': request_id, 'verb': verb, 'args': args, 'modules': modules, 'live': live or []}
            return await self._exchange(request, timeout, verb)

    async def close(self):
        """Ends the helper: stdin closed (it exits 0), else killed."""
        process = self.process
        if process is None:
            return
        if process.returncode is None:
            try:
                process.stdin.close()
                await asyncio.wait_for(process.wait(), 5)
            except (TimeoutError, OSError):
                pass
        await self._kill()


__all__ = ['Helper', 'PROTOCOL', 'find_helper', 'hashed_copy']
