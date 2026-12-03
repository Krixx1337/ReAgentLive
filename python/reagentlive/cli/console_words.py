"""The console's player view in words: the board's raw texts (events, mod states, reasons) as plain words for
someone who only injects, with what to do about a problem. Only the player view uses them: the board, the agent,
`--details` and `--json` keep the raw texts, so other frontends and the AI see the same data.

Every rule matches what the agent, its mod supervisor, the autoload host and the engine modules emit (the raw
texts are listed beside each table). A text no rule knows passes through unchanged.
"""
from __future__ import annotations

import ntpath
import re
import time

from .. import paths

MAX_STRIKES = 3
FRAME_US = 16_667      # a 60 fps frame: the game impact's measure
HEAVY_PERCENT = 10     # above this share of a frame the impact line warns
EVENTS_SHOWN = 20

SYMBOLS = {'ok': '✓', 'error': '✗', 'wait': '‖', 'live': '●', 'idle': '○', 'dot': '·'}
ASCII_SYMBOLS = {'ok': '[ok]', 'error': '[x]', 'wait': '[..]', 'live': '*', 'idle': 'o', 'dot': '-'}



def pick_symbols(encoding: str, legacy_windows: bool = False) -> dict:
    """The symbols for an output: the Unicode ones on a UTF-8 console, ASCII on an old one (a legacy Windows
    console or another code page)."""
    utf = (encoding or '').replace('-', '').lower().startswith('utf')
    return SYMBOLS if utf and not legacy_windows else ASCII_SYMBOLS


CHECK_HINT = 'Check the mod or ask your AI to fix it.'
ASK_HINT = 'Ask your AI to look at it.'
REINJECT_HINT = 'Try re-injecting; if it keeps happening, the game may not be supported yet.'


def clock(ms: int, now_ms: int) -> str:
    """An event's GetTickCount64 as local wall time."""
    return time.strftime('%H:%M:%S', time.localtime(time.time() - (now_ms - ms) / 1000))


def span(ms) -> str | None:
    """A duration: 45s, 12m, 3h05m."""
    if ms is None:
        return None
    seconds = max(0, int(ms // 1000))
    if seconds < 60:
        return f'{seconds}s'
    if seconds < 3600:
        return f'{seconds // 60}m'
    return f'{seconds // 3600}h{seconds % 3600 // 60:02d}m'


def mod_name(session: str) -> str:
    return session[4:] if session.startswith('mod:') else session


def game_name(agent: dict) -> str:
    """The game's exe without .exe (the agent's prefix when the exe is unknown)."""
    exe = agent.get('exe') or ''
    return (exe[:-4] if exe.lower().endswith('.exe') else exe) or agent['prefix']


def mods_folder(agent: dict) -> str:
    """Where the autoload host looks for this game's mods (its own `folder` event says the same)."""
    return ntpath.join(paths.home(), 'mods', game_name(agent))


# Problems: a mod's error (its `off` event, its row's reason `<kind>: <message>`, a restart's message) as
# (verb, what, hint). Raw texts: the Lua compiler's and runtime's `<file>:<line>: <message>`, the supervisor's
# `mod: ...`, `hang guard: ...` and `wall guard: ...`, `agent memory...`, and the autoload host's `autoload: <file> <why>`.
ERROR_KINDS = ('compile', 'runtime', 'stale_ref', 'fault', 'unavailable', 'limit', 'agent', 'helper')
HINTS = ('; if the target is not ready',)   # the supervisor's, cut off
AT_LINE = re.compile(r'^([^:\s]+):(\d+): (.*)$')
SYNTAX = re.compile(r" near (?:'.*'|<eof>)$")   # the Lua parser ends every syntax error so
STEPS = {'its text': 'load', 'on_start': 'start', 'on_tick': 'run a frame', 'on_stop': 'stop'}

AUTOLOAD_PROBLEMS = (   # `autoload: <file> <why>`
    (re.compile(r'^is UTF-16'), lambda m: ('stopped', 'the file is saved as UTF-16',
                                           'Re-save it as UTF-8, then re-inject.')),
    (re.compile(r'^is \d+ bytes, past the (\d+) KiB cap'),
     lambda m: ('stopped', f'the file is too big (max {m[1]} KB)', 'Make it smaller, then re-inject.')),
    (re.compile(r'^could not be (?:read|opened) \((.*)\)'),
     lambda m: ('stopped', f'the file could not be read ({m[1]})', 'Close any program that has it open, then '
                                                                     're-inject.')),
    (re.compile(r'^not started: at most (\d+) mods run at once'),
     lambda m: ('skipped', f'only {m[1]} mods can run at once', 'Remove a mod from the folder, then re-inject.')),
    (re.compile(r"^not started: the mod's text is \d+ bytes, past the (\d+) KiB cap"),
     lambda m: ('skipped', f'the file is too big (max {m[1]} KB)', 'Make it smaller, then re-inject.')),
    (re.compile(r"^not started: the agent's Lua memory is past half its cap"),
     lambda m: ('skipped', 'the mods are using too much memory', 'Remove a mod, then re-inject.')),
    (re.compile(r'^not started: (.*)'), lambda m: ('skipped', m[1], ASK_HINT)),
)


def explain(raw: str, strikes: int = 0) -> tuple[str, str, str]:
    """(verb, what, hint) for a mod's error message: 'stopped', 'line 3 has a typo (')' expected)', 'Fix the
    file, then re-inject.'. strikes: the mod's strikes when it went off (3: it failed 3 times running)."""
    text, kind = raw.strip(), ''
    head, sep, rest = text.partition(': ')
    if sep and head in ERROR_KINDS:
        text, kind = rest, head
    for hint in HINTS:
        text = text.split(hint, 1)[0]
    if text.startswith('autoload: '):
        _, _, why = text[len('autoload: '):].partition(' ')
        for pattern, words in AUTOLOAD_PROBLEMS:
            found = pattern.match(why)
            if found:
                return words(found)
        return 'stopped', why or text, ASK_HINT
    if text.startswith('mod: the mod defines no on_tick()'):
        return 'stopped', 'the mod has no on_tick function', CHECK_HINT
    found = re.match(r'^mod: (its text|on_start|on_tick|on_stop) ran past its (\d+) ms cap', text)
    if found:
        return 'stopped', f'the mod took too long to {STEPS[found[1]]} (over {int(found[2]) / 1000:g} s)', CHECK_HINT
    if text.startswith('hang guard: '):
        return 'stopped', 'the mod froze the game (it ran half a second in one frame)', CHECK_HINT
    if text.startswith('wall guard: '):
        return 'stopped', 'the mod froze the game (it held one frame for 5 seconds)', CHECK_HINT
    if text.startswith('agent memory'):
        return 'stopped', 'out of memory', 'Remove a mod, then re-inject.'
    found = AT_LINE.match(text)
    if found:
        source, line, message = found[1], found[2], found[3]
        where = f'line {line}' if source.lower().endswith('.lua') else f'{source} line {line}'
        if kind == 'compile' or (not kind and not strikes and SYNTAX.search(message)):
            return 'stopped', f'{where} has a typo ({message.split(" near ", 1)[0]})', \
                'Fix the file, then re-inject.'
        verb = f'stopped after {strikes} errors' if strikes >= MAX_STRIKES else 'stopped'
        return verb, f'{where}: {message}', CHECK_HINT
    return 'stopped', raw.strip(), ASK_HINT


def problem(raw: str, strikes: int = 0) -> str:
    """A mod's error as one line: what happened and what to do."""
    verb, what, hint = explain(raw, strikes)
    return f'{verb}: {what}. {hint}'


# The game tick: the autoload host's reason (`arming: <why>`, `tick not armed: <why>`) and its Draw arm's
# texts (the Unreal host's `why`: the Draw tick's state text, or `draw.arm() ... arms it` when it is off).
NOT_ARMED = (
    ('this host has no game-thread tick', 'this version has no game connection, so mods stay paused'),
    ('conflict:', "another program already hooks the game's drawing"),
    ('draw.arm()', 'it was not switched on'),
    ('off:', 'the connection was switched off'),
    ('found:', "the game's drawing was found but not hooked"),
    ('unknown', 'no reason given'),
)


def not_armed_words(why: str) -> str:
    for start, words in NOT_ARMED:
        if why.startswith(start):
            return words
    return why


def pause_words(reason: str) -> tuple[str, str, str]:
    """(symbol, text, level) for a paused mod's reason (the agent's no-tick reason)."""
    if reason.startswith('arming'):
        return 'idle', 'starting...', ''
    if reason == 'no game tick':
        return 'wait', 'waiting: the game is loading', 'warn'
    if reason.startswith('tick not armed'):
        return 'wait', 'waiting: not connected to the game', 'warn'
    return 'wait', f'waiting: {reason}', 'warn'


def mod_status(row: dict, symbols: dict) -> tuple[str, str, str]:
    """(symbol, text, level) for a mod's row; level 'ok', 'warn', 'error' or ''."""
    state, reason = row['state'], row.get('reason') or ''
    restarts = row.get('restarts') or 0
    again = f' (restarted {restarts} time{"s" if restarts != 1 else ""})' if restarts else ''
    if state == 'running':
        up = span(row.get('uptime_ms'))
        text = 'running' + (f' {symbols["dot"]} {up}' if up else '') + again
        if row.get('overruns'):   # soft: never a strike, a note
            return 'ok', text + ', slow at times (it can make the game stutter)', 'warn'
        return 'ok', text, 'ok'
    if state == 'starting':
        return 'idle', 'starting...', ''
    if state == 'paused':
        symbol, text, level = pause_words(reason)
        return symbol, text + again, level
    if state == 'waiting':
        if reason.startswith('restarting'):
            return 'wait', f'had a problem, restarting ({row.get("strikes") or 0} of {MAX_STRIKES})', 'warn'
        return 'wait', 'waiting: ' + ('not ready yet' if reason in ('', 'not ready') else reason) + again, 'warn'
    if state == 'off':
        return 'error', problem(reason, row.get('strikes') or 0) if reason else 'stopped', 'error'
    if state == 'stopping':
        return 'idle', 'stopping...', ''
    return 'idle', state, ''


RANK = {'error': 0, 'warn': 1}


def mod_rows(agent: dict) -> list[dict]:
    """The agent's tick mods (`mod:` rows), broken first, then waiting, then the rest; by name inside."""
    rows = [row for row in agent.get('rows') or [] if row['name'].startswith('mod:')]
    return sorted(rows, key=lambda row: (RANK.get(mod_status(row, ASCII_SYMBOLS)[2], 2), row['name'].lower()))


def impact(agent: dict) -> tuple[str, str] | None:
    """(text, level) for the mods' share of a 60 fps frame, or None when no mod runs."""
    if not any(row['state'] == 'running' for row in mod_rows(agent)):
        return None
    share = 100 * (agent.get('mod_cost_us') or 0) / FRAME_US
    if share < 1:
        return 'Game impact: under 1% of a frame', ''
    text = f'Game impact: about {round(share)}% of a frame'
    return (text + ': some mods are heavy', 'warn') if share > HEAVY_PERCENT else (text, '')


def header_status(agent: dict | None, arm: tuple[str, str] | None, *, closed: bool = False) -> tuple[str, str, str]:
    """(symbol, text, level) for a game's header. arm: the last ('arming' | 'armed' | 'not', why) its autoload host
    said, or None."""
    if closed:
        return 'idle', 'Game closed', ''
    if agent is None:
        return 'idle', 'Waiting for a game...', ''
    if agent['state'] != 'live':
        return 'live', 'Reconnecting...', 'warn'
    rows = mod_rows(agent)
    paused = [row.get('reason') or '' for row in rows if row['state'] == 'paused']
    not_armed = next((reason for reason in paused if reason.startswith('tick not armed')), None)
    if arm and arm[0] == 'not':
        not_armed = arm[1]
    if not_armed is not None:
        why = not_armed.partition(': ')[2] if not_armed.startswith('tick not armed') else not_armed
        return 'live', f'Not connected to the game: {not_armed_words(why)}', 'error'
    if (arm and arm[0] == 'arming') or any(reason.startswith('arming') for reason in paused) or \
            any(row['state'] == 'starting' for row in rows):
        return 'live', 'Starting...', ''
    if not rows:
        return 'live', 'Ready', ''
    return 'live', 'Running', 'ok'


# Activity: each Watch message as (symbol, text, level), or None when the player view hides it.
# The agent's own events (kind "agent"): `<name> <result>: <detail>` (module-state, takeover, session-dropped,
# request-failed, a failed check ...) and a host's `autoload: ...` and `console: ...` lines.
CRASH_SKIP = ('Last time the game crashed while mods were starting, so mods were skipped this time. Fix or remove '
              'the mod that crashed, then re-inject.')


class PlayerEvents:
    """The player view's activity: the latest shown lines, with what the rewriting needs to remember per game
    (the mods folder, the game tick's arming, why each mod paused, its strikes). A session's repeated notes take
    one line, counted ("x12")."""

    def __init__(self, size: int = EVENTS_SHOWN):
        self.size = size
        self.lines: list[list] = []        # [note key, game, stamp, symbol, text, count, level]
        self.folder: dict = {}             # game -> the mods folder its host named
        self.arm: dict = {}                # game -> ('arming' | 'armed' | 'not', why)
        self.paused: dict = {}             # (game, session) -> the reason it last paused
        self.strikes: dict = {}            # (game, session) -> the strikes its last restart said

    def add(self, message: dict, now_ms: int, level: str = '') -> str | None:
        """Adds a Watch message; returns the shown text, or None when hidden. level: the raw message's level
        (console.level), kept for a text no rule knows."""
        said = self.words(message, level)
        if said is None:
            return None
        symbol, text, lvl = said
        game = (message['prefix'], message['pid'])
        stamp = clock(message['ms'], now_ms) if message['type'] == 'event' else time.strftime('%H:%M:%S')
        key = None
        if message['type'] == 'event' and message['kind'] == 'note':
            key = (game, message['session'])
            for index, line in enumerate(self.lines):
                if line[0] == key:
                    del self.lines[index]
                    self.lines.append([key, game, stamp, symbol, text, line[5] + 1, lvl])
                    return text
        self.lines.append([key, game, stamp, symbol, text, 1, lvl])
        del self.lines[:-self.size]
        return text

    def entries(self, game=None):
        """(stamp, symbol, text, count, level) per line, oldest first; only the game's when given."""
        return [tuple(line[2:]) for line in self.lines if game is None or line[1] == game]

    def words(self, message: dict, level: str = ''):
        game = (message['prefix'], message['pid'])
        kind = message['type']
        if kind == 'lost':
            return '', f"{message['count']} activity lines were skipped", ''
        if kind == 'agent':
            event = message['event']
            why = message.get('why') or ''
            if event in ('found', 'waiting'):
                return None
            if event == 'generation':
                self.arm.pop(game, None)
                return '', 'Re-injected: a new copy took over', ''
            if event == 'gone' and why == 'the process exited':
                return 'idle', 'Game closed', ''
            if event == 'gone':
                return 'error', f'Lost the connection to the game: {why}', 'warn'
            if event == 'unreadable':
                return 'error', f"Could not read the game's status: {why}", 'error'
            return '', f'{event}: {why}' if why else event, level
        if kind != 'event':
            return '', str(message), level
        text, session, what = message['text'], message['session'], message['kind']
        name = mod_name(session)
        if what == 'agent':
            return self._agent(game, text, level)
        if what == 'mod':
            return self._mod(game, session, name, text, level)
        if what == 'session_open':
            return None
        if what == 'session_close':
            return ('error', f'{name} crashed and was closed safely', 'error') if 'fault' in text else None
        if what == 'note':
            return '', f'{name}: {text}', ''
        if what == 'call_failed':
            return 'error', f'{session}: {text}', 'error'
        return '', text, level

    def _agent(self, game, text: str, level: str):
        if text.startswith('autoload: '):
            said = self._autoload(game, text[len('autoload: '):])
            if said is not False:
                return said
        if text.startswith('console: '):
            return None   # the window's own launch: this window exists
        found = re.match(r'^module-state (\S+): (off.*)$', text)
        if found:
            return 'error', f'Part of ReAgentLive could not start ({found[1]}): {found[2]}', 'error'
        if text.startswith('module-state '):
            return None
        if text.startswith('takeover asked'):
            return '', 'Re-injected: replacing the running copy', ''
        if text.startswith(('takeover stopping', 'takeover stopped')):
            return None
        if text.startswith('session-dropped fault'):
            return 'error', 'A crash in a mod or tool was caught and cleaned up; the game keeps running', 'error'
        return '', text, level

    def _autoload(self, game, text: str):
        """An autoload host line (after `autoload: `); False when no rule knows it."""
        if text.startswith('folder '):
            self.folder[game] = text[len('folder '):]
            return '', 'Found the mods folder', ''
        if text.startswith('no mods folder: '):
            return 'error', f"No mods folder: {text[len('no mods folder: '):]}", 'error'
        if text.startswith('no mods:'):
            return '', 'No mods yet: drop a .lua file into the mods folder, then re-inject.', ''
        if text.startswith('skipped once because the last start crashed'):
            return 'error', CRASH_SKIP, 'error'
        found = re.match(r"^(\S+) not started: its mod name \S+ is (\S+)'s too", text)
        if found:
            return 'error', (f'{found[1]} skipped: another mod has the same name ({found[2]}). '
                             'Rename one file, then re-inject.'), 'error'
        if text.startswith('no mod could be read'):
            return 'error', 'No mod could be read: see the lines above.', 'error'
        found = re.match(r'^could not write the crash marker \((.*)\)', text)
        if found:
            return '', f'Could not write the crash guard file ({found[1]}); mods start without it.', 'warn'
        found = re.match(r'^library (\S+) not added: (.*)$', text)
        if found:
            return 'error', f'A built-in library ({found[1]}) could not load: {found[2]}. {ASK_HINT}', 'error'
        if text.startswith('started none;'):
            return None   # each mod's own line says why
        found = re.match(r'^started (.*); arming the game tick', text)
        if found:
            self.arm[game] = ('arming', '')
            return '', f'Starting {found[1]}...', ''
        found = re.match(r'^started (.*); this host cannot arm a game tick', text)
        if found:
            self.arm[game] = ('not', 'this host has no game-thread tick')
            return '', f'Starting {found[1]}... (this version has no game connection, so they stay paused)', 'warn'
        if text.startswith('arming'):
            self.arm[game] = ('arming', text.partition(': ')[2])
            return None
        if text == 'tick armed':
            self.arm[game] = ('armed', '')
            return 'ok', 'Connected to the game', 'ok'
        if text.startswith('tick not armed'):
            why = text.partition(': ')[2]
            self.arm[game] = ('not', why)
            return 'error', f'Not connected to the game: {not_armed_words(why)}. {REINJECT_HINT}', 'error'
        return False

    def _mod(self, game, session: str, name: str, text: str, level: str):
        """A mod supervisor line: started by ..., running, ready, slow: ..., waiting[: R], paused: R, resumed,
        restart strikes=N: E, off: E, stopping, stopped[; on_stop failed: E]."""
        key = (game, session)
        if text == 'started by the host':
            return None   # the host's own `started ...` line says it
        if text.startswith('started by connection'):
            return '', f'Starting {name}...', ''
        if text in ('running', 'ready'):
            self.strikes.pop(key, None)
            return 'ok', f'{name} is running', 'ok'
        if text.startswith('slow: '):
            return 'wait', f'{name} is slow at times: it can make the game stutter', 'warn'
        if text == 'waiting' or text.startswith('waiting: '):
            reason = text.partition(': ')[2]
            return 'wait', f'{name} is waiting' + (f': {reason}' if reason else ''), 'warn'
        if text.startswith('paused: '):
            reason = text[len('paused: '):]
            self.paused[key] = reason
            if reason.startswith('arming'):
                return None
            return 'wait', f'{name} is {pause_words(reason)[1]}', 'warn'
        if text == 'resumed':
            if self.paused.pop(key, '').startswith('arming'):
                return None
            return 'ok', f'{name} is running again', 'ok'
        found = re.match(r'^restart strikes=(\d+): (.*)$', text)
        if found:
            self.strikes[key] = int(found[1])
            _, what, _ = explain(found[2], int(found[1]))
            return 'wait', f'{name} had a problem, restarting ({found[1]} of {MAX_STRIKES}): {what}', 'warn'
        if text.startswith('off: '):
            strikes = self.strikes.pop(key, 0)
            verb, what, _ = explain(text[len('off: '):], strikes + 1 if strikes else 0)
            return 'error', f'{name} {verb}: {what}', 'error'
        if text == 'stopping':
            return '', f'Stopping {name}...', ''
        if text == 'stopped':
            return '', f'{name} stopped', ''
        if text.startswith('stopped; on_stop failed: '):
            _, what, _ = explain(text[len('stopped; on_stop failed: '):])
            return 'wait', f'{name} stopped (its cleanup failed: {what})', 'warn'
        return '', text, level


def closing_reasons(crashed: str | None, agent: dict | None, errors: list[tuple[int, str]], now_ms: int,
                    recent_ms: int) -> list[str]:
    """The player view's lines for why a console closing with its game stays open (console.keep_open_reasons
    in words). crashed: the exit code's text when the game crashed."""
    reasons = []
    if crashed:
        reasons.append(f'The game crashed ({crashed}).')
    if agent is None:
        reasons.append('ReAgentLive never started in the game.')
    elif agent.get('state') != 'live':
        reasons.append('ReAgentLive stopped before the game closed.')
    off = [row for row in mod_rows(agent or {}) if row['state'] == 'off']
    for row in off:
        reasons.append(f"{mod_name(row['name'])} " +
                       (problem(row['reason'], row.get('strikes') or 0) if row.get('reason') else 'stopped'))
    said = tuple(f"{mod_name(row['name'])} " for row in off)   # their own error lines add nothing
    reasons.extend([text for ms, text in errors if now_ms - ms <= recent_ms and not text.startswith(said)][-3:])
    return reasons
