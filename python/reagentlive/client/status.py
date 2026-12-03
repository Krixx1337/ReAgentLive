"""The status section, read-only through ctypes (`src/reagentlive/agent/status.h`).

`Local\\<prefix>-<pid>`, 360 bytes, written by the live agent's tick. The
header (magic, protocol major, generation, agent id, endpoint, registry hash,
build) is read as a seqlock: magic and generation, the fields, then magic and
generation again, retrying while a takeover writes. The tick fields (the
counter, the last tick's kind and times) change every tick and are read whole,
with no retry. Every field is naturally aligned, so each load is one x64 load,
which is an acquire on x64. A view also maps the agent's board (`reagentlive.board`)
and holds it, as it holds the status section.

`agents()` finds every live agent by listing the session's named sections (the status sections are its
discovery: the board is never needed).
"""
from __future__ import annotations

import ctypes
import ntpath
import struct
import sys
from ctypes import wintypes
from dataclasses import dataclass

MAGIC = 0x32764C52          # "RLv2"
PROTOCOL_MAJOR = 2
SECTION_BYTES = 360
FORCED = 1
TICK_KINDS = {0: 'none', 1: 'engine', 2: 'other'}
ARMED_MS = 2000             # an engine tick this recent: the game tick is armed (targets, the console)

# Offsets in StatusSection (status.h); the static_assert there pins the size.
_MAGIC, _MAJOR, _SIZE, _PID, _GENERATION, _AGENT, _STOP, _ACK, _KIND = 0, 4, 6, 8, 12, 16, 20, 24, 28
_HASH, _TICK, _TICK_MS, _ENGINE_MS, _FLAGS, _LIVE_S = 32, 40, 48, 56, 64, 68
_BUILD, _BUILD_BYTES, _ENDPOINT, _ENDPOINT_BYTES, _IMAGES, _IMAGE_COUNT = 72, 64, 136, 96, 232, 8

FILE_MAP_READ = 0x0004
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WAIT_TIMEOUT = 0x102
MEM_COMMIT = 0x1000


class _MemoryInfo(ctypes.Structure):
    """MEMORY_BASIC_INFORMATION (64-bit)."""
    _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                ('AllocationProtect', wintypes.DWORD), ('PartitionId', wintypes.WORD), ('RegionSize', ctypes.c_size_t),
                ('State', wintypes.DWORD), ('Protect', wintypes.DWORD), ('Type', wintypes.DWORD)]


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
    _k32.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemoryInfo), ctypes.c_size_t]
    _k32.VirtualQuery.restype = ctypes.c_size_t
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
    _k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.ProcessIdToSessionId.restype = wintypes.BOOL
    _k32.GetCurrentProcessId.restype = wintypes.DWORD
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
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
    live_s: int = 0   # GetTickCount64 / 1000 when this generation went live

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
                            self._text(_ENDPOINT, _ENDPOINT_BYTES), self._u32(_FLAGS), self._u32(_LIVE_S))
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


# Finding every agent: the session's named objects, listed (NtQueryDirectoryObject).
class _UnicodeString(ctypes.Structure):
    _fields_ = [('Length', wintypes.USHORT), ('MaximumLength', wintypes.USHORT), ('Buffer', ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [('Length', wintypes.ULONG), ('RootDirectory', wintypes.HANDLE),
                ('ObjectName', ctypes.POINTER(_UnicodeString)), ('Attributes', wintypes.ULONG),
                ('SecurityDescriptor', ctypes.c_void_p), ('SecurityQualityOfService', ctypes.c_void_p)]


class _DirectoryEntry(ctypes.Structure):
    _fields_ = [('Name', _UnicodeString), ('TypeName', _UnicodeString)]


if sys.platform == 'win32':
    _nt = ctypes.WinDLL('ntdll')
    _nt.NtOpenDirectoryObject.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                          ctypes.POINTER(_ObjectAttributes)]
    _nt.NtOpenDirectoryObject.restype = ctypes.c_long
    _nt.NtQueryDirectoryObject.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, wintypes.BOOLEAN,
                                           wintypes.BOOLEAN, ctypes.POINTER(wintypes.ULONG),
                                           ctypes.POINTER(wintypes.ULONG)]
    _nt.NtQueryDirectoryObject.restype = ctypes.c_long
else:  # pragma: no cover - the agent is Windows-only
    _nt = None

DIRECTORY_QUERY = 0x0001
OBJ_CASE_INSENSITIVE = 0x40
STATUS_MORE_ENTRIES = 0x105


def _named_sections() -> list[str]:
    """Every section name in this logon session's Local namespace. Raises OSError when it cannot be listed."""
    session = wintypes.DWORD()
    if not _k32.ProcessIdToSessionId(_k32.GetCurrentProcessId(), ctypes.byref(session)):
        raise OSError('cannot read this process\'s session id')
    path = f'\\Sessions\\{session.value}\\BaseNamedObjects' if session.value else '\\BaseNamedObjects'
    text = ctypes.create_unicode_buffer(path)
    name = _UnicodeString(len(path) * 2, len(path) * 2 + 2, ctypes.cast(text, ctypes.c_void_p))
    attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), None, ctypes.pointer(name),
                                   OBJ_CASE_INSENSITIVE, None, None)
    directory = wintypes.HANDLE()
    status = _nt.NtOpenDirectoryObject(ctypes.byref(directory), DIRECTORY_QUERY, ctypes.byref(attributes))
    if status < 0:
        raise OSError(f'cannot open {path}: NTSTATUS 0x{status & 0xFFFFFFFF:08x}')
    out, context, length, restart = ctypes.create_string_buffer(1 << 16), wintypes.ULONG(0), wintypes.ULONG(), True
    names = []
    try:
        while True:
            status = _nt.NtQueryDirectoryObject(directory, out, len(out), False, restart, ctypes.byref(context),
                                                ctypes.byref(length))
            restart = False
            if status < 0:
                break   # STATUS_NO_MORE_ENTRIES, or a failure: what was read stands
            entries = ctypes.cast(out, ctypes.POINTER(_DirectoryEntry))
            index = 0
            while entries[index].Name.Length:
                entry = entries[index]
                kind = ctypes.wstring_at(entry.TypeName.Buffer, entry.TypeName.Length // 2)
                if kind == 'Section':
                    names.append(ctypes.wstring_at(entry.Name.Buffer, entry.Name.Length // 2))
                index += 1
            if status != STATUS_MORE_ENTRIES:
                break
    finally:
        _k32.CloseHandle(directory)
    return names


def process_name(pid: int) -> str | None:
    """The process's executable file name, or None when it cannot be read."""
    if _k32 is None:
        return None
    handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        out, length = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not _k32.QueryFullProcessImageNameW(handle, 0, out, ctypes.byref(length)):
            return None
        return ntpath.basename(out.value) or None
    finally:
        _k32.CloseHandle(handle)


def _is_agent(name: str) -> bool:
    """Whether the section `name` (listed, so without `Local\\`) holds an agent's status header: other apps'
    sections can match the name pattern, so the view is read only when it is committed and holds a whole status
    section (a reserved-only or short foreign section must not fault this process)."""
    mapping = _k32.OpenFileMappingW(FILE_MAP_READ, False, 'Local\\' + name)
    if not mapping:
        return False
    try:
        view = _k32.MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, SECTION_BYTES)
        if not view:
            return False
        try:
            info = _MemoryInfo()
            if not _k32.VirtualQuery(view, ctypes.byref(info), ctypes.sizeof(info)) or info.State != MEM_COMMIT or \
                    info.RegionSize < SECTION_BYTES:
                return False
            return ctypes.c_uint32.from_address(view).value == MAGIC
        finally:
            _k32.UnmapViewOfFile(view)
    finally:
        _k32.CloseHandle(mapping)


def agents(prefix: str | None = None, pid: int | None = None) -> list[tuple[str, int]]:
    """Every (prefix, pid) whose status section holds a written header now, sorted: the session's sections named
    `<prefix>-<pid>` (a prefix may hold dashes), each mapped to check its magic. With no prefix: every prefix.
    When the named objects cannot be listed, the processes are scanned for `prefix` (or the default prefix)."""
    found = set()
    try:
        for name in _named_sections():
            head, _, tail = name.rpartition('-')
            if head and tail.isdigit() and (prefix is None or head == prefix) and _is_agent(name):
                found.add((head, int(tail)))
    except OSError:
        from .client import DEFAULT_PREFIX
        scan = prefix or DEFAULT_PREFIX
        for candidate in [pid] if pid is not None else process_ids():
            if _is_agent(f'{scan}-{candidate}'):
                found.add((scan, candidate))
    return sorted((p, n) for p, n in found if pid is None or n == pid)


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
