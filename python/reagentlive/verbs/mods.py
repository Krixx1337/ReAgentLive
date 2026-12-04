"""Tick mods: the agent runs them (its supervisor, docs in the skill's tick-mods reference); this client
only starts, stops and lists them, one call each.

A mod is Lua (files and/or a chunk) that defines `on_tick()`, and optionally `on_start()` and `on_stop()`.
`start` sends the mod's files as arguments of `rl.mod_start` (the agent loads them into the mod's session
`mod:<name>`, after the shipped library it embeds and with its names file's names, as a mod a player drops in
its folder runs; with the host's names off and names the agent may hold, `names.NAMES_OFF` goes first), then yields until the mod leaves
`starting`:
its row (running, waiting or paused), or off with the error that stopped it. A mod outlives the client
that started it; any client, a read-only one too, lists and stops any mod.
"""
from __future__ import annotations

import re

from ..client.client import Client, Outcome, Source, read_sources
from ..client.connection import CallFailed
from ..names import NAMES_OFF

NAME = re.compile(r'[A-Za-z0-9_.-]{1,32}')
START_WAIT_S = 20.0   # the most `start` waits for the mod to leave `starting`
STOP_WAIT_S = 12.0    # the most `stop` waits for on_stop to end: past on_stop's own 10 s cap
# A row followed by its id: under one name rl.mods lists the oldest first, and a replaced mod stays listed
# (stopping) until its on_stop ends, so the name alone may give the older one.
_FOLLOW = ('local function now(row) for _, r in ipairs(rl.mods(row.name)) do '
           'if r.id == row.id then return r end end return row end ')
# args: name, files, chunk, opts, wait_us
START_CHUNK = ('local name, files, chunk, opts, wait_us = ... ' + _FOLLOW +
               'local row = rl.mod_start(name, files, chunk, opts) '
               'local stop_at = rl.time_us() + wait_us '
               "while row.state == 'starting' and rl.time_us() < stop_at do "
               'rl.yield() row = now(row) end '
               'return row')
# args: name or '*', wait_us. The rows once their on_stop ended (or the wait did).
STOP_CHUNK = ('local name, wait_us = ... ' + _FOLLOW +
              'local rows = rl.mod_stop(name) '
              "if name ~= '*' then rows = {rows} end "
              'local stop_at = rl.time_us() + wait_us '
              'local function stopping() for _, row in ipairs(rows) do '
              "if row.state == 'stopping' then return true end end return false end "
              'while stopping() and rl.time_us() < stop_at do rl.yield() '
              'for index, row in ipairs(rows) do rows[index] = now(row) end end '
              "if name ~= '*' then return rows[1] end return rows")
LIST_CHUNK = 'return rl.mods(...)'


def _name(name, star: bool = False) -> str:
    if not isinstance(name, str) or not (NAME.fullmatch(name) or (star and name == '*')):
        star_text = ", or '*'" if star else ''
        raise CallFailed('runtime', f"a mod's name is 1-32 of A-Z a-z 0-9 _ . -{star_text}, not {name!r}")
    return name


class Mods:
    def __init__(self, client: Client, *, start_wait: float = START_WAIT_S, stop_wait: float = STOP_WAIT_S):
        self.client, self.start_wait, self.stop_wait = client, start_wait, stop_wait
        self.names_off = True   # turn the agent's names off in the mod (Tools.mod_start sets it per start)

    def files(self, sources: list[Source]) -> list[dict]:
        """What the mod's session loads after the agent's own library: the mod's files, after NAMES_OFF when
        the host's names are off."""
        off = [{'name': 'names-off', 'text': NAMES_OFF}] if self.names_off else []
        return off + [{'name': source.name, 'text': source.text} for source in sources]

    async def start(self, name, *, chunk: str | None = None, file=None, replace: bool = False) -> Outcome:
        """One writing call: the mod's row once it left `starting` (an off row: the outcome fails)."""
        sources = read_sources(file)
        if chunk is None and not sources:
            raise CallFailed('compile', 'mod_start needs chunk or file')
        outcome = await self.client.run(
            chunk=START_CHUNK, mutating=True, timeout=self.start_wait + 10,
            args=[_name(name), self.files(sources), chunk, {'replace': bool(replace)}, int(self.start_wait * 1e6)])
        _off_fails(outcome)
        return outcome

    async def stop(self, name) -> Outcome:
        """One call, not writing (on_stop runs under the approval given at start): the row, or every row for '*'."""
        return await self.client.run(chunk=STOP_CHUNK, args=[_name(name, star=True), int(self.stop_wait * 1e6)],
                                     timeout=self.stop_wait + 10)

    async def list(self, name: str | None = None) -> Outcome:
        return await self.client.run(chunk=LIST_CHUNK, args=[] if name is None else [_name(name)])


def _off_fails(outcome: Outcome):
    """A mod that went off while starting: the call fails with the mod's error (mod_list keeps its row)."""
    row = outcome.envelope.get('value') if outcome.ok else None
    if not isinstance(row, dict) or row.get('state') != 'off':
        return
    error = row.get('last_error') if isinstance(row.get('last_error'), dict) else {}
    outcome.envelope = {**outcome.envelope, 'ok': False, 'value': None,
                        'error': {'kind': error.get('kind', 'runtime'),
                                  'message': f"mod {row.get('name')} is off: {error.get('message', 'it failed')}",
                                  **({'traceback': error['traceback']} if error.get('traceback') else {})}}
