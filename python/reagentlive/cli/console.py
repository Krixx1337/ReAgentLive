"""`python -m reagentlive console [--prefix P] [--pid N] [--json]`: watch every running agent, read-only.

It renders what `reagentlive.board.Watch` reads (each agent's status section and board): the agents, their
tick, connections and named sessions (owner, calls, ticks, per-tick cost, note; tick mods first), and the
latest events. It polls 4 times a second, waits for an agent when there is none, follows an agent across a
takeover and drops it when its process exits. It never connects, calls or writes: it takes no connection
slot and no tick share, and closing it changes nothing.

Without --prefix it lists every prefix's agents; --pid follows one process. --json prints one JSON object per
line instead of the screen: every message of the Watch (agent found, gone, waiting or replaced; each event;
lost counts), a snapshot when anything changed (at most once a second), and {"type": "waiting"} while no
agent runs. Ctrl+C ends it (exit 0).
"""
from __future__ import annotations

import json
import sys
import time
from collections import deque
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


def _cell(value, width: int) -> str:
    text = '-' if value is None else str(value)
    return text[:width].ljust(width)


def render(snapshot: dict, events, *, prefix: str | None, pid: int | None) -> str:
    """The screen: a header line per agent, its sessions, then the latest events."""
    scope = f'pid {pid}' if pid is not None else f'prefix {prefix}' if prefix else 'every prefix'
    out = [f'reagentlive console ({scope}; read-only; Ctrl+C quits)  {time.strftime("%H:%M:%S")}', '']
    agents = snapshot['agents']
    if not agents:
        out.append('waiting for an agent...')
    for agent in agents:
        head = f"{agent['prefix']} pid {agent['pid']}"
        if agent['state'] != 'live':
            head += f"  [{agent['state']}{': ' + agent['why'] if agent.get('why') else ''}]"
        if 'generation' in agent:
            head += f"  gen {agent['generation']}  build {agent.get('build', '?')}"
        if 'tick' in agent:
            rate = agent.get('ticks_per_second')
            age = agent.get('last_tick_age_ms')
            head += (f"  tick {agent['tick']} ({rate if rate is not None else '?'}/s, {agent.get('last_tick')}, "
                     f"{age if age is not None else '?'} ms ago)")
        if 'connections' in agent:
            head += f"  connections {agent['connections']}  sessions {agent['sessions']}"
        out.append(head)
        rows = agent.get('rows') or []
        if rows:
            out.append('  ' + ''.join(_cell(title, width) for title, width in COLUMNS) + 'NOTE')
            for row in rows:
                cells = [row['name'], row['state'], row['owner'], row['calls'], row['ticks'], row['cost_avg_us'],
                         row['cost_max_us'], row['cost_last_us']]
                out.append('  ' + ''.join(_cell(cell, width) for cell, (_, width) in zip(cells, COLUMNS)) + row['note'])
        hidden = agent.get('sessions', 0) - len(rows)
        if hidden > 0:
            out.append(f'  (+{hidden} sessions past the board\'s rows)')
        out.append('')
    out.append('events')
    out.extend('  ' + line for line in events)
    return '\n'.join(out)


COLUMNS = (('SESSION', 24), ('STATE', 9), ('OWNER', 7), ('CALLS', 7), ('TICKS', 9), ('AVG us', 8), ('MAX us', 8),
           ('LAST us', 9))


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


def run(prefix: str | None, pid: int | None, *, as_json: bool, watch: Watch | None = None,
        emit: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic, polls: int | None = None) -> int:
    """The loop: `polls` reads (None: until Ctrl+C). Tests pass a Watch over fake targets."""
    watch = watch or Watch(prefix, pid)
    emit = emit or (lambda text: print(text, flush=True))
    events: deque[str] = deque(maxlen=EVENTS_SHOWN)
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
                events.extend(event_text(message, now_ms) for message in messages)
                emit(CLEAR + render(snapshot, events, prefix=prefix, pid=pid))
            if polls is None or count < polls:
                sleep(POLL)
    except KeyboardInterrupt:
        pass
    finally:
        watch.close()
    return 0
