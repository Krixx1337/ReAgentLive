"""`python -m reagentlive console [--prefix P] [--pid N] [--json] [--verbose]`: watch every running agent,
read-only.

It renders what `reagentlive.board.Watch` reads (each agent's status section and board): per agent its exe
and pid, state, uptime, whether its tick is armed and its rate, the tick mods' share of the tick budget and
its Lua memory; its named sessions, tick mods first (state, strikes and restarts, per-tick cost, uptime, the
reason a mod waits, pauses, is held or went off, the note); and the latest events, a session's repeated notes on one
line. --verbose adds the agent's generation, build, endpoint, engine tick age, connections and sessions, and
each row's owner, calls, ticks and skipped ticks. It polls 4 times a second, waits for an agent when there is none, follows an agent across a
takeover and drops it when its process exits. It never connects, calls or writes: it takes no connection
slot and no tick share, and closing it changes nothing.

Without --prefix it lists every prefix's agents; --pid follows one process. --json prints one JSON object per
line instead of the screen, with every field: every message of the Watch (agent found, gone, waiting or replaced; each event;
lost counts), a snapshot when anything changed (at most once a second), and {"type": "waiting"} while no
agent runs. Ctrl+C ends it (exit 0).
"""
from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable

from ..board import Watch
from ..client.status import tick_count_ms

POLL = 0.25          # seconds between reads
SNAPSHOT_GAP = 1.0   # the least seconds between two JSON snapshots
EVENTS_SHOWN = 20
CLEAR = '\x1b[H\x1b[2J'


def _line(value: dict) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _clock(ms: int, now_ms: int) -> str:
    """An event's GetTickCount64 as local wall time."""
    return time.strftime('%H:%M:%S', time.localtime(time.time() - (now_ms - ms) / 1000))


def event_text(message: dict, now_ms: int) -> str:
    where = f"{message['prefix']}:{message['pid']}"
    kind = message['type']
    if kind == 'event':
        session = f" {message['session']}" if message['session'] else ''
        return f"{_clock(message['ms'], now_ms)} {where}{session} {message['kind']}: {message['text']}"
    stamp = time.strftime('%H:%M:%S')
    if kind == 'lost':
        return f"{stamp} {where} {message['count']} events lost (the ring lapped this reader)"
    detail = message.get('why') or (f"generation {message['from']} -> {message['to']}" if 'to' in message else '')
    return f"{stamp} {where} agent {message['event']}" + (f': {detail}' if detail else '')


class Events:
    """The latest event lines. A note from a session whose earlier note is still shown replaces that line,
    counted ("x12"), so a mod noting every tick takes one line."""

    def __init__(self, size: int = EVENTS_SHOWN):
        self.size = size
        self.lines: list[list] = []   # [key, text, count]; key set for notes only

    def add(self, message: dict, now_ms: int):
        text = event_text(message, now_ms)
        key = None
        if message['type'] == 'event' and message['kind'] == 'note':
            key = (message['prefix'], message['pid'], message['session'])
            for index, line in enumerate(self.lines):
                if line[0] == key:
                    del self.lines[index]
                    self.lines.append([key, text, line[2] + 1])
                    return
        self.lines.append([key, text, 1])
        del self.lines[:-self.size]

    def __iter__(self):
        return iter(text + (f' (x{count})' if count > 1 else '') for _, text, count in self.lines)


def _cell(value, width: int) -> str:
    text = '-' if value is None or value == '' else str(value)
    return text[:width - 1].ljust(width)


def _span(ms) -> str | None:
    """A duration: 45s, 12m, 3h05m."""
    if ms is None:
        return None
    seconds = max(0, int(ms // 1000))
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m'
    return f'{seconds // 3600}h{seconds % 3600 // 60:02d}m'


def _mib(count: int) -> str:
    return f'{count / (1 << 20):.1f}'


ARMED_MS = 2000   # an engine tick this recent: the tick is armed
AGENT_STATES = {'live': 'connected', 'waiting': 'waiting', 'unreadable': 'gone'}


def _head(agent: dict, verbose: bool) -> str:
    """exe pid N  state  up T  tick armed, 120/s  mods X us (Y% of tick)  Lua a/b MiB"""
    parts = [f"{agent.get('exe') or agent['prefix']} pid {agent['pid']}",
             AGENT_STATES.get(agent['state'], agent['state']) + (f": {agent['why']}" if agent.get('why') else '')]
    if agent.get('uptime_ms') is not None:
        parts.append(f"up {_span(agent['uptime_ms'])}")
    if 'tick' in agent:
        age, rate = agent.get('last_engine_tick_age_ms'), agent.get('ticks_per_second')
        armed = 'armed' if age is not None and age < ARMED_MS else 'not armed'
        parts.append(f"tick {armed}" + (f', {rate:g}/s' if rate is not None else ''))
    if agent.get('tick_budget_us'):
        share = 100 * agent['mod_cost_us'] / agent['tick_budget_us']
        parts.append(f"mods {agent['mods']}, {agent['mod_cost_us']} us ({share:.0f}% of tick)")
    if agent.get('lua_cap_bytes'):
        parts.append(f"Lua {_mib(agent['lua_bytes'])}/{_mib(agent['lua_cap_bytes'])} MiB")
    if verbose:
        if 'generation' in agent:
            parts.append(f"prefix {agent['prefix']}  gen {agent['generation']}  build {agent.get('build') or '?'}  "
                         f"endpoint {agent.get('endpoint') or '-'}")
        if 'tick' in agent:
            age = agent.get('last_engine_tick_age_ms')
            parts.append(f"tick {agent['tick']} ({agent.get('last_tick')}), engine tick "
                         f"{'-' if age is None else f'{age} ms ago'}")
        if 'connections' in agent:
            parts.append(f"connections {agent['connections']}  sessions {agent['sessions']}")
    return '  '.join(parts)


COLUMNS = (('NAME', 22), ('STATE', 10), ('STRIKES', 8), ('RESTARTS', 9), ('AVG us', 8), ('MAX us', 8), ('UP', 7))
VERBOSE_COLUMNS = (('OWNER', 7), ('CALLS', 7), ('TICKS', 9), ('SKIPPED', 8))


def _row(row: dict, verbose: bool) -> str:
    mod = row['name'].startswith('mod:')
    cells = [row['name'], row['state'], f"{row['strikes']}/3" if mod else None, row['restarts'] if mod else None,
             row['cost_avg_us'], row['cost_max_us'], _span(row.get('uptime_ms'))]
    columns = COLUMNS
    if verbose:
        cells += [row['owner'] or 'agent', row['calls'], row['ticks'], row['skipped'] if mod else None]
        columns = COLUMNS + VERBOSE_COLUMNS
    text = ''.join(_cell(cell, width) for cell, (_, width) in zip(cells, columns))
    tail = [part for part in (row.get('reason'), row['note']) if part]
    return '  ' + text + '  '.join(tail)


def render(snapshot: dict, events, *, prefix: str | None, pid: int | None, verbose: bool = False) -> str:
    """The screen: a header line per agent, its sessions (tick mods first), then the latest events.
    verbose adds the agent's prefix, generation, build, endpoint, engine tick age, connections and sessions,
    and each row's owner, calls, ticks and skipped ticks."""
    scope = f'pid {pid}' if pid is not None else f'prefix {prefix}' if prefix else 'every prefix'
    out = [f'reagentlive console ({scope}; read-only; Ctrl+C quits)  {time.strftime("%H:%M:%S")}', '']
    agents = snapshot['agents']
    if not agents:
        out.append('waiting for an agent...')
    for agent in agents:
        out.append(_head(agent, verbose))
        rows = agent.get('rows') or []
        if rows:
            titles = COLUMNS + (VERBOSE_COLUMNS if verbose else ())
            out.append('  ' + ''.join(_cell(title, width) for title, width in titles) + 'REASON / NOTE')
            out.extend(_row(row, verbose) for row in rows)
        hidden = agent.get('sessions', 0) - len(rows)
        if hidden > 0:
            out.append(f'  (+{hidden} sessions past the board\'s rows)')
        out.append('')
    out.append('events')
    out.extend('  ' + line for line in events)
    return '\n'.join(out)


def _enable_ansi():
    """Lets a Windows console take the screen's escape codes."""
    if sys.platform != 'win32' or not sys.stdout.isatty():
        return
    import ctypes
    kernel = ctypes.WinDLL('kernel32')
    handle = kernel.GetStdHandle(-11)
    mode = ctypes.c_uint32()
    if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel.SetConsoleMode(handle, mode.value | 0x0004)   # ENABLE_VIRTUAL_TERMINAL_PROCESSING


def run(prefix: str | None, pid: int | None, *, as_json: bool, verbose: bool = False, watch: Watch | None = None,
        emit: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic, polls: int | None = None) -> int:
    """The loop: `polls` reads (None: until Ctrl+C). Tests pass a Watch over fake targets."""
    watch = watch or Watch(prefix, pid)
    emit = emit or (lambda text: print(text, flush=True))
    events = Events()
    last_snapshot, snapshot_at, waiting_said = None, None, False
    if not as_json:
        _enable_ansi()
    try:
        count = 0
        while polls is None or count < polls:
            count += 1
            messages = watch.poll()
            snapshot = watch.snapshot()
            now = clock()
            if as_json:
                for message in messages:
                    emit(_line(message))
                if not snapshot['agents']:
                    if not waiting_said:
                        emit(_line({'type': 'waiting', 'prefix': prefix, 'pid': pid}))
                        waiting_said = True
                else:
                    waiting_said = False
                    if snapshot != last_snapshot and (snapshot_at is None or now - snapshot_at >= SNAPSHOT_GAP):
                        emit(_line(snapshot))
                        last_snapshot, snapshot_at = snapshot, now
            else:
                now_ms = tick_count_ms()
                for message in messages:
                    events.add(message, now_ms)
                emit(CLEAR + render(snapshot, events, prefix=prefix, pid=pid, verbose=verbose))
            if polls is None or count < polls:
                sleep(POLL)
    except KeyboardInterrupt:
        pass
    finally:
        watch.close()
    return 0
