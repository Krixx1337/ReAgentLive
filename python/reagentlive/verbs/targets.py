"""Every live agent on the machine, behind one server: the `target` a call names, resolved to one agent, and a
pool of clients, one per agent, opened on first use.

    pool = Pool(make)                       # make(prefix, pid) -> verbs.Tools over Client(prefix, pid)
    tools = await pool.resolve('Game')      # or a pid, or 'prefix:pid', or None with one agent live
    await pool.targets()                    # every live agent: its status section, plus a short call

A target names an agent by its process's exe name without `.exe` (any case), its pid, or `prefix:pid`. With
no target the one live agent is meant; with several, or with a name two agents share (two DLLs in one
process), the call fails and lists them. Nothing is guessed and nothing is sticky: each call names its own.

A pooled client stays while its process runs (a re-inject in the same process is a new generation it
reconnects to, as a client always does) and is dropped once its process exits; the next client under that
prefix says the earlier process exited and which sessions are gone.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from .. import names as names_module
from ..client import status as status_module
from ..client.status import ARMED_MS, StatusError, StatusView

# The argument every target-facing tool takes.
TARGET = {'anyOf': [{'type': 'string'}, {'type': 'integer'}],
          'description': 'The agent: its exe name without .exe, its pid, or prefix:pid (the targets tool lists '
                         'them). Leave it out when one agent is live.'}
# The `targets` call on each live agent: all at once, each bounded by this, and skipped for an agent whose last
# tick is older (it could not answer in time).
TARGETS_TIMEOUT = 1.5
NO_AGENT = "no agent: inject the DLL into the target (the user's step: ask them), or it is still starting: call again"


class TargetError(Exception):
    """No agent, several where one is meant, or a target that names none: the text lists the live ones."""


@dataclass(frozen=True)
class Agent:
    prefix: str
    pid: int
    name: str | None   # the process's exe name without .exe; None when it cannot be read

    @property
    def spec(self) -> str:
        return f'{self.prefix}:{self.pid}'

    @property
    def label(self) -> str:
        """How an answer names its target: the game, then the spec that names this agent alone."""
        return f'{self.name or self.prefix} ({self.spec})'

    def row(self) -> dict:
        return {'name': self.name, 'pid': self.pid, 'prefix': self.prefix}


def exe_stem(name: str | None) -> str | None:
    if not name:
        return None
    return name[:-4] if name.lower().endswith('.exe') else name


def process_alive(pid: int) -> bool:
    k32 = status_module._k32
    if k32 is None:
        return False
    handle = k32.OpenProcess(status_module.SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        return k32.WaitForSingleObject(handle, 0) == status_module.WAIT_TIMEOUT
    finally:
        k32.CloseHandle(handle)


def live(prefix: str | None = None, pid: int | None = None) -> list[Agent]:
    """Every agent whose process runs, from the named status sections (`status.agents`), each with its exe
    name."""
    try:
        found = status_module.agents(prefix, pid)
    except StatusError:
        found = []
    return [Agent(p, n, exe_stem(status_module.process_name(n))) for p, n in found if process_alive(n)]


def listing(agents: list[Agent]) -> str:
    return '; '.join(f'{agent.name or "?"} pid {agent.pid} (target "{agent.spec}")' for agent in agents)


def resolve(target, agents: list[Agent]) -> Agent:
    """The one agent `target` names among `agents` (see the module's docstring), or TargetError."""
    if target is None or target == '':
        if not agents:
            raise TargetError(NO_AGENT)
        if len(agents) > 1:
            raise TargetError(f'{len(agents)} agents are live: name one with target (its name, pid or prefix:pid): '
                              f'{listing(agents)}')
        return agents[0]
    if isinstance(target, bool) or not isinstance(target, (int, str)):
        raise TargetError(f'target is a name, a pid or prefix:pid, not {target!r}')
    text = str(target).strip()
    head, sep, tail = text.rpartition(':')
    if sep and head and tail.isdigit():
        matches = [agent for agent in agents if agent.prefix == head and agent.pid == int(tail)]
        kind = f'prefix:pid {text}'
    elif text.isdigit():
        matches = [agent for agent in agents if agent.pid == int(text)]
        kind = f'pid {text}'
    else:
        stem = (exe_stem(text) or '').lower()
        matches = [agent for agent in agents if (agent.name or '').lower() == stem]
        if not matches:   # an agent whose exe name cannot be read: its prefix still names it
            matches = [agent for agent in agents if agent.prefix == text]
        kind = f'name {text}'
    if len(matches) == 1:
        return matches[0]
    if not matches:
        live_text = listing(agents) if agents else 'none (' + NO_AGENT + ')'
        raise TargetError(f'no live agent has {kind}; live: {live_text}')
    raise TargetError(f'{kind} names {len(matches)} agents (several DLLs in one process, or one game twice): '
                      f'name one as prefix:pid: {listing(matches)}')


def summary(agent: Agent) -> dict:
    """One `targets` row from the agent's status section alone (no connection, no call): name, pid, prefix,
    state, build, generation, forced (the agent took over from one that never acknowledged its stop), uptime,
    the last tick's and the last game-thread tick's age and armed."""
    row = agent.row()
    try:
        view = StatusView(agent.prefix, agent.pid)
    except StatusError as error:
        return {**row, 'state': 'unreadable', 'why': str(error)}
    try:
        header, ticks = view.header(), view.ticks()
        now_ms = status_module.tick_count_ms()
        row['state'] = 'live' if header is not None else 'starting'
        if header is not None:
            row.update(build=header.build, generation=header.generation, forced=header.forced)
            if header.live_s:
                row['uptime_s'] = now_ms // 1000 - header.live_s
        if ticks.last_tick_ms:
            row['tick_age_ms'] = now_ms - ticks.last_tick_ms
        age = now_ms - ticks.last_engine_tick_ms if ticks.last_engine_tick_ms else None
        if age is not None:
            row['engine_tick_age_ms'] = age
        row['armed'] = age is not None and age < ARMED_MS
    except StatusError as error:
        row.update(state='unreadable', why=str(error))
    finally:
        view.close()
    return row


def names_count(agent: Agent, names) -> dict:
    """The agent's names in short, from disk: the rows of its exe's names file now (`file_rows`; the agent's own
    count, `agent_rows`, comes from its modules call) and, with the host's names (a names.HostNames, or None), the
    map's error and the native members. Never raises."""
    out = {}
    try:
        rows = names_module.file_rows(agent.name) if agent.name else None
        if rows is not None:
            out['file_rows'] = rows
        if names is not None and names.map is not None:
            names.map.fresh()
            if names.map.error:
                out['map_error'] = names.map.error
        if names is not None and names.native is not None:
            names.native.fresh()
            out['native'] = len(names.native.members)
            if names.native.bad:
                out['native_bad_lines'] = names.native.bad[:16]
    except Exception as error:   # a broken names file must not fail `targets`
        out['error'] = f'{type(error).__name__}: {error}'
    return out


class Pool:
    """The clients of one server or CLI run, one per agent, opened on first use (module docstring).

    `make(prefix, pid)` builds the verbs.Tools for one agent; `prefix` and `pid` filter which agents count;
    `find` lists them (default: `live`). `names` (names.HostNames) apply to the agents `serves` accepts (a
    names' targets); `loaded` and `reload` are the code identity `targets` reports."""

    def __init__(self, make: Callable, *, prefix: str | None = None, pid: int | None = None,
                 find: Callable[[], list[Agent]] | None = None, named: bool = False):
        """`named`: every answer names its target (the MCP server's; a CLI run names it with --target)."""
        self.make, self.prefix, self.pid, self.named = make, prefix, pid, named
        self.find = find or (lambda: live(prefix, pid))
        self.pooled: dict[tuple[str, int], object] = {}
        self.lost: dict[str, str] = {}          # sessions any new client is told are gone (a restarted worker's)
        self.exited: dict[str, tuple[int, dict[str, str]]] = {}   # prefix -> (pid, its lost sessions)
        self.detached = None                    # the Tools for a call that needs none live (ida_workspace save)
        self.names = None
        self.serves: Callable = lambda agent: True
        self.loaded, self.reload = None, 'off'

    @classmethod
    def of(cls, tools, *, named: bool = True) -> Pool:
        """A pool over one ready Tools: it serves every agent under its client's prefix (and pid), with its
        names."""
        pool = cls(lambda prefix, pid: tools, prefix=tools.client.prefix, pid=tools.client.pid, named=named)
        pool.names, pool.loaded, pool.reload = tools.names, tools.loaded, tools.reload
        return pool

    def _ready(self, tools):
        tools.loaded, tools.reload = self.loaded, self.reload
        return tools

    def detached_tools(self):
        """A Tools for a call that runs with no agent live (ida_workspace with a save): its client finds none."""
        if self.detached is None:
            from ..client.client import DEFAULT_PREFIX
            self.detached = self._ready(self.make(self.prefix or DEFAULT_PREFIX, self.pid))
        return self.detached

    async def _prune(self):
        """Drops the pooled clients whose process exited, keeping what the next client under that prefix says."""
        for key, tools in list(self.pooled.items()):
            view = tools.client.view
            if view is not None and view.process_alive():
                continue
            if view is None and process_alive(key[1]):
                continue
            del self.pooled[key]
            why = f'the target process {key[1]} exited'
            lost = {**tools.client.lost_sessions, **dict.fromkeys(tools.client.sessions, why)}
            self.exited[key[0]] = (key[1], lost)
            await tools.client.close()

    async def agents(self) -> list[Agent]:
        await self._prune()
        return self.find()

    def _exited_text(self) -> str:
        return ''.join(f'the target process {pid} exited (prefix {prefix}), so its agent, sessions and mods are '
                       'gone; ' for prefix, (pid, _) in sorted(self.exited.items()))

    async def resolve(self, target=None):
        """The Tools of the agent `target` names (TargetError when none or several)."""
        agents = await self.agents()
        try:
            agent = resolve(target, agents)
        except TargetError as error:
            if not agents and self.exited:
                raise TargetError(self._exited_text() + str(error)) from None
            raise
        return self.tools_of(agent)

    def tools_of(self, agent: Agent):
        key = (agent.prefix, agent.pid)
        tools = self.pooled.get(key)
        if tools is None:
            tools = self._ready(self.make(agent.prefix, agent.pid))
            tools.serve(agent, self.named)
            if self.names is not None and self.serves(agent):
                tools.use_names(self.names)
                self.names.publish(agent.name)   # for its next agent: this one loaded its names file, if any
            client = tools.client
            client.lost_sessions.update(self.lost)
            earlier = self.exited.pop(agent.prefix, None)
            if earlier is not None and earlier[0] != agent.pid:
                client.lost_sessions.update(earlier[1])
                client.switched = (f'connected to the agent in process {agent.pid}: the earlier target, process '
                                   f'{earlier[0]}, exited, so its sessions and mods are gone')
            self.pooled[key] = tools
        return tools

    async def targets(self) -> list[dict]:
        """Every live agent's summary row; a live one adds its modules' state, its tick mods' count (`mods`)
        and its names: `agent_rows` (the rows the agent holds), `file_rows` (its names file now: a different
        count means the agent loaded an older file, re-inject) and, where the host's names apply, their counts. The modules calls run at once, each within TARGETS_TIMEOUT, so the answer comes in
        about that time however many agents are busy; an agent with a stale tick is not asked. A row whose call
        did not answer keeps `modules: {"unknown": why}`."""
        rows, asks = [], []
        for agent in await self.agents():
            row = summary(agent)
            rows.append(row)
            if row.get('state') != 'live':
                continue
            tools = self.tools_of(agent)
            names = names_count(agent, tools.names)
            if names:
                row['names'] = names
            age = row.get('tick_age_ms')
            if age is None or age > TARGETS_TIMEOUT * 1000:
                row['modules'] = {'unknown': 'no tick yet' if age is None else
                                  f'not asked: its last tick was {age / 1000:.1f} s ago'}
                continue
            asks.append((row, tools))
        if asks:
            answers = await asyncio.gather(*(self._modules(tools) for _, tools in asks))
            for (row, _), answer in zip(asks, answers):
                if isinstance(answer, dict) and 'modules' in answer:
                    row['modules'], row['mods'] = answer['modules'], answer.get('mods')
                    if isinstance(answer.get('names'), int):
                        row.setdefault('names', {})['agent_rows'] = answer['names']
                else:
                    row['modules'] = answer
        return rows

    @staticmethod
    async def _modules(tools):
        """One agent's modules within TARGETS_TIMEOUT; past it (a busy agent) its call is given up on."""
        try:
            return await asyncio.wait_for(tools.modules(TARGETS_TIMEOUT), TARGETS_TIMEOUT)
        except TimeoutError:
            return {'unknown': f'no answer within {TARGETS_TIMEOUT:g} s (busy)'}

    def every(self) -> list:
        return list(self.pooled.values()) + ([self.detached] if self.detached is not None else [])

    async def close(self):
        """Closes every client and the code helper they share (tick mods run in the agent and go on)."""
        for tools in self.every():
            await tools.close()
            await tools.client.close()
        self.pooled.clear()
        self.detached = None


__all__ = ['TARGET', 'TARGETS_TIMEOUT', 'Agent', 'NO_AGENT', 'Pool', 'TargetError', 'exe_stem', 'live', 'listing', 'process_alive',
           'resolve', 'summary']
