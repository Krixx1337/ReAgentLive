"""The status section, read-only through ctypes (`src/reagentlive/agent/status.h`).

`Local\\<prefix>-<pid>`, 360 bytes, written by the live agent's tick. The
header (magic, protocol major, generation, agent id, endpoint, registry hash,
build) is read as a seqlock: magic and generation, the fields, then magic and
generation again, retrying while a takeover writes. The tick fields (the
counter, the last tick's kind and times) change every tick and are read whole,
with no retry. Every field is naturally aligned, so each load is one x64 load,
which is an acquire on x64. A view also maps the agent's board (`reagentlive.board`)
and holds it, as it holds the status section.
"""
from __future__ import annotations

import ctypes
import struct
import sys
from ctypes import wintypes
from dataclasses import dataclass

MAGIC = 0x32764C52          # "RLv2"
PROTOCOL_MAJOR = 1
SECTION_BYTES = 360
FORCED = 1
TICK_KINDS = {0: 'none', 1: 'engine', 2: 'other'}
ARMED_MS = 2000             # an engine tick this recent: the game tick is armed (targets, the console)

# Offsets in StatusSection (status.h); the static_assert there pins the size.
_MAGIC, _MAJOR, _SIZE, _PID, _GENERATION, _AGENT, _STOP, _ACK, _KIND = 0, 4, 6, 8, 12, 16, 20, 24, 28
_HASH, _TICK, _TICK_MS, _ENGINE_MS, _FLAGS = 32, 40, 48, 56, 64
_BUILD, _BUILD_BYTES, _ENDPOINT, _ENDPOINT_BYTES, _IMAGES, _IMAGE_COUNT = 72, 64, 136, 96, 232, 8

FILE_MAP_READ = 0x0004
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WAIT_TIMEOUT = 0x102

if sys.platform == 'win32':
    # Our own WinDLL: argtypes set here never clash with another library's use of
    # ctypes.windll. Pointer-sized results are c_void_p, never the default c_int.
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenFileMappingW.restype = wintypes.HANDLE
    _k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    _k32.MapViewOfFile.restype = ctypes.c_void_p
    _k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    _k32.UnmapViewOfFile.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.K32EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.K32EnumProcesses.restype = wintypes.BOOL
    _k32.GetTickCount64.argtypes = []
    _k32.GetTickCount64.restype = ctypes.c_uint64
else:  # pragma: no cover - the agent is Windows-only
    _k32 = None


class StatusError(Exception):
    """No status section to read, or one this client cannot read (another protocol major)."""


def section_name(prefix: str, pid: int) -> str:
    return f'Local\\{prefix}-{pid}'


def pipe_path(endpoint: str) -> str:
    """The endpoint the status section names, as a pipe path."""
    return '\\\\.\\pipe\\' + endpoint


def tick_count_ms() -> int:
    """GetTickCount64, the clock the section's times use."""
    return int(_k32.GetTickCount64())


@dataclass(frozen=True)
class Header:
    """One generation's fields, read consistently."""
    protocol_major: int
    size: int
    pid: int
    generation: int
    agent_id: int
    registry_hash: int
    build: str
    endpoint: str
    flags: int

    @property
    def forced(self) -> bool:
        return bool(self.flags & FORCED)


@dataclass(frozen=True)
class Ticks:
    """The tick fields, each read whole."""
    tick: int
    kind: str
    last_tick_ms: int
    last_engine_tick_ms: int
    stop_request: int
    stop_ack: int


class StatusView:
    """A read-only view of one process's status section. Holding it keeps the
    section alive after its process exits, so `process_alive` tells the two apart."""

    def __init__(self, prefix: str, pid: int):
        if _k32 is None:
            raise StatusError('the status section needs Windows')
        self.prefix, self.pid, self.name = prefix, pid, section_name(prefix, pid)
        self._view = self._mapping = None
        # The process first: a section can outlive its process while anyone maps it.
        self._process = _k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        self._mapping = _k32.OpenFileMappingW(FILE_MAP_READ, False, self.name)
        if not self._mapping:
            self.close()
            raise StatusError(f'no agent in process {pid}: no section {self.name}')
        if not self._process:
            error = ctypes.get_last_error()
            self.close()
            raise StatusError(f'process {pid} has {self.name} but cannot be opened to check it runs '
                              f'(error {error})')
        self._view = _k32.MapViewOfFile(self._mapping, FILE_MAP_READ, 0, 0, SECTION_BYTES)
        if not self._view:
            error = ctypes.get_last_error()
            self.close()
            raise StatusError(f'cannot map {self.name}: error {error}')
        self._board = None
        self.board_error: str | None = None   # why board() is None: no board, or one of another layout
        self.board()   # held from now on: with released agent handles, clients keep both names alive

    def board(self):
        """The board beside this section (reagentlive.board.BoardView), mapped on first use; None when the
        agent has none (yet)."""
        if self._board is None and self._view:
            from ..board import BoardError, BoardView
            try:
                self._board = BoardView(self.prefix, self.pid)
                self.board_error = None
            except BoardError as error:
                self.board_error = str(error)
                return None
        return self._board

    def close(self):
        if getattr(self, '_board', None) is not None:
            self._board.close()
            self._board = None
        if getattr(self, '_view', None):
            _k32.UnmapViewOfFile(self._view)
            self._view = None
        for name in ('_mapping', '_process'):
            if getattr(self, name, None):
                _k32.CloseHandle(getattr(self, name))
                setattr(self, name, None)

    def __del__(self):
        self.close()

    def _at(self, offset):
        if not self._view:
            raise StatusError(f'{self.name} is closed')
        return self._view + offset

    def _u32(self, offset):
        return ctypes.c_uint32.from_address(self._at(offset)).value

    def _u16(self, offset):
        return ctypes.c_uint16.from_address(self._at(offset)).value

    def _u64(self, offset):
        return ctypes.c_uint64.from_address(self._at(offset)).value

    def _text(self, offset, size):
        raw = ctypes.string_at(self._at(offset), size)
        return raw.split(b'\0', 1)[0].decode('utf-8', 'replace')

    def process_alive(self) -> bool:
        if not self._process:
            return False
        return _k32.WaitForSingleObject(self._process, 0) == WAIT_TIMEOUT

    def header(self, tries: int = 64) -> Header | None:
        """The live generation's header, or None while no agent has written one
        (none yet, or a takeover is writing it: retry)."""
        for _ in range(tries):
            magic, generation = self._u32(_MAGIC), self._u32(_GENERATION)
            if magic != MAGIC:
                return None
            header = Header(self._u16(_MAJOR), self._u16(_SIZE), self._u32(_PID), generation, self._u32(_AGENT),
                            self._u64(_HASH), self._text(_BUILD, _BUILD_BYTES),
                            self._text(_ENDPOINT, _ENDPOINT_BYTES), self._u32(_FLAGS))
            if self._u32(_MAGIC) == MAGIC and self._u32(_GENERATION) == generation:
                return header
        return None

    def ticks(self) -> Ticks:
        return Ticks(self._u64(_TICK), TICK_KINDS.get(self._u32(_KIND), 'none'), self._u64(_TICK_MS),
                     self._u64(_ENGINE_MS), self._u32(_STOP), self._u32(_ACK))

    def tick(self) -> int:
        """The tick counter alone: what stall detection reads."""
        return self._u64(_TICK)

    def images(self) -> list[tuple[int, int]]:
        raw = ctypes.string_at(self._at(_IMAGES), 16 * _IMAGE_COUNT)
        pairs = struct.iter_unpack('<QQ', raw)
        return [(base, size) for base, size in pairs if base]


def check(header: Header, pid: int | None = None):
    """Refuses a section this client cannot speak to, or one that names another process."""
    if pid is not None and header.pid != pid:
        raise StatusError(f'the status section of process {pid} names process {header.pid}')
    if header.protocol_major != PROTOCOL_MAJOR:
        raise StatusError(f'the agent speaks protocol major {header.protocol_major}, this client '
                          f'{PROTOCOL_MAJOR}: rebuild one of them from the same revision')
    if header.size < SECTION_BYTES:
        raise StatusError(f'the status section is {header.size} bytes, under {SECTION_BYTES}')
    if not header.endpoint:
        raise StatusError('the status section names no endpoint')


def process_ids() -> list[int]:
    count = 4096
    while True:
        pids = (wintypes.DWORD * count)()
        used = wintypes.DWORD()
        if not _k32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
            raise StatusError(f'cannot list processes: error {ctypes.get_last_error()}')
        if used.value < ctypes.sizeof(pids):
            return [pid for pid in pids[:used.value // ctypes.sizeof(wintypes.DWORD)] if pid]
        count *= 2


def find(prefix: str, pid: int | None = None) -> StatusView:
    """The status section of `pid`, or of the one process with a live agent
    under `prefix` when no pid is given."""
    if pid is not None:
        return StatusView(prefix, pid)
    found = []
    for candidate in process_ids():
        if candidate == 0:
            continue
        try:
            view = StatusView(prefix, candidate)
        except StatusError:
            continue
        if view.process_alive() and view.header() is not None:
            found.append(view)
        else:
            view.close()
    if not found:
        raise StatusError(f'no agent found: no process has a live section {section_name(prefix, "<pid>")}; '
                          "the target needs the agent DLL injected, which is the user's step (ask them), or "
                          'it is still starting: call again')
    if len(found) > 1:
        pids = ', '.join(str(view.pid) for view in found)
        for view in found:
            view.close()
        raise StatusError(f'agents in several processes ({pids}): name one with a pid')
    return found[0]
