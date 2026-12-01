"""Tick mods: small Lua loops the client keeps running on the agent's tick.

A mod is Lua (a chunk and/or files) that defines `on_tick()`, and optionally
`on_start()` and `on_stop()`. Each mod has its own named session (`mod:<name>`).
The client runs the mod's text there, then the driver (`lua/mod_driver.lua`):
`on_start()` once, then `on_tick()` once a tick while the call's share of the
tick (`rl.budget_us()`) is at least `MIN_BUDGET_US`, else it skips the tick.
The driver returns when its lap ends (the first after `FIRST_LAP`, then
`LAP`, always under half the client's call cap) and the client runs it
again, so no call reaches the cap.

- **Strikes:** an error or an overrun (the VM kills a call past its deadline)
  is a strike: the mod restarts (its text, `on_start()`, a fresh driver call).
  A `stale_ref` (a map change) or an `agent` error on a live connection (a
  stall: no tick for the client's stall time, as on a long loading screen)
  restarts it without one. `MAX_STRIKES` turn it
  off, its last error kept, after `on_stop()` runs.
- **Start:** `start` answers after the first lap. A mod that fails before it
  ends is off at once (no restarts): the answer is its error.
- **Stop:** cancel the driver call, then `on_stop()` as a normal call in the
  same session with a full deadline, which closes the session.
- **The loop lives here,** in the client's process (the MCP server): mods end
  with its connection (a closed connection kills their calls and sessions;
  no `on_stop` runs) and with the process.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from .._resources import lua_root
from ..client.client import MAX_TIMEOUT, Client, Outcome, Source, read_sources
from ..client.connection import CallFailed

MAX_MODS = 2              # running at once (ADR: a count cap, not a sum of deadlines)
MAX_STRIKES = 3           # errors and overruns before a mod turns off
MIN_BUDGET_US = 500       # the least fair share of a tick on_tick runs with; less skips the tick
FIRST_LAP = 1.0           # seconds: start answers after it
LAP = 60.0                # seconds per later driver call
RESTART_DELAY = 0.5       # seconds before a restart, so a mod failing at once never spins
SESSION_PREFIX = 'mod:'
NAME = re.compile(r'[A-Za-z0-9_.-]{1,32}')
DRIVER_PATH = lua_root() / 'mod_driver.lua'
DRIVER = DRIVER_PATH.read_text(encoding='utf-8')
STOP_CHUNK = 'if on_stop ~= nil then on_stop() end'


@dataclass
class Mod:
    name: str
    chunk: str | None
    sources: list[Source]
    started_at: float = field(default_factory=time.monotonic)
    state: str = 'running'          # running, off
    ticks: int = 0                  # counted per finished lap
    skipped: int = 0
    laps: int = 0
    strikes: int = 0
    restarts: int = 0
    last_error: dict | None = None
    off_at: float | None = None
    failure: Outcome | None = None  # the outcome that turned it off
    stop_error: dict | None = None  # on_stop's error, when it failed
    task: asyncio.Task | None = None
    started: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def session(self) -> str:
        return SESSION_PREFIX + self.name

    def row(self) -> dict:
        out = {'name': self.name, 'state': self.state, 'ticks': self.ticks, 'skipped': self.skipped,
               'strikes': self.strikes, 'restarts': self.restarts,
               'uptime_s': round((self.off_at or time.monotonic()) - self.started_at, 1)}
        if self.last_error:
            out['last_error'] = self.last_error
        if self.stop_error:
            out['on_stop_error'] = self.stop_error
        return out


def _error(outcome: Outcome) -> dict:
    error = outcome.envelope.get('error') or {}
    return {'kind': error.get('kind', 'agent'), 'message': str(error.get('message', ''))}


class Mods:
    """The tick mods one client runs. `cap` is the client's call cap (tests shrink it); laps stay under half."""

    def __init__(self, client: Client, *, cap: float = MAX_TIMEOUT, first_lap: float = FIRST_LAP, lap: float = LAP,
                 restart_delay: float = RESTART_DELAY):
        self.client, self.cap = client, cap
        self.first_lap, self.lap = min(first_lap, cap / 2), min(lap, cap / 2)
        self.restart_delay = restart_delay
        self.mods: dict[str, Mod] = {}

    def running(self) -> list[str]:
        return sorted(name for name, mod in self.mods.items() if mod.state == 'running')

    async def start(self, name, *, chunk: str | None = None, file=None) -> dict | Outcome:
        """Starts a mod and waits for its first lap: its row, or the failed outcome that turned it off.
        Raises CallFailed for a refusal (a bad name, the count cap, a name already running, a file it cannot read)."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise CallFailed('runtime', f'mod_start: a name is 1-32 of A-Z a-z 0-9 _ . -, not {name!r}')
        old = self.mods.get(name)
        if old is not None and old.state == 'running':
            raise CallFailed('runtime', f'mod {name} is running: mod_stop it first')
        running = self.running()
        if len(running) >= MAX_MODS:
            raise CallFailed('limit', f'at most {MAX_MODS} mods run at once ({", ".join(running)} run): '
                                      'mod_stop one first')
        sources = read_sources(file)
        if chunk is None and not sources:
            raise CallFailed('compile', 'mod_start needs chunk or file')
        if old is not None and old.task is not None:
            await old.task   # its off cleanup, if still running
        mod = Mod(name, chunk, sources)
        self.mods[name] = mod
        mod.task = asyncio.ensure_future(self._run(mod))
        await mod.started.wait()
        if mod.state == 'off':
            await mod.task
            del self.mods[name]
            return mod.failure
        return mod.row()

    async def stop(self, name: str) -> tuple[dict, bool]:
        """Stops a mod (or forgets an off one): its last row and whether on_stop ran clean."""
        mod = self.mods.get(name)
        if mod is None:
            known = ', '.join(sorted(self.mods)) or 'none'
            raise CallFailed('runtime', f'no mod {name!r} (mods: {known})')
        if mod.state == 'running':
            mod.task.cancel()
            try:
                await mod.task
            except asyncio.CancelledError:
                pass
            mod.state, mod.off_at = 'stopped', time.monotonic()
            await self._stop_call(mod)
        else:
            await mod.task
            mod.state = 'stopped'
        del self.mods[name]
        return mod.row(), mod.stop_error is None

    def list(self) -> list[dict]:
        return [self.mods[name].row() for name in sorted(self.mods)]

    async def close(self):
        """Ends every mod's loop without on_stop (the connection is closing)."""
        for mod in list(self.mods.values()):
            if mod.task is not None and not mod.task.done():
                mod.task.cancel()
                try:
                    await mod.task
                except asyncio.CancelledError:
                    pass
        self.mods.clear()

    # The loop
    async def _run(self, mod: Mod):
        start, lap = True, self.first_lap
        try:
            while True:
                outcome = None
                if start:
                    defined = await self.client.run(chunk=mod.chunk, sources=mod.sources, session=mod.session,
                                                    mutating=True)
                    if not defined.ok:
                        outcome = defined
                if outcome is None:
                    outcome = await self.client.run(chunk=DRIVER, args=[start, MIN_BUDGET_US, int(lap * 1e6)],
                                                    session=mod.session, mutating=True, timeout=self.cap)
                if outcome.ok:
                    value = outcome.envelope.get('value')
                    value = value if isinstance(value, dict) else {}
                    mod.ticks += int(value.get('ticks') or 0)
                    mod.skipped += int(value.get('skipped') or 0)
                    mod.laps += 1
                    start, lap = False, self.lap
                    mod.started.set()
                    continue
                mod.last_error, mod.failure = _error(outcome), outcome
                gone = self._gone(outcome)
                if not mod.started.is_set() or gone:
                    return await self._off(mod, cleanup=not gone)
                if mod.last_error['kind'] not in ('stale_ref', 'agent'):   # not the mod's fault
                    mod.strikes += 1
                if mod.strikes >= MAX_STRIKES:
                    return await self._off(mod, cleanup=True)
                mod.restarts += 1
                await asyncio.sleep(self.restart_delay)
                start = True
        finally:
            mod.started.set()

    def _gone(self, outcome: Outcome) -> bool:
        """The call failed because its connection is gone (closed, replaced, or never made): the session is too."""
        if outcome.error_kind != 'agent':
            return False
        connection = self.client.connection
        return (outcome.generation is None or connection is None or not connection.alive
                or connection.generation != outcome.generation)

    async def _off(self, mod: Mod, *, cleanup: bool):
        mod.state, mod.off_at = 'off', time.monotonic()
        mod.started.set()
        if cleanup:
            await self._stop_call(mod)

    async def _stop_call(self, mod: Mod):
        """on_stop() in the mod's session (queued behind a cancelled driver call), closing the session."""
        outcome = await self.client.run(chunk=STOP_CHUNK, session=mod.session, close=True, mutating=True)
        mod.stop_error = None if outcome.ok else _error(outcome)
