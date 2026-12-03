"""`python -m reagentlive console [--prefix P] [--pid N] [--details] [--json] [--verbose] [--close-with-game]`:
watch every running agent, read-only.

By default it shows the player view: per game its state in a word, its mods in plain words (broken first, then
waiting, then running), the mods' share of a frame, and the latest activity rewritten for someone who only
injects (console_words.py holds every rewrite; a text no rule knows shows as is). --details shows the developer
view below instead. Both set the window's title to the game's name.

--details renders what `reagentlive.board.Watch` reads (each agent's status section and board): per agent its exe
and pid, state, uptime, whether its tick is armed and its rate, the tick mods' share of the tick budget and
its Lua memory; its named sessions, tick mods first (state, strikes and restarts, per-tick cost, uptime, the
reason a mod waits, pauses or went off, a slow note for a mod whose on_tick overran its budget, the note); and the latest events, a session's repeated notes on one
line. --verbose (implies --details) adds the agent's generation, build, endpoint, engine tick age, connections and sessions, and
each row's owner, calls, ticks and overruns. It polls 4 times a second, waits for an agent when there is none, follows an agent across a
takeover and drops it when its process exits. It never connects, calls or writes: it takes no connection
slot and no tick share, and closing it changes nothing.

On a terminal with Rich installed the screen is a Rich live view (console_rich.py: states and errors in
colour); otherwise, or when the output is not a terminal, the plain text screen below.

Without --prefix it lists every prefix's agents; --pid follows one process. --json prints one JSON object per
line instead of the screen, with every field: every message of the Watch (agent found, gone, waiting or replaced; each event;
lost counts), a snapshot when anything changed (at most once a second), and {"type": "waiting"} while no
agent runs. Ctrl+C ends it (exit 0).

--close-with-game (with --prefix and --pid; what a host passes when it opens the console on inject) follows
that process only and holds the mutex `Local\\<prefix>-<pid>-console`, so a re-inject does not open a second
one (a second console finding it held ends at once). When the process exits it closes after GRACE seconds,
unless something went wrong (keep_open_reasons): then it says why and stays until the user closes it.
"""
from __future__ import annotations

import ctypes
import json
import re
import sys
import time
import traceback
from collections.abc import Callable
from ctypes import wintypes

from ..board import Watch
from ..client.status import ARMED_MS, tick_count_ms
from . import console_words as words

POLL = 0.25          # seconds between reads
SNAPSHOT_GAP = 1.0   # the least seconds between two JSON snapshots
EVENTS_SHOWN = words.EVENTS_SHOWN
CLEAR = '\x1b[H\x1b[2J'
GRACE = 5.0          # seconds a console closing with its game stays after a clean exit
RECENT_MS = 30_000   # an error this recent when the game exits keeps the console open
STATUS_CONTROL_C_EXIT = 0xC000013A


def _line(value: dict) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def event_text(message: dict, now_ms: int) -> str:
    where = f"{message['prefix']}:{message['pid']}"
    kind = message['type']
    if kind == 'event':
        session = f" {message['session']}" if message['session'] else ''
        return f"{words.clock(message['ms'], now_ms)} {where}{session} {message['kind']}: {message['text']}"
    stamp = time.strftime('%H:%M:%S')
    if kind == 'lost':
        return f"{stamp} {where} {message['count']} events lost (the ring lapped this reader)"
    detail = message.get('why') or (f"generation {message['from']} -> {message['to']}" if 'to' in message else '')
    return f"{stamp} {where} agent {message['event']}" + (f': {detail}' if detail else '')


# Words in a host's or the agent's own event (kind "agent") that mark a problem, matched as whole words
# ("mirror" or "no errors" are not trouble).
TROUBLE = re.compile(r'\b(?:crash(?:ed|es)?|could not|not started|not added|failed|refused|error|not opened)\b')


def level(message: dict) -> str:
    """How bad a Watch message is: 'error', 'warn' or ''. Errors show red and, when recent at the game's exit,
    keep a console closing with its game open."""
    kind = message['type']
    if kind == 'lost':
        return 'warn'
    if kind == 'agent':
        event = message['event']
        if event == 'unreadable':
            return 'error'
        if event == 'waiting' or (event == 'gone' and message.get('why') != 'the process exited'):
            return 'warn'
        return ''
    if kind != 'event':
        return ''
    text, low = message['text'], message['text'].lower()
    if message['kind'] == 'call_failed':
        return 'error'
    if message['kind'] == 'mod':
        if text.startswith(('off', 'stopped; on_stop failed')):
            return 'error'
        if text.startswith(('restart', 'waiting', 'paused')):
            return 'warn'
    if message['kind'] == 'session_close' and 'fault' in low:
        return 'error'
    if message['kind'] == 'agent':
        if TROUBLE.search(low):
            return 'error'
        if 'not armed' in low:
            return 'warn'
    return ''


class Events:
    """The latest event lines. A note from a session whose earlier note is still shown replaces that line,
    counted ("x12"), so a mod noting every tick takes one line."""

    def __init__(self, size: int = EVENTS_SHOWN):
        self.size = size
        self.lines: list[list] = []   # [key, text, count, level]; key set for notes only

    def add(self, message: dict, now_ms: int):
        text = event_text(message, now_ms)
        key = None
        if message['type'] == 'event' and message['kind'] == 'note':
            key = (message['prefix'], message['pid'], message['session'])
            for index, line in enumerate(self.lines):
                if line[0] == key:
                    del self.lines[index]
                    self.lines.append([key, text, line[2] + 1, ''])
                    return
        self.lines.append([key, text, 1, level(message)])
        del self.lines[:-self.size]

    def entries(self):
        """(text, count, level) per line, oldest first."""
        return ((text, count, lvl) for _, text, count, lvl in self.lines)

    def __iter__(self):
        return iter(text + (f' (x{count})' if count > 1 else '') for text, count, _ in self.entries())


def _cell(value, width: int) -> str:
    text = '-' if value is None or value == '' else str(value)
    return text[:width - 1].ljust(width)


def _mib(count: int) -> str:
    return f'{count / (1 << 20):.1f}'


AGENT_STATES = {'live': 'connected', 'waiting': 'waiting', 'unreadable': 'gone'}


def _head(agent: dict, verbose: bool) -> str:
    """exe pid N  state  up T  tick armed, 120/s  mods X us (Y% of tick)  Lua a/b MiB"""
    parts = [f"{agent.get('exe') or agent['prefix']} pid {agent['pid']}",
             AGENT_STATES.get(agent['state'], agent['state']) + (f": {agent['why']}" if agent.get('why') else '')]
    if agent.get('uptime_ms') is not None:
        parts.append(f"up {words.span(agent['uptime_ms'])}")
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
VERBOSE_COLUMNS = (('OWNER', 7), ('CALLS', 7), ('TICKS', 9), ('OVERRUNS', 9))


def row_cells(row: dict, verbose: bool) -> list:
    """A row's cells in COLUMNS order (VERBOSE_COLUMNS added with verbose); None is an empty cell."""
    mod = row['name'].startswith('mod:')
    cells = [row['name'], row['state'], f"{row['strikes']}/3" if mod else None, row['restarts'] if mod else None,
             row['cost_avg_us'], row['cost_max_us'], words.span(row.get('uptime_ms'))]
    if verbose:
        cells += [row['owner'] or 'agent', row['calls'], row['ticks'], row['overruns'] if mod else None]
    return cells


def slow_note(row: dict) -> str:
    """A mod whose on_tick ran past its Lua budget (soft: no strike): 'slow: N overruns', else ''."""
    count = row.get('overruns') or 0
    return f"slow: {count} overrun{'s' if count != 1 else ''}" if row['name'].startswith('mod:') and count else ''


def _row(row: dict, verbose: bool) -> str:
    columns = COLUMNS + (VERBOSE_COLUMNS if verbose else ())
    text = ''.join(_cell(cell, width) for cell, (_, width) in zip(row_cells(row, verbose), columns))
    tail = [part for part in (row.get('reason'), slow_note(row), row['note']) if part]
    return '  ' + text + '  '.join(tail)


def title(prefix: str | None, pid: int | None) -> str:
    scope = f'pid {pid}' if pid is not None else f'prefix {prefix}' if prefix else 'every prefix'
    return f'reagentlive console ({scope}; read-only; Ctrl+C quits)  {time.strftime("%H:%M:%S")}'


def render(snapshot: dict, events, *, prefix: str | None, pid: int | None, verbose: bool = False,
           footer: list[str] | None = None) -> str:
    """The screen: a header line per agent, its sessions (tick mods first), then the latest events.
    verbose adds the agent's prefix, generation, build, endpoint, engine tick age, connections and sessions,
    and each row's owner, calls, ticks and overruns. footer: the closing lines of a console that
    closes with its game."""
    out = [title(prefix, pid), '']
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
    if footer:
        out.append('')
        out.extend(footer)
    return '\n'.join(out)


# The player view (the default): per game a header (its name, its state in a word), its mods in plain words, the
# game impact, the latest activity and where the mods folder is. Lines of (text, style) pieces: the plain screen
# joins the text, the Rich one styles it (console_rich.player_screen); game text is never markup either way.
PLAYER_STYLES = {'ok': 'green', 'warn': 'yellow', 'error': 'red', '': ''}
FOLDER_HINT = 'Drop .lua files there and re-inject. You can close this window any time.'


def window_title(snapshot: dict) -> str:
    agents = snapshot['agents']
    return f'ReAgentLive - {words.game_name(agents[0])}' if len(agents) == 1 else 'ReAgentLive'


def set_window_title(text: str):
    if sys.platform == 'win32':
        ctypes.WinDLL('kernel32').SetConsoleTitleW(ctypes.c_wchar_p(text))


def _header(title: str, symbol: str, status: str, level: str, width: int) -> list:
    right = f'{symbol} {status}'
    return [(title, 'bold'), (' ' * max(2, width - 1 - len(title) - len(right)), ''), (right, PLAYER_STYLES[level])]


def _activity(entries: list, symbols: dict, limit: int | None) -> list:
    if limit is not None:
        entries = entries[len(entries) - limit:] if limit else []
    if not entries:
        return [[('  nothing yet', 'dim')]]
    lines = []
    for stamp, symbol, text, count, level in entries:
        style = PLAYER_STYLES[level]
        line = [(f'  {stamp}  ', 'dim')]
        if symbol:
            line.append((symbols[symbol] + ' ', style))
        line.append((text, style))
        if count > 1:
            line.append((f' (x{count})', 'dim'))
        lines.append(line)
    return lines


def _game(agent: dict, events, symbols: dict, width: int, closed: bool, limit: int | None) -> list:
    game = (agent['prefix'], agent['pid'])
    symbol, status, level = words.header_status(agent, events.arm.get(game), closed=closed)
    out = [_header(f'ReAgentLive - {words.game_name(agent)}', symbols[symbol], status, level, width), [],
           [('MODS', 'bold')]]
    rows = words.mod_rows(agent)
    names = [words.mod_name(row['name']) for row in rows]
    wide = max([12] + [len(name) for name in names]) + 2
    mark = max(len(symbols[key]) for key in ('ok', 'error', 'wait', 'idle'))
    for row, name in zip(rows, names):
        symbol, text, level = words.mod_status(row, symbols)
        style = PLAYER_STYLES[level]
        out.append([('  ', ''), (symbols[symbol].ljust(mark), style), (' ', ''), (name.ljust(wide), ''),
                    (text, style)])
    if not rows:
        out.append([('  none', 'dim')])
    impact = words.impact(agent)
    if impact:
        out += [[], [(impact[0], PLAYER_STYLES[impact[1]])]]
    out += [[], [('ACTIVITY', 'bold')]] + _activity(events.entries(game), symbols, limit)
    folder = events.folder.get(game) or words.mods_folder(agent)
    return out + [[], [(f'Mods folder: {folder}', 'dim')], [(FOLDER_HINT, 'dim')]]


def player_lines(snapshot: dict, events, *, symbols: dict, width: int = 80, footer: list[str] | None = None,
                 footer_level: str = '', closed: bool = False, height: int | None = None) -> list[list]:
    """The player view as lines of (text, style) pieces. events: a console_words.PlayerEvents. closed: the game
    exited. height (the terminal's lines): the activity is cut to what fits, at least 3 lines, newest kept."""
    agents = snapshot['agents']

    def build(limit):
        out = []
        if not agents:
            symbol, status, level = words.header_status(None, None, closed=closed)
            out += [_header('ReAgentLive', symbols[symbol], status, level, width), [], [('ACTIVITY', 'bold')]]
            out += _activity(events.entries(), symbols, limit)
        for index, agent in enumerate(agents):
            out += ([[]] if index else []) + _game(agent, events, symbols, width, closed, limit)
        if footer:
            out += [[]] + [[(line, PLAYER_STYLES[footer_level])] for line in footer]
        return out
    if not height:
        return build(None)
    blocks = max(1, len(agents))
    used = len(build(0)) - blocks   # every line but the activity's ("nothing yet" stands in for it)
    return build(max(3, (height - 1 - used) // blocks))


def render_player(snapshot: dict, events, *, symbols: dict, footer: list[str] | None = None, closed: bool = False,
                  width: int = 80) -> str:
    """The plain player screen."""
    lines = player_lines(snapshot, events, symbols=symbols, width=width, footer=footer, closed=closed)
    return '\n'.join(''.join(text for text, _ in line) for line in lines)


def _enable_ansi():
    """Lets a Windows console take the screen's escape codes."""
    if sys.platform != 'win32' or not sys.stdout.isatty():
        return
    kernel = ctypes.WinDLL('kernel32')
    handle = kernel.GetStdHandle(-11)
    mode = ctypes.c_uint32()
    if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel.SetConsoleMode(handle, mode.value | 0x0004)   # ENABLE_VIRTUAL_TERMINAL_PROCESSING


# Closing with the game
if sys.platform == 'win32':
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
else:  # pragma: no cover - the agent is Windows-only
    _k32 = None

ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WAIT_TIMEOUT = 0x102


def mutex_name(prefix: str, pid: int) -> str:
    """The mutex a console closing with its game holds; the host opens no console while it exists."""
    return f'Local\\{prefix}-{pid}-console'


def hold_mutex(prefix: str, pid: int):
    """This console's mutex (a handle kept until the process ends); False when another console holds it; None
    when it could not be created (the console goes on without it)."""
    handle = _k32.CreateMutexW(None, False, mutex_name(prefix, pid))
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _k32.CloseHandle(handle)
        return False
    return handle


class Game:
    """The followed process: whether it exited, and its exit code."""

    def __init__(self, pid: int):
        self.handle = _k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)

    def exited(self) -> bool:
        return not self.handle or _k32.WaitForSingleObject(self.handle, 0) != WAIT_TIMEOUT

    def exit_code(self) -> int | None:
        code = wintypes.DWORD()
        if self.handle and _k32.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            return code.value
        return None

    def close(self):
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None


def crash_text(exit_code: int | None) -> str | None:
    """'exit code 0x...' when the exit code is an NTSTATUS error (Ctrl+C's aside), else None."""
    if exit_code is not None and exit_code & 0xC0000000 == 0xC0000000 and exit_code != STATUS_CONTROL_C_EXIT:
        return f'exit code 0x{exit_code:08X}'
    return None


def keep_open_reasons(exit_code: int | None, agent: dict | None, errors: list[tuple[int, str]],
                      now_ms: int) -> list[str]:
    """Why a console closing with its game stays open: the game crashed (an NTSTATUS error exit code), the agent
    was never seen or had stopped, a mod is off, or an error event came in the last RECENT_MS. [] closes it.
    The player view says the same in words (console_words.closing_reasons)."""
    reasons = []
    crashed = crash_text(exit_code)
    if crashed:
        reasons.append(f'the game crashed ({crashed})')
    if agent is None:
        reasons.append('no agent was seen in the game')
    elif agent.get('state') != 'live':
        reasons.append('the agent had stopped before the game exited')
    for row in (agent or {}).get('rows') or []:
        if row['state'] == 'off':
            reasons.append(f"{row['name']} is off" + (f": {row['reason']}" if row.get('reason') else ''))
    recent = [text for ms, text in errors if now_ms - ms <= RECENT_MS]
    reasons.extend(recent[-3:])
    return reasons


def _rich_console():
    """A Rich console for the screen, or None: no Rich, or the output is not a terminal."""
    if not sys.stdout.isatty():
        return None
    try:
        from rich.console import Console
    except ImportError:
        return None
    return Console()


def _wait_enter():
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def run(prefix: str | None, pid: int | None, *, as_json: bool, details: bool = False, verbose: bool = False,
        watch: Watch | None = None, emit: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
        polls: int | None = None, close_with_game: bool = False, game=None,
        wait_close: Callable[[], None] | None = None, rich_console=None,
        set_title: Callable[[str], None] | None = None, symbols: dict | None = None) -> int:
    """The loop: `polls` reads (None: until Ctrl+C, or the game's exit with close_with_game). details (or verbose):
    the developer view, else the player view. Tests pass a Watch over fake targets, a fake game, a recording Rich
    console (rich_console) or emit (the plain screen), set_title and symbols (default: from the output's encoding).
    With close_with_game a Python error never closes the window at once: its traceback stays until Enter."""
    if close_with_game and (prefix is None or pid is None):
        raise ValueError('--close-with-game needs --prefix and --pid')
    wait_close = wait_close or _wait_enter
    options = dict(as_json=as_json, details=details or verbose, verbose=verbose, watch=watch, emit=emit, sleep=sleep,
                   clock=clock, polls=polls, close_with_game=close_with_game, game=game, wait_close=wait_close,
                   rich_console=rich_console, set_title=set_title, symbols=symbols)
    if not close_with_game:
        return _run(prefix, pid, **options)
    try:
        return _run(prefix, pid, **options)
    except KeyboardInterrupt:
        return 0
    except BaseException:   # noqa: BLE001 - shown, not swallowed: the window must not vanish with the reason
        traceback.print_exc()
        sys.stderr.flush()
        if not as_json:
            print('The console failed. Press Enter to close.', flush=True)
            wait_close()
        return 1


def _run(prefix, pid, *, as_json, details, verbose, watch, emit, sleep, clock, polls, close_with_game, game,
         wait_close, rich_console, set_title, symbols) -> int:
    emit_given = emit is not None
    emit = emit or (lambda text: print(text, flush=True))
    mutex = None
    if close_with_game:
        mutex = hold_mutex(prefix, pid)
        if mutex is False:
            emit(_line({'type': 'console', 'event': 'already open', 'prefix': prefix, 'pid': pid})
                 if as_json else f'a console already follows {prefix} pid {pid}')
            return 0
        game = game or Game(pid)
    watch = watch or Watch(prefix, pid)

    def release_mutex():
        nonlocal mutex
        if mutex:
            _k32.CloseHandle(mutex)
        mutex = None
    styled = None if as_json else rich_console or (None if emit_given else _rich_console())
    live = None
    if styled is not None:
        from rich.live import Live

        from . import console_rich
        live = Live(console=styled, auto_refresh=False, transient=False, redirect_stdout=False, redirect_stderr=False)
        live.start()
    elif not as_json:
        _enable_ansi()

    if set_title is None and not emit_given and rich_console is None and not as_json:
        set_title = set_window_title
    if symbols is None:
        encoding = styled.encoding if styled is not None else getattr(sys.stdout, 'encoding', '') or ''
        symbols = words.pick_symbols(encoding, getattr(styled, 'legacy_windows', False))
    titled = None

    def show(snapshot, footer=None, level_='', closed=False):
        nonlocal titled
        if set_title is not None and window_title(snapshot) != titled:
            titled = window_title(snapshot)
            set_title(titled)
        if live is not None:
            if details:
                screen = console_rich.screen(snapshot, events, prefix=prefix, pid=pid, verbose=verbose, footer=footer,
                                             footer_level=level_, height=styled.height)
            else:
                screen = console_rich.player_screen(snapshot, events, symbols=symbols, width=styled.width,
                                                    footer=footer, footer_level=level_, closed=closed,
                                                    height=styled.height)
            live.update(screen, refresh=True)
        elif details:
            emit(CLEAR + render(snapshot, events, prefix=prefix, pid=pid, verbose=verbose, footer=footer))
        else:
            emit(CLEAR + render_player(snapshot, events, symbols=symbols, footer=footer, closed=closed))

    events = Events() if details else words.PlayerEvents()
    errors: list[tuple[int, str, str]] = []   # (ms, raw text, shown text) per error message: the keep-open rule
    last_snapshot, snapshot_at, waiting_said = None, None, False
    followed = None   # the followed pid's agent in the last snapshot
    exiting = False   # the Watch said the followed process exited: its agent leaving is no stop
    try:
        count = 0
        while polls is None or count < polls:
            count += 1
            if close_with_game and game.exited():
                return _game_exited(game, followed, errors, as_json=as_json, details=details, emit=emit, show=show,
                                    snapshot=watch.snapshot(), live=live, sleep=sleep, wait_close=wait_close,
                                    release_mutex=release_mutex, prefix=prefix, pid=pid)
            messages = watch.poll()
            snapshot = watch.snapshot()
            now = clock()
            now_ms = tick_count_ms()
            for message in messages:
                lvl = level(message)
                shown = None
                if not as_json:
                    shown = events.add(message, now_ms) if details else events.add(message, now_ms, lvl)
                if lvl == 'error':
                    raw = event_text(message, now_ms)
                    errors.append((message.get('ms', now_ms), raw, shown or raw))
            del errors[:-50]
            if close_with_game:
                exiting = exiting or any(
                    message['type'] == 'agent' and message['event'] == 'gone' and message.get('pid') == pid
                    and message.get('why') == 'the process exited' for message in messages)
                found = next((agent for agent in snapshot['agents'] if agent['pid'] == pid), None)
                if found is not None:
                    followed = found
                elif followed is not None and not exiting:   # dropped while the game runs: the agent is gone
                    followed = {**followed, 'state': 'gone'}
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
                show(snapshot)
            if polls is None or count < polls:
                sleep(POLL)
    except KeyboardInterrupt:
        pass
    finally:
        if live is not None:
            live.stop()
        watch.close()
        if game is not None and hasattr(game, 'close'):
            game.close()
        release_mutex()
    return 0


def _game_exited(game, followed, errors, *, as_json, details, emit, show, snapshot, live, sleep, wait_close,
                 release_mutex, prefix, pid) -> int:
    """The followed game exited: close after GRACE s, or say why not and wait for the user."""
    code = game.exit_code()
    now_ms = tick_count_ms()
    reasons = keep_open_reasons(code, followed, [(ms, raw) for ms, raw, _ in errors], now_ms)
    if as_json:
        emit(_line({'type': 'game', 'event': 'exited', 'prefix': prefix, 'pid': pid, 'exit_code': code,
                    'keep_open': reasons}))
        return 0
    if not details and followed is not None and all(agent['pid'] != pid for agent in snapshot['agents']):
        snapshot = {**snapshot, 'agents': snapshot['agents'] + [followed]}   # the game's block stays, closed
    if not reasons:
        show(snapshot, [f'game exited (pid {pid}); closing in {GRACE:g} s'] if details else
             [f'Game closed. This window closes in {GRACE:g} s.'], 'ok', closed=True)
        sleep(GRACE)
        return 0
    if details:
        footer = [f'game exited (pid {pid}); this window stays open:'] + [f'  - {reason}' for reason in reasons]
    else:
        said = words.closing_reasons(crash_text(code), followed, [(ms, shown) for ms, _, shown in errors], now_ms,
                                     RECENT_MS)
        footer = ['Game closed. Something went wrong:'] + [f'  - {reason}' for reason in said]
    show(snapshot, footer + ['Press Enter to close.'], 'error', closed=True)
    if live is not None:
        live.stop()
    release_mutex()   # the game is gone: a new process with its pid may get a console while this one waits
    wait_close()
    return 0
