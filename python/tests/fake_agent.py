"""A fake agent for the client's tests: a named-pipe server speaking the
agent's frames, and a status section laid out as `status.h` says, written as
the agent writes it. It runs on its own Proactor loop in a thread, as a real
agent runs beside the client.

Its frame parsing is its own (not the client's codec), so a client bug is not
mirrored here. It keeps the real agent's rules where they are cheap
(see docs/protocol.md):

- requests start, and results are sent, only on its ticks (every `tick_ms`
  unless frozen); one call at a time per named session, until its result is
  sent; sessions belong to their connection;
- `cancel` of a request still arriving in chunk frames is answered at once
  (`limit` "cancelled before it arrived whole"), of a queued one by the next
  tick without running it, of a running one by killing it (`limit`
  "cancelled") unless its handler was registered `cancellable=False`;
- per-connection caps (8 requests arriving in chunks, 256 runs not yet sent:
  past either the connection is dropped), the 8 MiB request cap (`limit`),
  an id still in flight (`agent`), and the 2 MiB unsent cap that paces sending;
- takeover writes the stop request, the old agent's acknowledgement, then
  the next generation;
- a board beside the section (`FakeBoard`, laid out as `board.h` says), whose
  rows and events a test sets; a new generation rewrites its header and frees
  its rows, as the agent does.

Behaviour is scripted per chunk text: `fake.on(chunk, handler)` with `async
def handler(request, conn)` returning the value, an `Error`, an envelope dict
or `NO_ANSWER`; the default echoes `args`. A run of files with no chunk is
scripted by its last file's text when a handler has it, else by None.
"""
from __future__ import annotations

import asyncio
import ctypes
import mmap
import os
import struct
import threading
import time
import uuid

import msgpack

HEAD = struct.Struct('<IHHII')
FRAME_BODY = 1 << 20
RUN, CANCEL, RESULT, CHUNK = 1, 2, 3, 4
RUN_KEYS = {'chunk', 'files', 'args', 'session', 'close', 'mutating', 'keep_last', 'max_bytes', 'max_rows'}
MAGIC = 0x32764C52
REQUEST_BYTES = 8 << 20
ASSEMBLING = 8
IN_FLIGHT = 256
UNSENT_CAP = 2 << 20
_tick_count = ctypes.WinDLL('kernel32').GetTickCount64
_tick_count.restype = ctypes.c_uint64
NO_ANSWER = object()


class Error:
    def __init__(self, kind, message, **fields):
        self.body = {'kind': kind, 'message': message, **fields}


BOARD_MAGIC = 0x64624C52
BOARD_HEADER, BOARD_ROW, BOARD_EVENT = 96, 328, 256
BOARD_EVENTS_AT = BOARD_HEADER + 16 * BOARD_ROW
BOARD_BYTES = BOARD_EVENTS_AT + 256 * BOARD_EVENT
# mod_*: a tick mod's session showing its mod's state.
BOARD_STATES = {'queued': 1, 'running': 2, 'idle': 3, 'closing': 4, 'mod_starting': 5, 'mod_running': 6,
                'mod_waiting': 7, 'mod_paused': 8, 'mod_stopping': 9, 'mod_off': 10, 'mod_held': 11}
BOARD_KINDS = {'agent': 1, 'call_failed': 2, 'session_open': 3, 'session_close': 4, 'note': 5, 'mod': 6}


class FakeBoard:
    """`Local\\<prefix>-<pid>-board<layout>`, written with the agent's seqlocks (docs/protocol.md, "The board").
    A layout other than 4 stands for another build's board (only its header's first words are meant)."""

    def __init__(self, prefix, pid, layout=4):
        self.name = f'Local\\{prefix}-{pid}-board{layout}'
        self.layout = layout
        self.section = mmap.mmap(-1, BOARD_BYTES, tagname=self.name)
        self.next = 1

    def _put(self, fmt, offset, *values):
        struct.pack_into(fmt, self.section, offset, *values)

    def _lock(self, offset):
        return struct.unpack_from('<I', self.section, offset)[0]

    def live(self, pid, generation, agent_id, tick_budget_us=8000, lua_cap_bytes=256 << 20):
        self._put('<I', 0, 0)
        for slot in range(16):
            self.free(slot)
        self._put('<9I', 4, self.layout, BOARD_BYTES, pid, generation, agent_id, 0, 0, 16, 256)
        self._put('<QQQQIII', 40, self.next, int(_tick_count()), 0, lua_cap_bytes, tick_budget_us, 0, 0)
        self._put('<I', 0, BOARD_MAGIC)

    def counts(self, connections, sessions):
        self._put('<II', 24, connections, sessions)

    def agent(self, lua_bytes, mods, mod_cost_us):
        self._put('<Q', 56, lua_bytes)
        self._put('<II', 76, mods, mod_cost_us)

    def row(self, slot, name, state='idle', owner=1, calls=1, ticks=0, last_tick=0, cost=(0, 0, 0), note='',
            strikes=0, restarts=0, overruns=0, start_us=0, started_ms=0, reason=''):
        at = BOARD_HEADER + slot * BOARD_ROW
        lock = self._lock(at)
        self._put('<I', at, lock | 1)
        self._put('<IQQQQIIIHH', at + 4, BOARD_STATES[state], owner, calls, ticks, last_tick, *cost, strikes,
                  restarts)
        self.section[at + 56:at + 120] = name.encode()[:63].ljust(64, b'\0')
        self.section[at + 120:at + 216] = note.encode()[:95].ljust(96, b'\0')
        self._put('<IIQ', at + 216, overruns, start_us, started_ms)
        self.section[at + 232:at + 328] = reason.encode()[:95].ljust(96, b'\0')
        self._put('<I', at, (lock | 1) + 1)

    def free(self, slot):
        at = BOARD_HEADER + slot * BOARD_ROW
        lock = self._lock(at)
        self._put('<I', at, lock | 1)
        self.section[at + 4:at + BOARD_ROW] = bytes(BOARD_ROW - 4)
        self._put('<I', at, (lock | 1) + 1)

    def push(self, kind, text, session='', tick=0):
        seq = self.next
        self.next += 1
        self._put('<Q', 40, self.next)
        at = BOARD_EVENTS_AT + (seq % 256) * BOARD_EVENT
        lock = self._lock(at)
        self._put('<I', at, lock | 1)
        self._put('<IQQQ', at + 4, BOARD_KINDS[kind], seq, tick, int(_tick_count()))
        self.section[at + 32:at + 96] = session.encode()[:63].ljust(64, b'\0')
        self.section[at + 96:at + 256] = text.encode()[:159].ljust(160, b'\0')
        self._put('<I', at, (lock | 1) + 1)
        return seq

    def close(self):
        self.section.close()


class Request:
    def __init__(self, request_id, body):
        self.id, self.body = request_id, body
        self.chunk = body.get('chunk')
        files = body.get('files') or []
        self.last_file = files[-1].get('text') if files and isinstance(files[-1], dict) else None
        self.args = body.get('args') or []
        self.session = body.get('session')
        self.cancelled = asyncio.Event()
        self.task = None
        self.first_tick = None


async def echo(request, conn):
    return request.args


def wait_until(condition, timeout=5.0, step=0.01):
    """Polls `condition` until it holds or `timeout` passes; returns its last value."""
    end = time.monotonic() + timeout
    while True:
        value = condition()
        if value or time.monotonic() >= end:
            return value
        time.sleep(step)


class FakeConn(asyncio.Protocol):
    def __init__(self, fake, generation):
        self.fake, self.generation = fake, generation
        self.buffer = bytearray()
        self.parts: dict[int, list[bytes]] = {}
        self.sizes: dict[int, int] = {}
        self.skipping: set[int] = set()      # requests refused while their chunks still arrive
        self.inbox: list[Request] = []       # arrived, not started
        self.running: dict[int, Request] = {}
        self.outbox: list[tuple[Request | None, int, bytes]] = []   # finished, not yet sent
        self.busy: set[str] = set()          # sessions with a call until its result is sent
        self.sessions: dict[str, dict] = {}
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport
        self.fake.conns.add(self)

    def connection_lost(self, exc):
        self.fake.conns.discard(self)
        for request in self.running.values():
            if request.task:
                request.task.cancel()
        self.running.clear()
        self.inbox.clear()
        self.sessions.clear()

    def drop(self, why):
        self.fake.log.append(('dropped', why))
        self.transport.abort()

    def in_flight(self):
        return len(self.inbox) + len(self.running) + len(self.outbox)

    def known(self, request_id):
        return (request_id in self.running or any(r.id == request_id for r in self.inbox)
                or any(rid == request_id for _, rid, _ in self.outbox))

    def data_received(self, data):
        if self.fake.read_delay:
            self.transport.pause_reading()
            self.fake.loop.call_later(self.fake.read_delay, self.transport.resume_reading)
        self.buffer += data
        while len(self.buffer) >= 16:
            length, kind, flags, request_id, seq = HEAD.unpack_from(self.buffer)
            if flags or kind not in (RUN, CANCEL, CHUNK) or length > FRAME_BODY:
                return self.drop(f'bad frame {kind} {flags} {length}')
            if len(self.buffer) < 16 + length:
                return
            body = bytes(self.buffer[16:16 + length])
            del self.buffer[:16 + length]
            self.fake.log.append(('frame', kind, request_id, length))
            if kind == CANCEL:
                self.cancel(request_id)
                continue
            if request_id in self.skipping:
                if kind == RUN:
                    self.skipping.discard(request_id)
                continue
            parts = self.parts.setdefault(request_id, [])
            if seq != len(parts):
                return self.drop(f'request {request_id}: frame {seq} out of sequence')
            if not parts and len(self.parts) > ASSEMBLING:
                return self.drop('too many requests arriving in chunks')
            size = self.sizes.get(request_id, 0) + length
            if size > REQUEST_BYTES:
                self.parts.pop(request_id)
                self.sizes.pop(request_id, None)
                self.queue_answer(None, request_id, {'ok': False, 'error': {
                    'kind': 'limit', 'message': f'the request is past {REQUEST_BYTES} bytes'}}, now=True)
                if kind != RUN:
                    self.skipping.add(request_id)
                continue
            self.sizes[request_id] = size
            parts.append(body)
            if kind == RUN:
                del self.parts[request_id]
                self.sizes.pop(request_id, None)
                self.arrive(request_id, b''.join(parts))

    def cancel(self, request_id):
        self.fake.cancels.append(request_id)
        if request_id in self.parts:   # still arriving: the service answers it
            del self.parts[request_id]
            self.sizes.pop(request_id, None)
            self.skipping.add(request_id)
            self.queue_answer(None, request_id, {'ok': False, 'error': {
                'kind': 'limit', 'message': 'cancelled before it arrived whole'}}, now=True)
            return
        for request in self.inbox:
            if request.id == request_id:
                request.cancelled.set()   # the tick answers it without running it
                return
        request = self.running.get(request_id)
        if request is not None:
            request.cancelled.set()
            if self.fake.cancellable.get(request.chunk, True) and request.task:
                request.task.cancel()

    def arrive(self, request_id, raw):
        try:
            body = msgpack.unpackb(raw, raw=False, strict_map_key=False)
        except Exception:
            body = None
        if self.known(request_id):
            self.queue_answer(None, request_id, {'ok': False, 'error': {
                'kind': 'agent', 'message': f'request id {request_id} is in flight'}}, now=True)
            return
        if not isinstance(body, dict) or set(body) - RUN_KEYS or not (body.get('chunk') or body.get('files')):
            self.queue_answer(None, request_id, {'ok': False, 'error': {'kind': 'agent', 'message': 'bad request'}},
                              now=True)
            return
        if self.in_flight() >= IN_FLIGHT:
            return self.drop('too many runs in flight')
        request = Request(request_id, body)
        self.fake.requests.append(request)
        self.inbox.append(request)

    # The tick
    def on_tick(self):
        for request in list(self.inbox):
            if request.session and request.session in self.busy:
                continue
            self.inbox.remove(request)
            request.first_tick = self.fake.tick
            if request.cancelled.is_set():
                self.queue_answer(request, request.id, {'ok': False, 'error': {'kind': 'limit',
                                                                               'message': 'cancelled'}})
                continue
            if request.session:
                self.busy.add(request.session)
            self.running[request.id] = request
            request.task = asyncio.ensure_future(self.serve(request))
            request.task.add_done_callback(lambda task, request=request: self.unstarted(request, task))
        self.flush()

    def unstarted(self, request, task):
        """A cancel that came before serve's first step cancelled it unrun: answer it as serve would."""
        if task.cancelled() and self.running.pop(request.id, None) is not None and not self.transport.is_closing():
            self.queue_answer(request, request.id, {'ok': False, 'error': {'kind': 'limit', 'message': 'cancelled'}})

    async def serve(self, request):
        key = request.chunk
        if key is None and request.last_file in self.fake.handlers:
            key = request.last_file
        handler = self.fake.handlers.get(key, echo)
        try:
            value = await handler(request, self)
        except asyncio.CancelledError:
            if self.transport.is_closing():
                return
            value = Error('limit', 'cancelled')
        if self.running.pop(request.id, None) is None:
            return
        if value is NO_ANSWER:
            if request.session:
                self.busy.discard(request.session)
            return
        if isinstance(value, Error):
            envelope = {'ok': False, 'error': value.body}
        elif isinstance(value, dict) and 'ok' in value:
            envelope = dict(value)
        else:
            envelope = {'ok': True, 'value': value}
            if request.session and not request.body.get('keep_last'):
                self.session(request)['last'] = value
        self.queue_answer(request, request.id, envelope)

    def queue_answer(self, request, request_id, envelope, now=False):
        full = {'request_id': request_id, 'first_tick': request.first_tick if request and request.first_tick
                else self.fake.tick, 'last_tick': self.fake.tick, 'held_us': 40, 'thread': 'game',
                'truncated': False, **envelope}
        self.outbox.append((request, request_id, msgpack.packb(full, use_bin_type=True)))
        if now:   # the service's own answers do not wait for a tick
            self.flush()

    def flush(self):
        while self.outbox and not self.transport.is_closing():
            if self.transport.get_write_buffer_size() > UNSENT_CAP:
                return
            request, request_id, body = self.outbox.pop(0)
            out, seq = [], 0
            while len(body) > FRAME_BODY:
                out += [HEAD.pack(FRAME_BODY, CHUNK, 0, request_id, seq), body[:FRAME_BODY]]
                body, seq = body[FRAME_BODY:], seq + 1
            out += [HEAD.pack(len(body), RESULT, 0, request_id, seq), body]
            self.transport.write(b''.join(out))
            if request and request.session:
                self.busy.discard(request.session)
                if request.body.get('close'):
                    self.sessions.pop(request.session, None)

    def session(self, request):
        return self.sessions.setdefault(request.session, {})


class FakeAgent:
    def __init__(self, tick_ms: float = 5, prefix: str | None = None, board: bool = True):
        self.prefix = prefix or f'rltest-{uuid.uuid4().hex[:10]}'
        self.pid = os.getpid()
        self.section_name = f'Local\\{self.prefix}-{self.pid}'
        self.section = mmap.mmap(-1, 360, tagname=self.section_name)
        self.board = FakeBoard(self.prefix, self.pid) if board else None
        self.tick_ms = tick_ms
        self.tick = 0
        self.frozen = False
        self.read_delay = 0.0
        self.generation = 0
        self.agent_id = 100
        self.major = 2
        self.handlers = {}
        self.cancellable = {}
        self.requests: list[Request] = []
        self.cancels: list[int] = []
        self.log: list = []
        self.conns: set[FakeConn] = set()
        self.servers = []
        self.loop = asyncio.ProactorEventLoop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.call(self._live(1))
        self.ticker = asyncio.run_coroutine_threadsafe(self._tick(), self.loop)
        wait_until(lambda: self.tick > 0)

    # The status section, written as the agent writes it.
    def _put(self, fmt, offset, *values):
        struct.pack_into(fmt, self.section, offset, *values)

    def write_header(self, endpoint):
        self._put('<I', 0, 0)                       # magic cleared first
        self._put('<HHIIIII', 4, self.major, 360, self.pid, self.generation, self.agent_id, 0, 0)
        self._put('<Q', 32, 0x1234_5678_9ABC_DEF0)
        self._put('<II', 64, 0, int(_tick_count()) // 1000)   # flags, live_s
        self.section[72:136] = b'fake-build'.ljust(64, b'\0')
        self.section[136:232] = endpoint.encode().ljust(96, b'\0')
        self._put('<QQ', 232, 0x180000000, 0x200000)
        self._put('<I', 0, MAGIC)                   # magic last

    @property
    def endpoint(self):
        return f'{self.prefix}-{self.pid}-{self.generation}'

    async def _live(self, generation, listen=True):
        self.generation = generation
        self.write_header(self.endpoint)
        if self.board is not None:
            self.board.live(self.pid, generation, self.agent_id)
        if listen:
            generation = self.generation
            self.servers = await self.loop.start_serving_pipe(lambda: FakeConn(self, generation),
                                                              '\\\\.\\pipe\\' + self.endpoint)

    async def _tick(self):
        while True:
            await asyncio.sleep(self.tick_ms / 1000)
            if self.frozen:
                continue
            self.tick += 1
            now = int(_tick_count())
            self._put('<I', 28, 1)
            self._put('<QQQ', 40, self.tick, now, now)
            for conn in list(self.conns):
                conn.on_tick()

    async def _stop_serving(self):
        for server in self.servers:
            server.close()
        self.servers = []
        for conn in list(self.conns):
            conn.transport.abort()

    # Control from the test thread
    def call(self, coro, timeout=10):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def on(self, chunk, handler, cancellable=True):
        self.handlers[chunk] = handler
        self.cancellable[chunk] = cancellable

    def drop_all(self):
        async def drop():
            for conn in list(self.conns):
                conn.transport.abort()
        self.call(drop())

    def takeover(self, gap: float = 0.0, listen: bool = True):
        """The next agent asks the live one to stop, the old one drops its clients,
        stops listening and acknowledges; the section shows no agent for `gap`
        seconds, then the new generation."""
        async def go():
            new = self.agent_id + 1
            self._put('<I', 20, new)              # stopRequest
            await self._stop_serving()
            self._put('<I', 24, self.agent_id)    # stopAck
            self._put('<I', 0, 0)
            if gap:
                await asyncio.sleep(gap)
            self.agent_id = new
            await self._live(self.generation + 1, listen)
        self.call(go())

    def stop(self):
        """The live agent stops for good (asked, and acknowledged, with no successor)."""
        async def go():
            self._put('<I', 20, self.agent_id + 1)
            await self._stop_serving()
            self._put('<I', 24, self.agent_id)
        self.call(go())

    def set_major(self, major):
        self.major = major
        self.write_header(self.endpoint)

    def close(self):
        async def stop():
            self.ticker.cancel()
            await self._stop_serving()
        try:
            self.call(stop())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(5)
            self.loop.close()
            self.section.close()
            if self.board is not None:
                self.board.close()
