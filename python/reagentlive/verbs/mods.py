"""Tick mods: small Lua loops the client keeps running on the agent's tick.

A mod is Lua (a chunk and/or files) that defines `on_tick()`, and optionally
`on_start()` and `on_stop()`. Each mod has its own named session (`mod:<name>`).
The client runs the mod's text there, then `on_start()` (`START_CHUNK`, a
call with a full deadline), then the driver (`lua/mod_driver.lua`): `on_tick()`
once a tick while the call's share of the tick (`rl.budget_us()`) is at least
`MIN_BUDGET_US` and the last `on_tick()`'s cost, else it skips the tick. The
driver runs with a deadline of `DRIVER_DEADLINE_US` a tick, so an `on_tick()`
that runs longer is killed: the mods can't take the whole tick from the
agent's own calls. The driver returns when its lap ends (the first after
`FIRST_LAP`, then `LAP`, always under half the client's call cap) and the
client runs it again, so no call reaches the cap.

- **Not ready:** `on_start()` or `on_tick()` may return `'not_ready'` (and
  an optional reason): the mod goes `waiting`, with no strike, and the client
  runs `on_start()` again after 0.5, 1, 2 and 4 s, then every 5 s, while the
  connection lives (in the first lap too: `start` answers with the waiting
  row). From `on_tick()`, `on_stop()` runs first; `on_start()` saying it
  undoes its own half-work. The wait ends with the first `on_start()` that
  returns anything else.
- **Strikes:** an error or an overrun (the VM kills a call past its deadline)
  is a strike: the mod restarts (`on_stop()`, its text, `on_start()`, a fresh
  driver call); that `on_stop()` is best effort (its failure is ignored).
  A `stale_ref` (a map change), an `agent` error on a live
  connection (a stall: no tick for the client's stall time, as on a long
  loading screen) or the client's in-flight refusal (nothing sent) restarts
  it without one. `MAX_STRIKES` turn it off, its last error kept, after
  `on_stop()` runs.
- **The connection:** a mod belongs to the connection (the object, not its
  generation: a reconnect to the same generation is a new connection) its
  first call used. Once it is gone or replaced (a new agent's takeover, a
  reconnect by any call in this process), the mod's session is too: the mod turns off without
  `on_stop()`. Before each call it checks its connection is still the
  client's, alive, and the status header's generation, so nothing is sent
  to a new connection's sessions where it can be told; a call that races a
  reconnect can still run once in the new session.
- **Start:** `start` answers after the first lap. A mod that fails before it
  ends is off at once (no restarts): the answer is its error. After
  `close()`, a start is refused, also one that waited for an old mod.
- **Stop:** cancel the driver call, then `on_stop()` as a normal call in the
  same session with a full deadline, which closes the session. The stop runs
  as its own task, so a cancelled `mod_stop` still finishes it.
- **One name, one mod:** start's checks and its insert run with no await
  between them (atomic on the event loop); every wait (an old mod's cleanup
  or stop) comes before them and they run again after it. A mod is removed
  only while it is still the one under its name.
- **The loop lives here,** in the client's process (the MCP server): mods end
  with its connection (a closed connection kills their calls and sessions;
  no `on_stop` runs) and with the process.
- **The board:** the driver notes its lap's counts once a second
  (`rl.note`), restarts, waits and the off cleanup note what happened; the
  agent's board shows them with each session's per-tick cost to any reader
  (`reagentlive.board`). `list` merges the board's rows: live ticks, cost,
  and mods another client runs (`owner: other`).
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from .._resources import lua_root
from ..client.client import DEADLINE_HINT, MAX_TIMEOUT, Client, Outcome, Source, failed, read_sources
from ..client.connection import CallFailed, Connection
from ..client.status import StatusError

ACTIVE = ('running', 'waiting')   # a mod whose loop runs
MAX_MODS = 2              # running at once (ADR: a count cap, not a sum of deadlines)
MAX_STRIKES = 3           # errors and overruns before a mod turns off
MIN_BUDGET_US = 500       # the least fair share of a tick on_tick runs with; less skips the tick
DRIVER_DEADLINE_US = 2000  # the driver's deadline on each tick: above a proxy's 500 us margin, half the 4 ms budget
OVERRUN_HINT = ('; on_tick ran past its deadline: keep it to proxy reads (unreal.obj(x).Field) and a call or two, '
                'or rl.yield() between parts (no strike: it goes on next tick); helpers that walk (unreal.pawn, '
                'world, find) belong in on_start')
FIRST_LAP = 1.0           # seconds: start answers after it
LAP = 60.0                # seconds per later driver call
RESTART_DELAY = 0.5       # seconds before a restart, so a mod failing at once never spins
WAIT_BACKOFF = (0.5, 1.0, 2.0, 4.0, 5.0)   # seconds before each on_start retry of a waiting mod; the last repeats
NOT_READY_HINT = ("; if the game is not ready for the mod yet (loading, a menu), return 'not_ready' from on_start "
                  'or on_tick: it then waits and retries, with no strike')
LAP_NOTE = re.compile(r'ticks=(\d+) skipped=(\d+)')   # the driver's note: its lap so far
SESSION_PREFIX = 'mod:'
NAME = re.compile(r'[A-Za-z0-9_.-]{1,32}')
DRIVER_PATH = lua_root() / 'mod_driver.lua'
DRIVER = DRIVER_PATH.read_text(encoding='utf-8')
# args: announce (the first try of a wait: the waiting note also goes to the board's events).
START_CHUNK = ("local announce = ... "
               "if type(on_tick) ~= 'function' then error('mod: the mod defines no on_tick()', 0) end "
               'if on_start == nil then return nil end '
               'local said, why = on_start() '
               "if said ~= 'not_ready' then return nil end "
               "rl.note('waiting' .. (why ~= nil and (': ' .. tostring(why)) or ''), announce == true) "
               'return {not_ready = why ~= nil and tostring(why) or true}')
# args: a note for the board's events (what happened), or nil.
# A session without on_tick: the mod's text never loaded there (it failed), or it is not the mod's session.
STOP_CHUNK = ("local note = ... if note ~= nil then rl.note(tostring(note), true) end "
              "if type(on_tick) ~= 'function' then error('mod: no on_tick() in this session: on_stop did not "
              "run', 0) end if on_stop ~= nil then on_stop() end")
GONE = ("the mod's connection closed or was replaced (a new agent's takeover, or a reconnect in this process): its "
        'session is gone, on_stop did not run')


@dataclass
class Mod:
    name: str
    chunk: str | None
    sources: list[Source]
    started_at: float = field(default_factory=time.monotonic)
    state: str = 'running'          # running, waiting, stopping, stopped, off
    waiting: str | None = None      # why it waits (on_start's or on_tick's reason)
    waits: int = 0                  # on_start retries in this wait
    ticks: int = 0                  # counted per finished lap
    skipped: int = 0
    laps: int = 0
    strikes: int = 0
    restarts: int = 0
    last_error: dict | None = None
    off_at: float | None = None
    failure: Outcome | None = None  # the outcome that turned it off
    stop_error: dict | None = None  # on_stop's error, when it failed
    connection: Connection | None = None   # the one its session lives on
    task: asyncio.Task | None = None
    stopper: asyncio.Task | None = None
    started: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def session(self) -> str:
        return SESSION_PREFIX + self.name

    def busy(self) -> list[asyncio.Task]:
        """Its tasks still running (the loop, its off cleanup, a stop)."""
        return [task for task in (self.task, self.stopper) if task is not None and not task.done()]

    def row(self) -> dict:
        out = {'name': self.name, 'state': self.state, 'ticks': self.ticks, 'skipped': self.skipped,
               'strikes': self.strikes, 'restarts': self.restarts,
               'uptime_s': round((self.off_at or time.monotonic()) - self.started_at, 1)}
        if self.waiting is not None:
            out['waiting'] = self.waiting
        if self.last_error:
            out['last_error'] = self.last_error
        if self.stop_error:
            out['on_stop_error'] = self.stop_error
        return out


class _Gone(Exception):
    """The mod's connection is gone or replaced: its session is too."""

    def __init__(self, outcome: Outcome):
        super().__init__()
        self.outcome = outcome


def _error(outcome: Outcome) -> dict:
    error = outcome.envelope.get('error') or {}
    return {'kind': error.get('kind', 'agent'), 'message': str(error.get('message', ''))}


def _overrun_hint(outcome: Outcome):
    """A driver killed at its deadline: on_tick ran past it. The client's generic hint (yield in a long loop)
    is wrong in on_tick, so it says what is right there instead."""
    error = outcome.envelope.get('error')
    message = str(error.get('message', '')) if isinstance(error, dict) else ''
    if isinstance(error, dict) and error.get('kind') == 'limit' and message.startswith('deadline ('):
        error['message'] = message.replace(DEADLINE_HINT, '') + OVERRUN_HINT


def _not_ready_hint(outcome: Outcome):
    """A failure of the mod's own code: say how to wait instead (an overrun has its own hint)."""
    error = outcome.envelope.get('error')
    message = str(error.get('message', '')) if isinstance(error, dict) else ''
    if isinstance(error, dict) and error.get('kind') == 'runtime' and not message.startswith('mod: '):
        error['message'] = message + NOT_READY_HINT


def _brief(error: dict | None) -> str:
    """An error for a board note: its message without the hints."""
    message = str((error or {}).get('message', ''))
    return message.replace(NOT_READY_HINT, '').replace(OVERRUN_HINT, '')


def _not_ready(outcome: Outcome) -> str | None:
    """on_start's or the driver's 'not_ready': its reason ('' for none), else None."""
    value = outcome.envelope.get('value') if outcome.ok else None
    said = value.get('not_ready') if isinstance(value, dict) else None
    if said is None or said is False:
        return None
    return '' if said is True else str(said)


def _strike(outcome: Outcome) -> bool:
    """A failure that is the mod's fault: not a map change, a stall, or the client's refusal to send."""
    kind = outcome.error_kind
    if kind in ('stale_ref', 'agent'):
        return False
    return not (kind == 'limit' and outcome.request_id == 0)   # in flight: the client sent nothing


class Mods:
    """The tick mods one client runs. `cap` is the client's call cap (tests shrink it); laps stay under half."""

    def __init__(self, client: Client, *, cap: float = MAX_TIMEOUT, first_lap: float = FIRST_LAP, lap: float = LAP,
                 restart_delay: float = RESTART_DELAY, wait_scale: float = 1.0):
        self.client, self.cap = client, cap
        self.first_lap, self.lap = min(first_lap, cap / 2), min(lap, cap / 2)
        self.restart_delay = restart_delay
        self.wait_scale = wait_scale   # tests shrink the not-ready backoff
        self.mods: dict[str, Mod] = {}
        self.closed = False

    def running(self) -> list[str]:
        return sorted(name for name, mod in self.mods.items() if mod.state in ACTIVE)

    async def start(self, name, *, chunk: str | None = None, file=None) -> dict | Outcome:
        """Starts a mod and waits for its first lap: its row, or the failed outcome that turned it off.
        Raises CallFailed for a refusal (a bad name, the count cap, a name already running, a file it cannot read)."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise CallFailed('runtime', f'mod_start: a name is 1-32 of A-Z a-z 0-9 _ . -, not {name!r}')
        while True:
            old = self.mods.get(name)
            if old is not None and old.state in ACTIVE:
                raise CallFailed('runtime', f'mod {name} is running: mod_stop it first')
            busy = old.busy() if old is not None else []
            if not busy:
                break
            await asyncio.wait(busy)   # its off cleanup or stop; then check everything again
        # From here to the insert: no await, so no other start or stop runs in between.
        if self.closed:
            raise CallFailed('agent', f'mod {name}: the mods closed (the client is closing)')
        running = self.running()
        if len(running) >= MAX_MODS:
            raise CallFailed('limit', f'at most {MAX_MODS} mods run at once ({", ".join(running)} run): '
                                      'mod_stop one first')
        sources = read_sources(file)
        if chunk is None and not sources:
            raise CallFailed('compile', 'mod_start needs chunk or file')
        mod = Mod(name, chunk, sources)
        self.mods[name] = mod
        mod.task = asyncio.ensure_future(self._run(mod))
        started = asyncio.ensure_future(mod.started.wait())
        try:   # the loop sets started, unless it was cancelled before its first step (close)
            await asyncio.wait([started, mod.task], return_when=asyncio.FIRST_COMPLETED)
        finally:
            started.cancel()
        if not mod.started.is_set() or self.closed:
            self._forget(mod)
            raise CallFailed('agent', f'mod {name}: the mods closed (the client is closing)')
        if mod.state == 'off':
            await asyncio.wait([mod.task])
            self._forget(mod)
            return mod.failure
        if mod.stopper is not None:   # stopped during its first lap
            await asyncio.wait([mod.stopper])
        return mod.row()

    async def stop(self, name: str) -> tuple[dict, bool]:
        """Stops a mod (or forgets an off one): its last row and whether on_stop ran clean.
        A cancelled stop still finishes: the stop runs as its own task."""
        mod = self.mods.get(name)
        if mod is None:
            known = ', '.join(sorted(self.mods)) or 'none'
            raise CallFailed('runtime', f'no mod {name!r} (mods: {known})')
        if mod.state in ACTIVE:
            mod.state, mod.off_at, mod.waiting = 'stopping', time.monotonic(), None
            mod.stopper = asyncio.ensure_future(self._stopping(mod))
        if mod.stopper is not None:
            await asyncio.shield(mod.stopper)
        else:
            await asyncio.wait([mod.task])   # its off cleanup
            mod.state = 'stopped'
            self._forget(mod)
        return mod.row(), mod.stop_error is None

    async def stop_all(self):
        """Stops every running mod as `stop` does (on_stop runs), all at once."""
        names = self.running()
        if names:
            await asyncio.gather(*(self.stop(name) for name in names), return_exceptions=True)

    def list(self, board_rows=None) -> list[dict]:
        """Each mod's row; with the board's rows (reagentlive.board.Row), its live ticks and per-tick cost,
        and a row for each mod another client runs (`owner: other`)."""
        shown = {row.name: row for row in board_rows or ()}
        out = []
        for name in sorted(self.mods):
            mod = self.mods[name]
            row = mod.row()
            live = shown.pop(mod.session, None)
            if live is not None:
                lap = LAP_NOTE.fullmatch(live.note) if mod.state == 'running' else None
                if lap:
                    row['ticks'] = mod.ticks + int(lap.group(1))
                    row['skipped'] = mod.skipped + int(lap.group(2))
                row.update(cost_avg_us=live.cost_avg_us, cost_max_us=live.cost_max_us)
            out.append(row)
        for session, live in sorted(shown.items()):
            if not session.startswith(SESSION_PREFIX):
                continue
            row = {'name': session[len(SESSION_PREFIX):], 'owner': 'other', 'state': live.state,
                   'cost_avg_us': live.cost_avg_us, 'cost_max_us': live.cost_max_us, 'note': live.note}
            lap = LAP_NOTE.fullmatch(live.note)
            if lap:
                row['lap_ticks'] = int(lap.group(1))
            out.append(row)
        return out

    async def close(self):
        """Ends every mod's loop and stop without on_stop (the connection is closing); later starts are refused."""
        self.closed = True
        tasks = [task for mod in list(self.mods.values()) for task in mod.busy()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        self.mods.clear()

    def _forget(self, mod: Mod):
        if self.mods.get(mod.name) is mod:   # a later mod under the same name stays
            del self.mods[mod.name]

    async def _stopping(self, mod: Mod):
        try:
            mod.task.cancel()
            await asyncio.wait([mod.task])
            await self._stop_call(mod)
        finally:
            mod.state = 'stopped'
            self._forget(mod)

    # The loop
    async def _run(self, mod: Mod):
        load, start, lap = True, True, self.first_lap
        try:
            while True:
                outcome = None
                if load:   # its text
                    outcome = await self._call(mod, chunk=mod.chunk, sources=mod.sources)
                    if outcome.ok:
                        load, outcome = False, None
                if outcome is None and start:   # on_start, which may say it is not ready
                    outcome = await self._call(mod, chunk=START_CHUNK, args=[mod.waits == 0])
                    reason = _not_ready(outcome)
                    if reason is not None:
                        await self._wait(mod, reason)
                        continue
                    if outcome.ok:
                        start, outcome = False, None
                        if mod.state == 'waiting':
                            mod.state = 'running'
                        mod.waiting, mod.waits = None, 0
                if outcome is None:
                    outcome = await self._call(mod, chunk=DRIVER, args=[MIN_BUDGET_US, int(lap * 1e6)],
                                               deadline_us=DRIVER_DEADLINE_US, timeout=self.cap)
                    _overrun_hint(outcome)
                    if outcome.ok:
                        value = outcome.envelope.get('value')
                        value = value if isinstance(value, dict) else {}
                        mod.ticks += int(value.get('ticks') or 0)
                        mod.skipped += int(value.get('skipped') or 0)
                        mod.laps += 1
                        reason = _not_ready(outcome)
                        if reason is not None:   # on_tick said so: undo, then wait for on_start
                            await self._call(mod, chunk=STOP_CHUNK, args=['waiting' + (f': {reason}' if reason else '')])
                            start = True
                            await self._wait(mod, reason)
                            continue
                        lap = self.lap
                        mod.started.set()
                        continue
                _not_ready_hint(outcome)
                mod.last_error, mod.failure = _error(outcome), outcome
                if not mod.started.is_set():
                    return await self._off(mod, cleanup=True)
                if _strike(outcome):
                    mod.strikes += 1
                if mod.strikes >= MAX_STRIKES:
                    return await self._off(mod, cleanup=True)
                mod.restarts += 1
                # The session survived: undo before on_start saves its originals again (best effort: its
                # outcome is not checked; a _Gone still ends the mod).
                await self._call(mod, chunk=STOP_CHUNK,
                                 args=[f"restart strikes={mod.strikes}: {_brief(mod.last_error)}"])
                await asyncio.sleep(self.restart_delay)
                load = start = True
        except _Gone as gone:
            mod.last_error, mod.failure = _error(gone.outcome), gone.outcome
            await self._off(mod, cleanup=False)
        finally:
            mod.started.set()

    async def _wait(self, mod: Mod, reason: str):
        """Not ready: waiting (no strike), start answers, then the backoff before on_start runs again."""
        if mod.state == 'running':
            mod.state = 'waiting'
        mod.waiting = reason
        mod.started.set()
        delay = WAIT_BACKOFF[min(mod.waits, len(WAIT_BACKOFF) - 1)]
        mod.waits += 1
        await asyncio.sleep(delay * self.wait_scale)

    def _alive(self, connection: Connection) -> bool:
        """Still the client's connection, open, and the status header's generation (a takeover shows there
        before the old connection closes). No header (a takeover writing it) or no view: the call will tell."""
        if connection is not self.client.connection or not connection.alive:
            return False
        view = self.client.view
        try:
            header = view.header() if view is not None else None
        except StatusError:
            return True
        return header is None or header.generation == connection.generation

    async def _call(self, mod: Mod, **options) -> Outcome:
        """One call in the mod's session. Raises _Gone when its connection is gone or replaced, before
        sending where it can tell (a call then would reach the new connection's empty session)."""
        if mod.connection is not None and not self._alive(mod.connection):
            raise _Gone(Outcome(failed(0, 'agent', GONE), 0, None))
        outcome = await self.client.run(session=mod.session, mutating=True, **options)
        if outcome.connection is None:   # no connection: it failed before sending
            raise _Gone(outcome)
        if mod.connection is None:
            mod.connection = outcome.connection
        if outcome.connection is not mod.connection:   # it ran in the new connection's session, not the mod's
            raise _Gone(Outcome(failed(outcome.request_id, 'agent', GONE), outcome.request_id, outcome.generation))
        if outcome.error_kind == 'agent' and not self._alive(mod.connection):
            raise _Gone(outcome)
        return outcome

    async def _off(self, mod: Mod, *, cleanup: bool):
        if mod.state in ACTIVE:
            mod.state, mod.off_at, mod.waiting = 'off', time.monotonic(), None
        mod.started.set()
        if cleanup:
            await self._stop_call(mod)

    async def _stop_call(self, mod: Mod):
        """on_stop() in the mod's session (queued behind a cancelled driver call), closing the session."""
        try:
            note = 'stopped' if mod.state in ('stopping', 'stopped') else \
                f'off: {_brief(mod.last_error)}'
            outcome = await self._call(mod, chunk=STOP_CHUNK, args=[note], close=True)
        except _Gone as gone:
            outcome = gone.outcome
        mod.stop_error = None if outcome.ok else _error(outcome)
