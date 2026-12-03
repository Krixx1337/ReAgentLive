"""The client: finds the live agent through its status section, keeps one
pipe connection to it, and runs calls on it, many at once.

Every call ends: with the agent's envelope, or with a synthesized one whose
error kind says why the agent did not answer:

- `limit` when its `timeout` passed (Python sends `cancel` and waits a short
  grace for the agent's own answer);
- `agent` when the tick counter stood still while it waited (for the stall
  time, or for its whole timeout when that is shorter), when the connection
  closed or broke (a takeover, a crash, a malformed frame, an agent that
  completed no write for the stall time), or when no agent can be reached in
  the connect wait.

A call whose task is cancelled (an MCP client's `notifications/cancelled`)
sends `cancel` before the cancellation goes on, so its session is not left
busy.

A takeover closes the old generation's connection; the next call reads the
new generation's endpoint and connects to it. Sessions die with a
connection, so the first call that names a session the old connection had
carries a notice saying so.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import secrets
import time
from dataclasses import dataclass, field

from .._resources import lua_root
from ..engines import parse_ref
from . import status as status_module
from .connection import RUNS_IN_FLIGHT, CallFailed, Connection
from .frames import RUN, encode, frames, run_body
from .status import StatusError, StatusView

DEFAULT_PREFIX = 'reagentlive'
DEFAULT_TIMEOUT = 30.0        # below the MCP tool timeout (design: limits and defaults)
DEFAULT_STALL = 30.0          # no tick while a request waits
MAX_TIMEOUT = 600.0
CONNECT_WAIT = 5.0            # for an agent mid-takeover to name and open its endpoint
CANCEL_GRACE = 2.0            # for the agent's answer to our cancel
POLL = 0.25                   # how often a waiting call looks at the tick counter
REQUEST_BYTES = 8 << 20       # the agent's longest request
SOURCE_NAME_SHOWN = 56        # Lua shows a chunk name in a message up to LUA_IDSIZE (60) less its own marks
SESSION_BYTES = 63            # the agent's longest session name
DROPPED = 'its earlier connection closed (a takeover or a dropped connection)'
_HEX = re.compile(r'-?0[xX][0-9a-fA-F]{1,16}')
_ESCAPED_HEX = re.compile(r"'-?0[xX][0-9a-fA-F]{1,16}")


@dataclass
class Source:
    """A file sent with a call: its path, the name the agent shows in tracebacks, and its hash."""
    path: str
    name: str
    text: str
    hash: str


@dataclass
class Outcome:
    """One call's end: the envelope (the agent's or a synthesized one) and what the log needs."""
    envelope: dict
    request_id: int
    generation: int | None
    bytes: int = 0                  # the result's encoded size off the wire
    duration_ms: float = 0.0
    sources: list[Source] = field(default_factory=list)
    chunk: str | None = None
    notices: list[str] = field(default_factory=list)
    connection: Connection | None = field(default=None, repr=False, compare=False)   # the one it was sent on

    @property
    def ok(self) -> bool:
        return bool(self.envelope.get('ok'))

    @property
    def error_kind(self) -> str | None:
        return None if self.ok else (self.envelope.get('error') or {}).get('kind', 'agent')


def failed(request_id: int, kind: str, message: str) -> dict:
    return {'request_id': request_id, 'ok': False, 'error': {'kind': kind, 'message': message}}


DEADLINE_HINT = ('; the chunk held one tick that long: yield in a long loop (if rl.budget_us() < 1000 then '
                 'rl.yield() end) or narrow it (fewer rows or objects a call) before raising deadline_us, since a '
                 'chunk that does not yield then holds one frame that long')


def deadline_hint(envelope: dict):
    """A deadline failure's message, with what to try first appended (the agent's own text kept in front)."""
    error = envelope.get('error')
    if (not envelope.get('ok') and isinstance(error, dict) and error.get('kind') == 'limit'
            and str(error.get('message', '')).startswith('deadline (') and DEADLINE_HINT not in error['message']):
        error['message'] += DEADLINE_HINT


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:16]


def convert_args(value):
    """JSON args as the agent wants them: hex text ("0x7ff6...", as results show
    addresses; "-0x10" too) becomes the integer it names, a ref's text as results
    show it ("ue:Class@0x7ff6...#12") becomes its ref value, and the same text behind
    one apostrophe ("'0x12") is the literal text; lists and maps are walked."""
    if isinstance(value, str):
        if _HEX.fullmatch(value):
            return int(value, 16)
        if _ESCAPED_HEX.fullmatch(value) or (value.startswith("'") and parse_ref(value[1:]) is not None):
            return value[1:]
        ref = parse_ref(value)
        if ref is not None:
            return ref
        return value
    if isinstance(value, list):
        return [convert_args(item) for item in value]
    if isinstance(value, dict):
        return {key: convert_args(item) for key, item in value.items()}
    return value


def source_name(path: str) -> str:
    """What tracebacks call a file: its path relative to here when shorter, cut from the left behind "..." so
    Lua's message prefix (which cuts a long name at its end) still shows the file's own name."""
    name = path
    try:
        relative = os.path.relpath(path)
        if len(relative) < len(name):
            name = relative
    except ValueError:  # another drive
        pass
    name = name.replace('\\', '/')
    if len(name.encode('utf-8')) > SOURCE_NAME_SHOWN:
        tail = name
        while len(tail.encode('utf-8')) > SOURCE_NAME_SHOWN - 3:
            tail = tail[1:]
        cut = tail.find('/')
        name = '...' + (tail[cut:] if 0 <= cut < len(tail) - 1 else tail)
    return name or 'file'


def check_session(session: str | None):
    if session is None:
        return
    if not isinstance(session, str) or len(session.encode('utf-8', 'surrogatepass')) > SESSION_BYTES:
        raise CallFailed('runtime', f'session: a name has at most {SESSION_BYTES} bytes')
    if any(ord(c) < 0x20 or ord(c) == 0x7f for c in session):
        raise CallFailed('runtime', 'session: a name has no control characters')


def check_timeout(timeout) -> float:
    if timeout is None:
        return DEFAULT_TIMEOUT
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) \
            or timeout <= 0:
        raise CallFailed('runtime', f'timeout: a positive number of seconds, not {timeout!r}')
    return min(max(float(timeout), 0.05), MAX_TIMEOUT)


def read_sources(paths) -> list[Source]:
    if paths is None:
        return []
    if isinstance(paths, str):
        paths = [paths]
    out = []
    for path in paths:
        if not isinstance(path, str) or not path:
            raise CallFailed('compile', f'file: a path is text, not {path!r}')
        try:
            with open(path, encoding='utf-8') as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as error:
            raise CallFailed('compile', f'file {path}: cannot read it ({error})') from None
        out.append(Source(path, source_name(path), text, text_hash(text)))
    return out


# The shipped Lua library (lua/lib/): its game-free parts, then each module's folder.
LIBRARY_ROOT = str(lua_root() / 'lib')


def library_sources(root: str = LIBRARY_ROOT) -> list[Source]:
    """The library's files in load order, named `lib/<path>` in tracebacks. A module's part returns at once
    when its namespace is not loaded, so every part goes to every agent."""
    if not root or not os.path.isdir(root):
        return []
    paths = sorted(os.path.join(root, name) for name in os.listdir(root) if name.endswith('.lua'))
    for folder in sorted(os.listdir(root)):
        inner = os.path.join(root, folder)
        if os.path.isdir(inner):
            paths += sorted(os.path.join(inner, name) for name in os.listdir(inner) if name.endswith('.lua'))
    out = []
    for path in paths:
        with open(path, encoding='utf-8') as handle:
            text = handle.read()
        name = 'lib/' + os.path.relpath(path, root).replace(os.sep, '/')
        out.append(Source(path, name, text, text_hash(text)))
    return out


class Client:
    """One client process's connection to one target's agent, shared by all its calls.

    Every call carries the shipped library (`library_sources`) ahead of its own files, except in a named
    session that already ran the same library text on this connection: a fix to a library file reaches
    the next call, with no reinjection."""

    def __init__(self, prefix: str = DEFAULT_PREFIX, pid: int | None = None, *, stall: float = DEFAULT_STALL,
                 connect_wait: float = CONNECT_WAIT, cancel_grace: float = CANCEL_GRACE, poll: float = POLL,
                 write_stall: float | None = None, library: str | None = LIBRARY_ROOT):
        self.prefix, self.pid = prefix, pid
        self.library_root = library
        # The host's prelude (names.HostNames.prelude): a function giving the names.Prelude a call carries
        # after the library (None: none), or None.
        self.prelude = None
        self.library_loaded: dict[str, str] = {}   # session -> the library hash it ran on this connection
        self.stall, self.connect_wait, self.cancel_grace, self.poll = stall, connect_wait, cancel_grace, poll
        self.write_stall = stall if write_stall is None else write_stall   # no write completed: not reading
        self.view: StatusView | None = None
        self.connection: Connection | None = None
        self.sessions: set[str] = set()          # named on the current connection
        self.lost_sessions: dict[str, str] = {}  # named on an earlier connection, not since: why it is gone
        self._connect_lock: asyncio.Lock | None = None
        self.exited: int | None = None    # the target process that exited, until another agent is found
        self.switched: str | None = None  # the notice for the first call that reaches that new agent
        self._next = secrets.randbelow(0xFFFF0000) + 1   # unique across reconnects; joins the DLL log

    # Finding the agent
    def _status(self) -> StatusView:
        """The status view, found again when its process is gone (with no pid pinned). Until another agent is
        found, failures say the last target exited; the first call that reaches a new one carries a notice."""
        if self.view is not None and not self.view.process_alive():
            gone = self.view.pid
            self.view.close()
            self.view = None
            self.exited = gone
            why = f'the target process {gone} exited'
            self.lost_sessions.update(dict.fromkeys(self.sessions, why))
            self.sessions = set()
            if self.connection is not None:
                self.connection.abort(why)
            if self.pid is not None:
                raise CallFailed('agent', f'{why}, so its agent, sessions and mods are gone')
        if self.view is None:
            try:
                self.view = status_module.find(self.prefix, self.pid)
            except StatusError as error:
                if self.exited is not None:
                    raise CallFailed('agent', f'the target process {self.exited} exited, so its agent, sessions and '
                                              f'mods are gone; {error}') from None
                raise CallFailed('agent', str(error)) from None
            if self.exited is not None:
                self.switched = (f'connected to the agent in process {self.view.pid}: the earlier target, process '
                                 f'{self.exited}, exited, so its sessions and mods are gone')
                self.exited = None
        return self.view

    def header(self):
        """The live generation's header, or None while none is written."""
        return self._status().header()

    def _request_id(self) -> int:
        request_id = self._next
        self._next = self._next + 1 if self._next < 0xFFFFFFFF else 1
        return request_id

    async def _connection(self, deadline: float) -> Connection:
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        async with self._connect_lock:
            if self.view is not None:
                self._status()   # a target that exited: say so now, not after a send into its closed pipe
            current = self.connection
            if current is not None and current.alive:
                header = self.view.header() if self.view is not None else None
                if header is None or header.generation == current.generation:
                    return current  # None: a takeover is writing; a closed pipe will say so.
                current.abort(f'replaced by generation {header.generation}')
            return await self._open(deadline)

    async def _open(self, deadline: float) -> Connection:
        loop = asyncio.get_running_loop()
        if not hasattr(loop, 'create_pipe_connection'):
            raise CallFailed('agent', 'the client needs the Proactor event loop (Windows named pipes)')
        until = min(deadline, time.monotonic() + self.connect_wait)
        why = 'no agent has written its status section yet'
        while True:
            view = self._status()
            header = view.header()
            if header is not None:
                try:
                    status_module.check(header, view.pid)
                except StatusError as error:
                    raise CallFailed('agent', str(error)) from None
                path = status_module.pipe_path(header.endpoint)
                try:
                    transport, connection = await asyncio.wait_for(
                        loop.create_pipe_connection(lambda: Connection(header.generation, header.endpoint), path),
                        max(until - time.monotonic(), 0.01))
                except FileNotFoundError:
                    why = f'generation {header.generation} is not listening on {path} yet'
                except TimeoutError:
                    why = f'{path} stayed busy'
                except OSError as error:
                    raise CallFailed('agent', f'cannot open {path}: {error}') from None
                else:
                    connection.transport = transport   # connection_made comes a loop turn later
                    if self.connection is not None:
                        self.lost_sessions.update(dict.fromkeys(self.sessions, DROPPED))
                    self.sessions = set()
                    self.library_loaded = {}
                    self.connection = connection
                    return connection
            if time.monotonic() >= until:
                raise CallFailed('agent', f'no live agent within {self.connect_wait:g} s: {why}')
            await asyncio.sleep(0.05)

    def _why_closed(self, connection: Connection) -> str:
        """The closed connection's reason, with what the status section says happened."""
        why = connection.closed or 'the connection closed'
        try:
            view = self.view
            if view is not None and not view.process_alive():
                return f'{why}: the target process {view.pid} exited'
            header = view.header() if view is not None else None
        except (StatusError, CallFailed):
            return why
        if header is None:
            return f'{why}: no live agent now (a takeover may be under way); rerun'
        if header.generation != connection.generation:
            return (f'{why}: the agent was replaced (generation {connection.generation} to {header.generation}); '
                    'its sessions are gone; rerun')
        ticks = view.ticks()
        if ticks.stop_request and ticks.stop_ack == header.agent_id:
            return f'{why}: the agent stopped'
        return f'{why}; the next call reconnects'

    # Calls
    async def run(self, *, chunk: str | None = None, file=None, args=None, session: str | None = None,
                  close: bool = False, mutating: bool = False, keep_last: bool = False, timeout: float | None = None,
                  deadline_us: int = 0, max_bytes: int = 0, max_rows: int = 0,
                  sources: list[Source] | None = None, preamble: str | None = None) -> Outcome:
        """Runs one call to its end. Never raises for the call's own failure: the outcome's envelope says it.
        `args` go as they are (frontends convert hex text with `convert_args`); `keep_last` leaves a named
        session's `last` as it was; `sources` (from `read_sources`) stand for `file`, read once before;
        `preamble` is Lua run before the files (as `chunk` runs after them), named `chunk` in tracebacks."""
        started = time.monotonic()
        outcome = Outcome(failed(0, 'agent', 'not sent'), 0, None, chunk=chunk)
        try:
            timeout = check_timeout(timeout)
            deadline = started + timeout
            check_session(session or None)
            outcome.sources = list(sources) if sources is not None else read_sources(file)
            if preamble is not None:
                outcome.sources.insert(0, Source('chunk', 'chunk', preamble, text_hash(preamble)))
            if chunk is None and not outcome.sources:
                raise CallFailed('compile', 'a call needs a chunk or a file')
            library = library_sources(self.library_root) if self.library_root else []
            library_hash = text_hash(''.join(source.hash for source in library))
            if library and session and self.library_loaded.get(session) == library_hash:
                library = []
            prelude = self.prelude() if self.prelude is not None else None
            if prelude is not None:
                library = library + [Source('names', 'names', prelude.text, text_hash(prelude.text))]
            body = run_body(chunk=chunk, files=[(source.name, source.text) for source in library + outcome.sources],
                            args=list(args or []), session=session or None, close=close, mutating=mutating,
                            keep_last=keep_last, deadline_us=deadline_us, max_bytes=max_bytes, max_rows=max_rows)
            try:
                encoded = encode(body)
            except (TypeError, ValueError, OverflowError) as error:
                raise CallFailed('runtime', f'args: cannot send them ({error})') from None
            if len(encoded) > REQUEST_BYTES:
                raise CallFailed('limit', f'the request is {len(encoded)} bytes, past the agent\'s '
                                          f'{REQUEST_BYTES >> 20} MiB')
            connection = await self._connection(deadline)
            outcome.generation, outcome.connection = connection.generation, connection
            if connection.in_flight() >= RUNS_IN_FLIGHT:
                raise CallFailed('limit', f'{connection.in_flight()} calls on this connection are not answered yet '
                                          f'({len(connection.abandoned)} given up on); the agent takes at most '
                                          f'{RUNS_IN_FLIGHT}: wait for them')
            if session and session in self.lost_sessions and session not in self.sessions:
                outcome.notices.append(f'session {session} is new: {self.lost_sessions[session]}, so its globals '
                                       'and `last` are gone')
            if self.switched is not None:
                outcome.notices.append(self.switched)
                self.switched = None
            request_id = outcome.request_id = self._request_id()
            if session:
                self.sessions.add(session)
                self.lost_sessions.pop(session, None)
            envelope, size = await self._exchange(connection, request_id, frames(RUN, request_id, encoded),
                                                  deadline, timeout)
            if prelude is not None and prelude.parts and prelude.missing(envelope):
                # The agent lacks the host's names map (new, or its cap dropped it): the prelude failed before
                # the chunk ran. Load it with a call of its own, a part a tick, then send the call again.
                loading = run_body(chunk=prelude.loader_chunk, args=prelude.loader_args)
                request_id = outcome.request_id = self._request_id()
                loaded, _ = await self._exchange(connection, request_id, frames(RUN, request_id, encode(loading)),
                                                 deadline, timeout)
                if not loaded.get('ok'):
                    envelope = loaded
                else:
                    request_id = outcome.request_id = self._request_id()
                    envelope, size = await self._exchange(connection, request_id,
                                                          frames(RUN, request_id, encoded), deadline, timeout)
                    total = sum(len(part.encode('utf-8')) for part in prelude.parts)
                    outcome.notices.append(f"loaded the host's names map into the agent ({total} bytes; it stays "
                                           'there for later calls)')
            outcome.envelope, outcome.bytes = envelope, size
            deadline_hint(envelope)
            if session and library and envelope.get('ok') and self.connection is connection:
                self.library_loaded[session] = library_hash
        except CallFailed as error:
            outcome.envelope = failed(outcome.request_id, error.kind, error.message)
        except StatusError as error:   # the view closed or became unreadable under the call
            outcome.envelope = failed(outcome.request_id, 'agent', str(error))
        finally:
            if session and close:
                self.sessions.discard(session)
                self.lost_sessions.pop(session, None)
                self.library_loaded.pop(session, None)
            outcome.duration_ms = round((time.monotonic() - started) * 1000, 1)
        return outcome

    def _last_tick(self, view: StatusView) -> str:
        ticks = view.ticks()
        if not ticks.last_tick_ms:
            return 'no tick yet'
        age = (status_module.tick_count_ms() - ticks.last_tick_ms) / 1000
        return f'last tick {ticks.kind}, {age:.1f} s ago'

    async def _exchange(self, connection: Connection, request_id: int, data: bytes, deadline: float,
                        timeout: float):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        connection.pending[request_id] = future
        sender = asyncio.ensure_future(connection.send(data))

        def sent(task):  # A failed write fails the call at once.
            if not future.done() and not task.cancelled() and task.exception() is not None:
                connection.pending.pop(request_id, None)
                future.set_exception(task.exception())
        sender.add_done_callback(sent)
        view = self.view
        last_tick, moved = view.tick(), deadline - timeout   # the call's own start, so a stall time equal to the timeout wins
        stall = min(self.stall, timeout)   # a timeout shorter than the stall time still sees a stall
        try:
            while True:
                if future.done():
                    try:
                        return future.result()
                    except CallFailed as error:
                        if error.kind == 'agent' and not connection.alive:
                            raise CallFailed('agent', self._why_closed(connection)) from None
                        raise
                tick, now = view.tick(), time.monotonic()
                if tick != last_tick:
                    last_tick, moved = tick, now
                elif now - moved >= stall:
                    connection.give_up(request_id)
                    raise CallFailed('agent', f'stalled: no tick for {now - moved:.1f} s while the call waited '
                                              f'({self._last_tick(view)}); cancel sent')
                if now >= deadline:
                    return await self._timed_out(connection, request_id, future, timeout, view)
                if connection.write_stalled_for() >= self.write_stall:
                    connection.abort(f'the agent completed no read of our bytes for {self.write_stall:g} s; '
                                     'the connection was dropped')
                    continue
                wait = min(self.poll, deadline - now, max(stall - (now - moved), 0.01))
                await asyncio.wait({future}, timeout=wait)
        except asyncio.CancelledError:
            if not future.done():
                connection.give_up(request_id)   # synchronous: a cancelled task gets no later turn
            raise
        finally:
            if not sender.done():
                sender.cancel()

    async def _timed_out(self, connection: Connection, request_id: int, future: asyncio.Future, timeout: float,
                         view: StatusView):
        last = self._last_tick(view)
        if connection.cancel(request_id):
            try:
                envelope, size = await asyncio.wait_for(asyncio.shield(future), self.cancel_grace)
            except TimeoutError:
                pass
            except CallFailed:
                raise CallFailed('limit', f'timeout: {timeout:g} s passed ({last}); cancelled, and then '
                                          f'{self._why_closed(connection)}') from None
            else:
                error = envelope.get('error')
                if isinstance(error, dict) and error.get('kind') == 'limit':
                    error['message'] = (f'timeout: {timeout:g} s passed ({last}); cancelled '
                                        f'({error.get("message", "")})')
                return envelope, size
            connection.give_up(request_id)
            raise CallFailed('limit', f'timeout: {timeout:g} s passed ({last}); cancel sent, but the agent did not '
                                      f'answer it within {self.cancel_grace:g} s; the session may still be busy')
        raise CallFailed('limit', f'timeout: {timeout:g} s passed ({last}); then {self._why_closed(connection)}')

    async def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        if self.view is not None:
            self.view.close()
            self.view = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()
