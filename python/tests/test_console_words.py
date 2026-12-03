"""The console's player view (cli/console_words.py, console.player_lines, console_rich.player_screen): the raw
board texts rewritten in plain words, hidden or passed through; mod states, the header, the game impact; errors
with what to do; the symbol fallback; whole screens on a recording console, the closing footer, the window
title, and game text kept literal. The developer view (--details) has its own tests in test_console.py."""
import io

import pytest
from rich.console import Console

from reagentlive.board import Watch
from reagentlive.cli import console, console_rich
from reagentlive.cli import console_words as words
from reagentlive.client.status import tick_count_ms

from test_console import FakeGame, ScriptedWatch, agent, row

FOLDER = 'C:\\Users\\U\\.reagentlive\\mods\\Game-Win64-Shipping'


def event(kind, text, session='', pid=12):
    return {'type': 'event', 'prefix': 'p', 'pid': pid, 'kind': kind, 'session': session, 'text': text, 'ms': 0}


def said(events, *messages):
    """What the player view shows for each message, None when hidden."""
    return [events.add(message, 0, console.level(message)) for message in messages]


def recording(width=100):
    return Console(record=True, file=io.StringIO(), width=width, force_terminal=True, color_system='standard',
                   legacy_windows=False)


def player_text(snapshot, events, **options):
    out = recording()
    out.print(console_rich.player_screen(snapshot, events, symbols=words.SYMBOLS, width=100, **options))
    return out.export_text()


def test_a_live_start_reads_as_four_lines():
    # A host's start, in order, as the board said it.
    sample = [event('agent', 'console: opened (process 77)'), event('agent', f'autoload: folder {FOLDER}'),
              event('mod', 'started by the host', 'mod:maps'),
              event('agent', 'autoload: started maps; arming the game tick'),
              event('agent', 'module-state ue: locating'),
              event('agent', 'module-state draw: ready: tick off until armed'),
              event('session_open', 'owner 0', 'mod:maps'),
              event('mod', 'paused: arming: the next agent tick checks entry 4 and installs the hook', 'mod:maps'),
              event('agent', 'autoload: arming: waiting for the ue module to locate the engine'),
              event('agent', 'module-state ue: ready'), event('agent', 'module-state draw: ready'),
              event('mod', 'resumed', 'mod:maps'), event('agent', 'autoload: tick armed'),
              event('agent', 'module-state ue: ready; located in 456 ms (289 ms of ticks)'),
              event('mod', 'running', 'mod:maps')]
    events = words.PlayerEvents()
    shown = [text for text in said(events, *sample) if text is not None]
    assert shown == ['Found the mods folder', 'Starting maps...', 'Connected to the game', 'maps is running']
    assert events.folder[('p', 12)] == FOLDER and events.arm[('p', 12)] == ('armed', '')


@pytest.mark.parametrize('kind, text, session, expected', [
    # autoload host
    ('agent', 'autoload: no mods: a .lua file in the folder starts on every inject', '',
     'No mods yet: drop a .lua file into the mods folder, then re-inject.'),
    ('agent', 'autoload: no mods folder: neither REAGENTLIVE_HOME nor USERPROFILE is set', '',
     'No mods folder: neither REAGENTLIVE_HOME nor USERPROFILE is set'),
    ('agent', 'autoload: skipped once because the last start crashed (started in process 9): fix or disable the '
              'mod (rename it to .lua.off), then inject again', '', words.CRASH_SKIP),
    ('agent', "autoload: b.lua not started: its mod name b is B.lua's too (rename one)", '',
     'b.lua skipped: another mod has the same name (B.lua). Rename one file, then re-inject.'),
    ('agent', 'autoload: no mod could be read', '', 'No mod could be read: see the lines above.'),
    ('agent', 'autoload: could not write the crash marker (Windows error 5): no crash guard', '',
     'Could not write the crash guard file (Windows error 5); mods start without it.'),
    ('agent', 'autoload: library rl not added: boom', '',
     'A built-in library (rl) could not load: boom. Ask your AI to look at it.'),
    ('agent', 'autoload: started a, b; this host cannot arm a game tick: they stay paused', '',
     'Starting a, b... (this version has no game connection, so they stay paused)'),
    ('agent', "autoload: tick not armed: conflict: entry 4's first bytes differ; not installed", '',
     "Not connected to the game: another program already hooks the game's drawing. " + words.REINJECT_HINT),
    ('agent', 'autoload: tick not armed: something new', '',
     'Not connected to the game: something new. ' + words.REINJECT_HINT),
    # the agent's own
    ('agent', 'module-state ue: off: table: none found (scan)', '',
     'Part of ReAgentLive could not start (ue): off: table: none found (scan)'),
    ('agent', 'takeover asked: asked the live agent in this process to stop', '',
     'Re-injected: replacing the running copy'),
    ('agent', 'session-dropped fault: a fault the backstop caught closed a session', '',
     'A crash in a mod or tool was caught and cleaned up; the game keeps running'),
    # mod supervisor
    ('mod', 'started by connection 3', 'mod:fly', 'Starting fly...'),
    ('mod', 'ready', 'mod:fly', 'fly is running'),
    ('mod', 'slow: on_tick ran 2600 us of Lua (budget 2000 us)', 'mod:fly',
     'fly is slow at times: it can make the game stutter'),
    ('mod', 'waiting', 'mod:fly', 'fly is waiting'),
    ('mod', 'waiting: no pawn yet', 'mod:fly', 'fly is waiting: no pawn yet'),
    ('mod', 'paused: no game tick', 'mod:fly', 'fly is waiting: the game is loading'),
    ('mod', 'paused: tick not armed: draw.arm() (MCP game_thread) arms it', 'mod:fly',
     'fly is waiting: not connected to the game'),
    ('mod', 'resumed', 'mod:fly', 'fly is running again'),
    ('mod', "restart strikes=1: fly.lua:12: attempt to index a nil value (global 'x')", 'mod:fly',
     "fly had a problem, restarting (1 of 3): line 12: attempt to index a nil value (global 'x')"),
    ('mod', 'off: autoload: fly.lua is UTF-16 (or holds NUL bytes): save it as UTF-8', 'mod:fly',
     'fly stopped: the file is saved as UTF-16'),
    ('mod', 'stopping', 'mod:fly', 'Stopping fly...'),
    ('mod', 'stopped', 'mod:fly', 'fly stopped'),
    ('mod', 'stopped; on_stop failed: fly.lua:4: boom', 'mod:fly', 'fly stopped (its cleanup failed: line 4: boom)'),
    # sessions, notes, calls
    ('session_close', 'dropped by a fault', 'scan', 'scan crashed and was closed safely'),
    ('note', 'speed 2', 'mod:fly', 'fly: speed 2'),
    ('call_failed', 'runtime: boom', 'scan', 'scan: runtime: boom'),
    # unknown texts pass through unchanged
    ('agent', 'request-failed runtime: something', '', 'request-failed runtime: something'),
    ('agent', 'autoload: a line from a newer host', '', 'autoload: a line from a newer host'),
    ('mod', 'a new supervisor line', 'mod:fly', 'a new supervisor line'),
])
def test_each_raw_text_reads_in_words(kind, text, session, expected):
    assert said(words.PlayerEvents(), event(kind, text, session)) == [expected]


@pytest.mark.parametrize('kind, text, session', [
    ('agent', 'console: opened (process 77)', ''), ('agent', 'console: off (console.json)', ''),
    ('agent', 'console: not opened: no console.json', ''), ('agent', 'module-state ue: locating', ''),
    ('agent', 'autoload: arming: in progress', ''), ('agent', 'autoload: started none; arming the game tick', ''),
    ('agent', 'takeover stopped: acknowledged the newer agent', ''), ('session_open', 'owner 0', 'mod:fly'),
    ('session_close', 'mod stopped', 'mod:fly'), ('mod', 'started by the host', 'mod:fly'),
    ('mod', 'paused: arming: in progress', 'mod:fly'),
])
def test_internal_detail_is_hidden(kind, text, session):
    assert said(words.PlayerEvents(), event(kind, text, session)) == [None]


def test_watch_messages_and_an_unknown_text_keeps_its_level():
    events = words.PlayerEvents()
    assert said(events, {'type': 'agent', 'event': 'found', 'prefix': 'p', 'pid': 12},
                {'type': 'agent', 'event': 'gone', 'prefix': 'p', 'pid': 12, 'why': 'the process exited'},
                {'type': 'lost', 'prefix': 'p', 'pid': 12, 'count': 4}) == [
        None, 'Game closed', '4 activity lines were skipped']
    said(events, event('agent', 'check host-entry fail: the entry could not run'))
    assert events.entries()[-1][4] == 'error'   # console.level's, kept


def test_resumed_after_a_load_shows_and_off_after_two_restarts_says_three_errors():
    events = words.PlayerEvents()
    assert said(events, event('mod', 'paused: no game tick', 'mod:fly'), event('mod', 'resumed', 'mod:fly'))[1] == \
        'fly is running again'
    assert said(events, event('mod', 'restart strikes=2: fly.lua:9: boom', 'mod:fly'),
                event('mod', 'off: fly.lua:9: boom', 'mod:fly'))[1] == 'fly stopped after 3 errors: line 9: boom'


def test_notes_fold_and_the_symbols_and_levels_ride_along():
    events = words.PlayerEvents()
    said(events, event('note', 'x=1', 'mod:fly'), event('note', 'x=2', 'mod:fly'), event('mod', 'running', 'mod:fly'),
         event('mod', "off: b.lua:3: ')' expected near 'end'", 'mod:b'))
    entries = events.entries()
    assert [(symbol, text, count, level) for _, symbol, text, count, level in entries] == [
        ('', 'fly: x=2', 2, ''), ('ok', 'fly is running', 1, 'ok'),
        ('error', "b stopped: line 3 has a typo (')' expected)", 1, 'error')]
    assert events.entries(('p', 99)) == []


@pytest.mark.parametrize('raw, strikes, expected', [
    ("compile: fly.lua:3: ')' expected near 'end'", 0,
     "stopped: line 3 has a typo (')' expected). Fix the file, then re-inject."),
    ("fly.lua:3: unexpected symbol near '+'", 0,
     "stopped: line 3 has a typo (unexpected symbol). Fix the file, then re-inject."),
    ("runtime: fly.lua:12: bad argument #1 to 'f' (number expected, got nil); if the target is not ready", 3,
     "stopped after 3 errors: line 12: bad argument #1 to 'f' (number expected, got nil). " + words.CHECK_HINT),
    ('runtime: lib/unreal:40: no such field', 0, 'stopped: lib/unreal line 40: no such field. ' + words.CHECK_HINT),
    ('runtime: autoload: fly.lua is UTF-16 (or holds NUL bytes): save it as UTF-8', 0,
     'stopped: the file is saved as UTF-16. Re-save it as UTF-8, then re-inject.'),
    ('runtime: autoload: fly.lua is 2000000 bytes, past the 1024 KiB cap', 0,
     'stopped: the file is too big (max 1024 KB). Make it smaller, then re-inject.'),
    ('runtime: autoload: fly.lua could not be read (Windows error 32)', 0,
     'stopped: the file could not be read (Windows error 32). Close any program that has it open, then re-inject.'),
    ('runtime: autoload: e.lua not started: at most 4 mods run at once (a, b, c, d run): mod_stop one first', 0,
     'skipped: only 4 mods can run at once. Remove a mod from the folder, then re-inject.'),
    ("runtime: autoload: e.lua not started: the mod's text is 2000000 bytes, past the 1024 KiB cap", 0,
     'skipped: the file is too big (max 1024 KB). Make it smaller, then re-inject.'),
    ("runtime: autoload: e.lua not started: the agent's Lua memory is past half its cap (130 of 256 MiB)", 0,
     'skipped: the mods are using too much memory. Remove a mod, then re-inject.'),
    ('runtime: autoload: e.lua not started: mod e is running: mod_stop it first (or opts.replace)', 0,
     'skipped: mod e is running: mod_stop it first (or opts.replace). ' + words.ASK_HINT),
    ('runtime: mod: the mod defines no on_tick()', 0, 'stopped: the mod has no on_tick function. ' + words.CHECK_HINT),
    ('limit: mod: on_start ran past its 10000 ms cap', 0,
     'stopped: the mod took too long to start (over 10 s). ' + words.CHECK_HINT),
    ('limit: hang guard: 500 ms of Lua on one tick without a yield', 0,
     'stopped: the mod froze the game (it ran half a second in one frame). ' + words.CHECK_HINT),
    ('limit: wall guard: 5000 ms on one tick without a yield, engine calls included (between slow engine calls: '
     'rl.yield())', 0, 'stopped: the mod froze the game (it held one frame for 5 seconds). ' + words.CHECK_HINT),
    ("limit: agent memory: no room to queue the mod's call", 0, 'stopped: out of memory. Remove a mod, then re-inject.'),
    ('fault: something odd', 0, 'stopped: fault: something odd. ' + words.ASK_HINT),
])
def test_errors_say_what_to_do(raw, strikes, expected):
    assert words.problem(raw, strikes) == expected


@pytest.mark.parametrize('fields, expected', [
    ({'state': 'running'}, ('ok', 'running \u00b7 14s', 'ok')),
    ({'state': 'running', 'restarts': 1}, ('ok', 'running \u00b7 14s (restarted 1 time)', 'ok')),
    ({'state': 'running', 'restarts': 2, 'uptime_ms': None}, ('ok', 'running (restarted 2 times)', 'ok')),
    ({'state': 'starting'}, ('idle', 'starting...', '')),
    ({'state': 'paused', 'reason': 'arming: in progress'}, ('idle', 'starting...', '')),
    ({'state': 'paused', 'reason': 'no game tick'}, ('wait', 'waiting: the game is loading', 'warn')),
    ({'state': 'paused', 'reason': 'tick not armed: unknown'}, ('wait', 'waiting: not connected to the game', 'warn')),
    ({'state': 'waiting', 'reason': 'no pawn yet'}, ('wait', 'waiting: no pawn yet', 'warn')),
    ({'state': 'waiting', 'reason': 'not ready'}, ('wait', 'waiting: not ready yet', 'warn')),
    ({'state': 'waiting', 'strikes': 2, 'reason': 'restarting: boom'},
     ('wait', 'had a problem, restarting (2 of 3)', 'warn')),
    ({'state': 'running', 'overruns': 3}, ('ok', 'running · 14s, slow at times (it can make the game stutter)', 'warn')),
    ({'state': 'off', 'strikes': 3, 'reason': 'runtime: m.lua:12: boom'},
     ('error', 'stopped after 3 errors: line 12: boom. ' + words.CHECK_HINT, 'error')),
    ({'state': 'stopping'}, ('idle', 'stopping...', '')),
])
def test_mod_states(fields, expected):
    assert words.mod_status(row('mod:m', **{'uptime_ms': 14_000, **fields}), words.SYMBOLS) == expected


def test_rows_sort_broken_then_waiting_then_the_rest_and_skip_other_sessions():
    rows = [row('mod:b', 'running'), row('mod:a', 'running'), row('scan', 'idle'), row('mod:z', 'off'),
            row('mod:w', 'paused', reason='no game tick')]
    assert [r['name'] for r in words.mod_rows(agent(rows))] == ['mod:z', 'mod:w', 'mod:a', 'mod:b']


@pytest.mark.parametrize('cost, expected', [
    (100, ('Game impact: under 1% of a frame', '')), (500, ('Game impact: about 3% of a frame', '')),
    (1600, ('Game impact: about 10% of a frame', '')),
    (2000, ('Game impact: about 12% of a frame: some mods are heavy', 'warn')),
])
def test_game_impact(cost, expected):
    assert words.impact(agent([row('mod:a', 'running')], mod_cost_us=cost)) == expected


def test_no_game_impact_line_when_no_mod_runs():
    assert words.impact(agent([row('mod:a', 'off')])) is None and words.impact(agent([])) is None


def test_the_header_says_the_state_in_a_word():
    running = agent([row('mod:a', 'running')])
    assert words.header_status(running, ('armed', '')) == ('live', 'Running', 'ok')
    assert words.header_status(running, ('arming', '')) == ('live', 'Starting...', '')
    assert words.header_status(agent([row('mod:a', 'paused', reason='arming: x')]), None)[1] == 'Starting...'
    assert words.header_status(running, ('not', 'conflict: x')) == (
        'live', "Not connected to the game: another program already hooks the game's drawing", 'error')
    paused = agent([row('mod:a', 'paused', reason='tick not armed: draw.arm() (MCP game_thread) arms it')])
    assert words.header_status(paused, None)[1:] == ('Not connected to the game: it was not switched on', 'error')
    assert words.header_status(agent([]), None) == ('live', 'Ready', '')
    assert words.header_status({**running, 'state': 'waiting'}, None) == ('live', 'Reconnecting...', 'warn')
    assert words.header_status(None, None) == ('idle', 'Waiting for a game...', '')
    assert words.header_status(running, None, closed=True) == ('idle', 'Game closed', '')


def test_symbols_fall_back_to_ascii_on_an_old_console():
    assert words.pick_symbols('utf-8') is words.SYMBOLS
    assert words.pick_symbols('utf-8', legacy_windows=True) is words.ASCII_SYMBOLS
    assert words.pick_symbols('cp437') is words.ASCII_SYMBOLS
    events = words.PlayerEvents()
    said(events, event('mod', 'running', 'mod:a'))
    text = console.render_player({'agents': [agent([row('mod:a', 'running'), row('mod:b', 'off')], exe='G.exe')]},
                                 events, symbols=words.ASCII_SYMBOLS)
    assert text.isascii() and '[ok] a' in text and '[x]  b' in text and '* Running' in text


def screens_events(*messages):
    events = words.PlayerEvents()
    said(events, *messages)
    return events


def test_the_running_screen():
    events = screens_events(event('agent', f'autoload: folder {FOLDER}'),
                            event('agent', 'autoload: started maps; arming the game tick'),
                            event('agent', 'autoload: tick armed'), event('mod', 'running', 'mod:maps'))
    text = player_text({'agents': [agent([row('mod:maps', 'running', uptime_ms=14_000)], mod_cost_us=100,
                                         exe='Game-Win64-Shipping.exe')]}, events)
    lines = text.splitlines()
    assert lines[0].startswith('ReAgentLive - Game-Win64-Shipping') and lines[0].rstrip().endswith('\u25cf Running')
    assert '  \u2713 maps          running \u00b7 14s' in lines
    assert 'Game impact: under 1% of a frame' in lines
    assert any(line.endswith('\u2713 maps is running') for line in lines)
    assert f'Mods folder: {FOLDER}' in lines and console.FOLDER_HINT in lines
    for raw in ('pid', 'tick armed', 'module-state', ' us', 'MiB', 'strikes'):
        assert raw not in text


def test_the_broken_mod_screen():
    events = screens_events(event('mod', "off: bad.lua:3: ')' expected near 'end'", 'mod:bad'))
    text = player_text({'agents': [agent([row('mod:ok', 'running'),
                                          row('mod:bad', 'off', reason="compile: bad.lua:3: ')' expected near 'end'")])]},
                       events)
    mods = [line for line in text.splitlines() if line.startswith(('  \u2717', '  \u2713'))]
    assert mods[0].startswith('  \u2717 bad') and \
        mods[0].endswith("stopped: line 3 has a typo (')' expected). Fix the file, then re-inject.")
    assert mods[1].startswith('  \u2713 ok')
    assert "\u2717 bad stopped: line 3 has a typo (')' expected)" in text


def test_the_empty_folder_and_loading_screens():
    events = screens_events(event('agent', 'autoload: no mods: a .lua file in the folder starts on every inject'))
    text = player_text({'agents': [agent([], exe='G.exe')]}, events)
    assert '\u25cf Ready' in text and '  none' in text and 'Game impact' not in text
    assert 'No mods yet: drop a .lua file into the mods folder, then re-inject.' in text
    assert 'Mods folder: ' + words.mods_folder({'exe': 'G.exe', 'prefix': 'p'}) in text   # no folder event seen
    loading = player_text({'agents': [agent([row('mod:a', 'paused', reason='no game tick')])]}, words.PlayerEvents())
    assert '\u2016 a' in loading and 'waiting: the game is loading' in loading and 'nothing yet' in loading


def test_no_game_yet_and_several_games():
    text = player_text({'agents': []}, words.PlayerEvents())
    assert text.splitlines()[0].startswith('ReAgentLive ') and '\u25cb Waiting for a game...' in text
    events = screens_events(event('mod', 'running', 'mod:a', pid=1), event('mod', 'running', 'mod:b', pid=2))
    two = player_text({'agents': [agent([row('mod:a', 'running')], pid=1, exe='One.exe'),
                                  agent([row('mod:b', 'running')], pid=2, exe='Two.exe')]}, events)
    one_block, two_block = two.split('ReAgentLive - Two')
    assert 'a is running' in one_block and 'b is running' not in one_block and 'b is running' in two_block


def test_game_text_stays_literal():
    events = screens_events(event('note', '[on red]hi[/]', 'mod:[bold]x'))
    text = player_text({'agents': [agent([row('mod:[bold]x', 'off', reason='runtime: [link=x]r')],
                                         exe='[blink]G.exe')]}, events)
    for literal in ('[bold]x', '[link=x]r', '[blink]G', '[on red]hi[/]'):
        assert literal in text


def test_the_activity_is_cut_to_the_terminal_keeping_the_newest():
    events = words.PlayerEvents()
    for index in range(20):
        said(events, event('mod', f'waiting: step {index}', 'mod:a'))
    lines = console.player_lines({'agents': [agent([row('mod:a', 'running')])]}, events, symbols=words.SYMBOLS,
                                 height=20)
    texts = [''.join(text for text, _ in line) for line in lines]
    shown = [int(text.split('step ')[1]) for text in texts if 'step ' in text]
    assert shown == list(range(20 - len(shown), 20)) and 3 <= len(shown) < 20 and len(lines) <= 20


def run_player(watch, *, game=None, close_with_game=False, details=False):
    screens, titles, waited = [], [], []
    code = console.run('p', 12, as_json=False, details=details, watch=watch, emit=screens.append,
                       sleep=lambda s: None, close_with_game=close_with_game, game=game,
                       wait_close=lambda: waited.append(True), polls=10, set_title=titles.append,
                       symbols=words.SYMBOLS)
    return code, screens, titles, waited


def _details_events(*messages):
    events = console.Events()
    for message in messages:
        events.add(message, 0)
    return events


def test_the_player_view_is_the_default_and_details_is_todays_view():
    live = agent([row('mod:fly', 'running')], exe='Game.exe')
    _, screens, titles, _ = run_player(ScriptedWatch([([event('mod', 'running', 'mod:fly')], [live])]))
    assert 'ReAgentLive - Game' in screens[0] and 'fly is running' in screens[0]
    assert 'reagentlive console' not in screens[0]
    assert titles[0] == 'ReAgentLive - Game' and titles[-1] == 'ReAgentLive'   # no agent after the script ends
    _, screens, titles, _ = run_player(ScriptedWatch([([event('mod', 'running', 'mod:fly')], [live])]), details=True)
    assert 'reagentlive console (pid 12' in screens[0] and 'mod: running' in screens[0]
    today = console.CLEAR + console.render({'agents': [live]}, _details_events(event('mod', 'running', 'mod:fly')),
                                           prefix='p', pid=12)
    assert screens[0].split('events')[0][:-10] == today.split('events')[0][:-10]   # the clocks aside
    assert titles[0] == 'ReAgentLive - Game'


def test_the_rich_player_view_draws(fake):
    fake.board.row(0, 'mod:fly', state='mod_running', owner=0, ticks=40, started_ms=1, note='speed 2')
    out = recording()
    assert console.run(fake.prefix, None, as_json=False, watch=Watch(fake.prefix), rich_console=out,
                       sleep=lambda s: None, polls=2, set_title=lambda title: None) == 0
    text = out.export_text()
    assert 'MODS' in text and 'fly' in text and 'running' in text and 'ACTIVITY' in text


def test_a_clean_game_exit_closes_in_words():
    live = agent([row('mod:fly', 'running')], exe='Game.exe')
    _, screens, _, waited = run_player(ScriptedWatch([([], [live])] * 3), game=FakeGame(2), close_with_game=True)
    assert not waited and screens[-1].endswith('Game closed. This window closes in 5 s.')
    assert '\u25cb Game closed' in screens[-1]


def test_a_crash_or_a_broken_mod_keeps_it_open_in_words():
    live = agent([row('mod:fly', 'running'), row('mod:bad', 'off', reason='runtime: autoload: bad.lua is UTF-16')])
    now = tick_count_ms()
    script = [([{**event('mod', 'off: autoload: bad.lua is UTF-16 (or holds NUL bytes): save it as UTF-8', 'mod:bad'),
                 'ms': now},
                {**event('agent', 'autoload: library rl not added: boom'), 'ms': now}], [live])] + [([], [live])] * 3
    _, screens, _, waited = run_player(ScriptedWatch(script), game=FakeGame(2, code=0xC0000005), close_with_game=True)
    footer = screens[-1].split('Game closed. Something went wrong:')[1].splitlines()
    assert waited and footer[1:] == [
        '  - The game crashed (exit code 0xC0000005).',
        '  - bad stopped: the file is saved as UTF-16. Re-save it as UTF-8, then re-inject.',
        '  - A built-in library (rl) could not load: boom. Ask your AI to look at it.',   # a recent error, in words
        'Press Enter to close.']
