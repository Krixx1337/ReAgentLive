"""The board reader: every running agent's sessions and recent events, read-only, for any frontend.

The agent publishes `Local\\<prefix>-<pid>-board<layout>` beside its status section (the layout:
docs/protocol.md, "The board"); this reader reads layout 4 and names any other it finds. It maps the
board with read access only: no pipe, no connection, no call, no tick share, so reading never disturbs the agent or its clients, and never writes. It returns
plain dataclasses and dicts; frontends (`reagentlive console`, `targets`, `mod_list`, a GUI later) only
render them.

- `BoardView(prefix, pid)`: one board: `header()`, `rows()`, `row(slot)`, `event(seq)`.
- `EventTail`: follows a board's event ring, counting what it lost.
- `agents(prefix=None)`: every (prefix, pid) with a board now (all prefixes when none is given).
- `Watch(prefix=None, pid=None)`: follows every agent: `poll()` gives JSON-ready messages (agent found,
  gone or replaced, events, lost counts) and `snapshot()` the current state of each.
"""
from __future__ import annotations

import ctypes
import ntpath
import struct
import sys
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass, field

from .client import status as status_module
from .client.status import FILE_MAP_READ, StatusError, StatusView

MAGIC = 0x64624C52          # "RLbd"
LAYOUT = 4
ROWS, EVENTS = 16, 256
HEADER_BYTES, ROW_BYTES, EVENT_BYTES = 96, 328, 256
ROWS_AT = HEADER_BYTES
EVENTS_AT = HEADER_BYTES + ROWS * ROW_BYTES
SECTION_BYTES = EVENTS_AT + EVENTS * EVENT_BYTES
_HEADER = struct.Struct('<10IQQQQIIIIQ')       # magic .. events, next, live_ms, lua bytes and cap, budget, mods, cost
_ROW = struct.Struct('<IIQQQQIIIHH64s96sIIQ96s')  # lock, state, owner, calls, ticks, last_tick, costs, strikes,
                                                  # restarts, name, note, overruns, start_us, started_ms, reason
_EVENT = struct.Struct('<IIQQQ64s160s')          # lock, kind, seq, tick, ms, session, text
# 5 and up: a tick mod's session (its name starts with `mod:`) shows its mod's state.
STATES = {1: 'queued', 2: 'running', 3: 'idle', 4: 'closing',
          5: 'starting', 6: 'running', 7: 'waiting', 8: 'paused', 9: 'stopping', 10: 'off'}
KINDS = {1: 'agent', 2: 'call_failed', 3: 'session_open', 4: 'session_close', 5: 'note', 6: 'mod'}
STUCK = 1.0   # seconds a claimed event may stay unwritten before it counts as lost
BOARD_SUFFIX = '-board'   # then the layout's number (layout 2's name had none)


def board_name(prefix: str, pid: int, layout: int = LAYOUT) -> str:
    return f'{status_module.section_name(prefix, pid)}{BOARD_SUFFIX}{layout if layout != 2 else ""}'


def other_layouts(prefix: str, pid: int) -> list[int]:
    """The layouts of the other boards the agent's process has under prefix (2: the unnumbered name), newest
    first; [] when there are none or the named objects cannot be listed."""
    try:
        names = _named_sections()
    except OSError:
        return []
    found = {parsed[2] for parsed in map(_parse, names) if parsed and parsed[:2] == (prefix, pid)}
    found.discard(LAYOUT)
    return sorted(found, reverse=True)


def live_layout(prefix: str, pid: int, generation: int) -> int | None:
    """The other layout whose board the agent of this status generation writes, or None. Every layout keeps
    the header's first words (magic, layout, size, pid, generation), so any reader can tell."""
    for layout in other_layouts(prefix, pid):
        mapping = status_module._k32.OpenFileMappingW(FILE_MAP_READ, False, board_name(prefix, pid, layout))
        if not mapping:
            continue
        try:
            view = status_module._k32.MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 20)
            if not view:
                continue
            try:
                magic, _, _, _, written = struct.unpack('<5I', ctypes.string_at(view, 20))
            finally:
                status_module._k32.UnmapViewOfFile(view)
        finally:
            status_module._k32.CloseHandle(mapping)
        if magic == MAGIC and written == generation:
            return layout
    return None


def layout_message(name: str, layouts: list[int]) -> str:
    """Why there is no board of this reader's layout, when the process has another's."""
    newest = layouts[0]
    side = 'the client' if newest > LAYOUT else 'the agent (re-inject one of this release)'
    return (f'no {name}: the agent writes board layout {newest}, this reader reads layout {LAYOUT}: update {side}')


def _text(raw: bytes) -> str:
    """Target-chosen text: up to the NUL, invalid UTF-8 replaced, control characters as spaces."""
    text = raw.split(b'\0', 1)[0].decode('utf-8', 'replace')
    return ''.join(' ' if ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0 else ch for ch in text)


@dataclass(frozen=True)
class BoardHeader:
    layout: int
    size: int
    pid: int
    generation: int
    agent_id: int
    connections: int
    sessions: int
    rows: int
    events: int
    next: int
    live_ms: int         # GetTickCount64 when this generation went live
    lua_bytes: int       # every session's Lua memory
    lua_cap_bytes: int
    tick_budget_us: int  # the tick's budget for calls
    mods: int            # tick mods listed, any state
    mod_cost_us: int     # their average per-tick costs, summed


@dataclass(frozen=True)
class Row:
    """A named session: its owner connection, calls, ticks its calls ran, per-tick cost and note. A tick
    mod's (`mod:<name>`) also has strikes, restarts, overruns (on_tick slices past its Lua budget: soft, no
    strike), on_start's time (start_us, not in the costs), its start and a reason (why it waits or pauses, or
    its last error when off)."""
    slot: int
    name: str
    state: str
    owner: int
    calls: int
    ticks: int
    last_tick: int
    cost_last_us: int
    cost_avg_us: int
    cost_max_us: int
    note: str
    strikes: int = 0
    restarts: int = 0
    overruns: int = 0
    start_us: int = 0
    started_ms: int = 0
    reason: str = ''

    @property
    def mod(self) -> bool:
        return self.name.startswith('mod:')

    def to_dict(self) -> dict:
        out = asdict(self)
        del out['slot']
        return out


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str
    tick: int
    ms: int        # GetTickCount64
    session: str
    text: str

    def to_dict(self) -> dict:
        return asdict(self)


class BoardError(StatusError):
    """No board to read, or one of another layout."""


@dataclass(frozen=True)
class Busy:
    """A row a writer held through every retry: it is in use, not free; read it again on the next poll."""
    slot: int


class BoardView:
    """One board, mapped read-only. Holding it keeps the section alive after its process exits."""

    def __init__(self, prefix: str, pid: int):
        if status_module._k32 is None:
            raise BoardError('the board needs Windows')
        self.prefix, self.pid, self.name = prefix, pid, board_name(prefix, pid)
        self._view = None
        self.busy = 0   # rows the last rows() found held by a writer through every retry
        self._mapping = status_module._k32.OpenFileMappingW(FILE_MAP_READ, False, self.name)
        if not self._mapping:
            layouts = other_layouts(prefix, pid)
            raise BoardError(layout_message(self.name, layouts) if layouts else f'no board {self.name}')
        self._view = status_module._k32.MapViewOfFile(self._mapping, FILE_MAP_READ, 0, 0, SECTION_BYTES)
        if not self._view:
            error = ctypes.get_last_error()
            self.close()
            raise BoardError(f'cannot map {self.name}: error {error}')

    def close(self):
        if getattr(self, '_view', None):
            status_module._k32.UnmapViewOfFile(self._view)
            self._view = None
        if getattr(self, '_mapping', None):
            status_module._k32.CloseHandle(self._mapping)
            self._mapping = None

    def __del__(self):
        self.close()

    def _at(self, offset: int) -> int:
        if not self._view:
            raise BoardError(f'{self.name} is closed')
        return self._view + offset

    def _u32(self, offset: int) -> int:
        return ctypes.c_uint32.from_address(self._at(offset)).value

    def _u64(self, offset: int) -> int:
        return ctypes.c_uint64.from_address(self._at(offset)).value

    def header(self, tries: int = 64) -> BoardHeader | None:
        """The header, or None while none is written (an agent starting, or a new generation writing it).
        Raises BoardError for another layout."""
        for _ in range(tries):
            magic, generation = self._u32(0), self._u32(16)
            if magic != MAGIC:
                return None
            fields = _HEADER.unpack(ctypes.string_at(self._at(0), _HEADER.size))
            if self._u32(0) != MAGIC or self._u32(16) != generation:
                continue
            header = BoardHeader(*fields[1:17])   # the reserved words dropped
            if header.layout != LAYOUT or header.size < SECTION_BYTES:
                raise BoardError(f'{self.name} has layout {header.layout} ({header.size} bytes); this reader '
                                 f'reads layout {LAYOUT}: update the client or the agent')
            return header
        return None

    def next(self) -> int:
        """The next event's seq."""
        return self._u64(40)

    def row(self, slot: int, tries: int = 64) -> Row | Busy | None:
        """One row read whole (its seqlock), None when free, or Busy when a writer held it through every try."""
        at = ROWS_AT + slot * ROW_BYTES
        for _ in range(tries):
            before = self._u32(at)
            if before & 1:
                continue
            raw = ctypes.string_at(self._at(at), ROW_BYTES)
            if self._u32(at) != before:
                continue
            (_, state, owner, calls, ticks, last_tick, last_us, avg_us, max_us, strikes, restarts, name, note,
             overruns, start_us, started_ms, reason) = _ROW.unpack(raw)
            if not state:
                return None
            return Row(slot, _text(name), STATES.get(state, str(state)), owner, calls, ticks, last_tick, last_us,
                       avg_us, max_us, _text(note), strikes, restarts, overruns, start_us, started_ms, _text(reason))
        return Busy(slot)

    def rows(self) -> list[Row]:
        """Every named session shown, `mod:` sessions first, then by name. A row busy through every retry is
        left out and counted in `busy`."""
        read = [self.row(slot) for slot in range(ROWS)]
        self.busy = sum(isinstance(row, Busy) for row in read)
        found = [row for row in read if isinstance(row, Row)]
        return sorted(found, key=lambda row: (not row.name.startswith('mod:'), row.name))

    def event(self, seq: int) -> tuple[int, Event | None]:
        """(1, the event), (0, None) not written yet, or (-1, None) overwritten: lost."""
        at = EVENTS_AT + (seq % EVENTS) * EVENT_BYTES
        before = self._u32(at)
        if before & 1:
            return 0, None
        raw = ctypes.string_at(self._at(at), EVENT_BYTES)
        if self._u32(at) != before:
            return 0, None
        _, kind, held, tick, ms, session, text = _EVENT.unpack(raw)
        if held == seq:
            return 1, Event(seq, KINDS.get(kind, str(kind)), tick, ms, _text(session), _text(text))
        return (-1, None) if held > seq else (0, None)


class EventTail:
    """Follows one board's ring from `next` (None: from the newest, so only events from now on; seq 0 is
    never an event, so a tail from 0 starts at 1).
    `poll` gives the new events and how many were lost: lapped, or claimed and never written for STUCK s."""

    def __init__(self, next: int | None = None, clock=time.monotonic):
        self.next, self.clock = None if next is None else max(1, next), clock
        self._waiting: tuple[int, float] | None = None

    def poll(self, board) -> tuple[list[Event], int]:
        newest = board.next()
        if self.next is None:
            self.next = newest
        events, lost = [], 0
        if newest > self.next + EVENTS:
            lost += newest - EVENTS - self.next
            self.next = newest - EVENTS
        while self.next < newest:
            got, event = board.event(self.next)
            if got == 0:
                now = self.clock()
                if self._waiting is None or self._waiting[0] != self.next:
                    self._waiting = (self.next, now)
                if now - self._waiting[1] < STUCK:
                    break
                lost += 1
            elif got > 0:
                events.append(event)
            else:
                lost += 1
            self.next += 1
        return events, lost


# Finding every board: the session's named objects, listed (NtQueryDirectoryObject).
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
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.ProcessIdToSessionId.restype = wintypes.BOOL
    _k32.GetCurrentProcessId.restype = wintypes.DWORD
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
else:  # pragma: no cover - the agent is Windows-only
    _nt = _k32 = None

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
        status_module._k32.CloseHandle(directory)
    return names


def process_name(pid: int) -> str | None:
    """The process's executable file name, or None when it cannot be read."""
    if _k32 is None:
        return None
    handle = _k32.OpenProcess(status_module.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        out, length = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not _k32.QueryFullProcessImageNameW(handle, 0, out, ctypes.byref(length)):
            return None
        return ntpath.basename(out.value) or None
    finally:
        _k32.CloseHandle(handle)


def _parse(name: str) -> tuple[str, int, int] | None:
    """(prefix, pid, layout) from '<prefix>-<pid>-board<layout>' (no number: layout 2), else None."""
    head, found, layout = name.rpartition(BOARD_SUFFIX)
    if not found or (layout and not layout.isdigit()):
        return None
    head, _, pid = head.rpartition('-')
    if not head or not pid.isdigit():
        return None
    return head, int(pid), int(layout) if layout else 2


def parse_board_name(name: str) -> tuple[str, int] | None:
    """(prefix, pid) from a board's name of any layout, else None (a board of another layout is still an
    agent: opening it says which layout it writes)."""
    parsed = _parse(name)
    return parsed[:2] if parsed else None


def agents(prefix: str | None = None, pid: int | None = None) -> list[tuple[str, int]]:
    """Every (prefix, pid) with a board now, sorted. With no prefix: every prefix. When the named objects
    cannot be listed, the processes are scanned for `prefix` (or the default prefix)."""
    try:
        found = {parsed for parsed in map(parse_board_name, _named_sections()) if parsed}
    except OSError:
        from .client.client import DEFAULT_PREFIX
        scan = prefix or DEFAULT_PREFIX
        pids = [pid] if pid is not None else status_module.process_ids()
        found = set()
        for candidate in pids:
            handle = status_module._k32.OpenFileMappingW(FILE_MAP_READ, False, board_name(scan, candidate))
            if handle:
                status_module._k32.CloseHandle(handle)
                found.add((scan, candidate))
    return sorted((p, n) for p, n in found if (prefix is None or p == prefix) and (pid is None or n == pid))


# Following agents
class Target:
    """One agent's status section and board, read-only, and the process handle that says it runs."""

    def __init__(self, prefix: str, pid: int):
        self.prefix, self.pid = prefix, pid
        self.status = StatusView(prefix, pid)
        self.board = self.status.board()
        if self.board is None:
            why = self.status.board_error or f'no board {board_name(prefix, pid)} beside its status section'
            self.status.close()
            raise BoardError(why)

    def alive(self) -> bool:
        return self.status.process_alive()

    def close(self):
        self.status.close()   # the board with it


@dataclass
class _Followed:
    target: object
    tail: EventTail
    generation: int | None = None
    state: str = 'live'          # live, waiting (no header written)
    rate: tuple[int, float] | None = None   # (tick, when) the last rate sample
    ticks_per_second: float | None = None
    seen: dict = field(default_factory=dict)
    exe: str | None = None


class Watch:
    """Follows every agent under `prefix` (every prefix when None), or the one in `pid`. Each `poll()`
    reads them all and returns messages; `snapshot()` is the state now. Messages and snapshots are plain
    dicts, ready for json.dumps:

        {"type": "agent", "event": "found" | "gone" | "generation" | "waiting", "prefix", "pid", ...}
        {"type": "event", "prefix", "pid", "seq", "kind", "tick", "ms", "session", "text"}
        {"type": "lost", "prefix", "pid", "count"}
        {"type": "snapshot", "agents": [...]}

    It only maps sections read-only: closing it changes nothing in the target."""

    def __init__(self, prefix: str | None = None, pid: int | None = None, *, find=None, open_target=None,
                 clock=time.monotonic, rescan: float = 1.0):
        self.prefix, self.pid = prefix, pid
        self.find = find or (lambda: agents(prefix, pid))
        self.open_target = open_target or Target
        self.clock, self.rescan = clock, rescan
        self.followed: dict[tuple[str, int], _Followed] = {}
        self._scanned: float | None = None
        self._refused: set[tuple[str, int]] = set()

    def close(self):
        for followed in self.followed.values():
            followed.target.close()
        self.followed.clear()

    def poll(self) -> list[dict]:
        messages: list[dict] = []
        now = self.clock()
        for key in list(self.followed):
            messages.extend(self._read(key, self.followed[key], now))
        if self._scanned is None or now - self._scanned >= self.rescan:
            self._scanned = now
            messages.extend(self._discover(now))
        return messages

    def _discover(self, now: float) -> list[dict]:
        out = []
        try:
            found = self.find()
        except StatusError:
            found = []
        for key in found:
            if key in self.followed:
                continue
            try:
                target = self.open_target(*key)
            except StatusError as error:
                if key not in self._refused:   # said once: a section left behind by an exited process
                    self._refused.add(key)
                    out.append({'type': 'agent', 'event': 'unreadable', 'prefix': key[0], 'pid': key[1],
                                'why': str(error)})
                continue
            if not target.alive():
                target.close()
                continue
            self._refused.discard(key)
            # A new agent: its last events, so the console has context; a later one from its start.
            board = target.board
            tail = EventTail(board.next() - 20, clock=self.clock)
            followed = _Followed(target, tail, exe=getattr(target, 'exe', None) or process_name(key[1]))
            self.followed[key] = followed
            out.append({'type': 'agent', 'event': 'found', 'prefix': key[0], 'pid': key[1]})
            out.extend(self._read(key, followed, now))
        return out

    def _read(self, key, followed: _Followed, now: float) -> list[dict]:
        prefix, pid = key
        target = followed.target
        out = []
        if not target.alive():
            target.close()
            del self.followed[key]
            return [{'type': 'agent', 'event': 'gone', 'prefix': prefix, 'pid': pid, 'why': 'the process exited'}]
        try:
            header = target.status.header()
            board = target.board.header()
        except StatusError as error:
            target.close()
            del self.followed[key]
            return [{'type': 'agent', 'event': 'gone', 'prefix': prefix, 'pid': pid, 'why': str(error)}]
        if header is None or board is None:
            if followed.state != 'waiting':
                followed.state = 'waiting'
                # A board left quiet by a takeover: the newer agent may write another layout's.
                other = live_layout(prefix, pid, header.generation) if header is not None else None
                out.append({'type': 'agent', 'event': 'waiting', 'prefix': prefix, 'pid': pid,
                            'why': layout_message(target.board.name, [other]) if other is not None
                            else 'no agent written (starting, or a takeover is writing)'})
        else:
            if followed.generation is not None and header.generation != followed.generation:
                out.append({'type': 'agent', 'event': 'generation', 'prefix': prefix, 'pid': pid,
                            'from': followed.generation, 'to': header.generation})
            followed.generation, followed.state = header.generation, 'live'
        events, lost = followed.tail.poll(target.board)
        if lost:
            out.append({'type': 'lost', 'prefix': prefix, 'pid': pid, 'count': lost})
        out.extend({'type': 'event', 'prefix': prefix, 'pid': pid, **event.to_dict()} for event in events)
        tick = target.status.tick()
        if followed.rate is None:
            followed.rate = (tick, now)
        elif now - followed.rate[1] >= 1.0:
            followed.ticks_per_second = round((tick - followed.rate[0]) / (now - followed.rate[1]), 1)
            followed.rate = (tick, now)
        return out

    def snapshot(self) -> dict:
        """Every followed agent now: its process's exe, its status header and tick fields, its board's
        header (counts, uptime, Lua memory, tick budget, the mods' cost) and rows."""
        agents_now = []
        now_ms = status_module.tick_count_ms() if status_module._k32 is not None else 0
        for (prefix, pid), followed in sorted(self.followed.items()):
            target = followed.target
            entry = {'prefix': prefix, 'pid': pid, 'exe': followed.exe, 'state': followed.state}
            try:
                header, board, ticks = target.status.header(), target.board.header(), target.status.ticks()
                rows = target.board.rows()
            except StatusError as error:
                entry.update(state='unreadable', why=str(error))
                agents_now.append(entry)
                continue
            if header is not None:
                entry.update(generation=header.generation, build=header.build, endpoint=header.endpoint)
            entry.update(tick=ticks.tick, last_tick=ticks.kind, ticks_per_second=followed.ticks_per_second,
                         last_tick_age_ms=now_ms - ticks.last_tick_ms if ticks.last_tick_ms else None,
                         last_engine_tick_age_ms=(now_ms - ticks.last_engine_tick_ms
                                                  if ticks.last_engine_tick_ms else None))
            if board is not None:
                entry.update(connections=board.connections, sessions=board.sessions,
                             uptime_ms=now_ms - board.live_ms if board.live_ms else None,
                             lua_bytes=board.lua_bytes, lua_cap_bytes=board.lua_cap_bytes,
                             tick_budget_us=board.tick_budget_us, mods=board.mods, mod_cost_us=board.mod_cost_us)
            entry['rows'] = [{**row.to_dict(), 'uptime_ms': now_ms - row.started_ms if row.started_ms else None}
                             for row in rows]
            if target.board.busy:
                entry['rows_busy'] = target.board.busy
            agents_now.append(entry)
        return {'type': 'snapshot', 'agents': agents_now}
