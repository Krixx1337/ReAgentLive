"""The console's Rich screen (cli/console_rich.py) rendered to a recording Rich console, the fallback to the plain
screen, and --close-with-game (cli/console.py): its mutex, closing after a clean exit, staying open after a
crash, an off mod or a recent error, following a takeover, and the JSON line. The plain screen's own tests are in
test_board.py; the host side of the launch is native (tests/hosts/console_tests.cpp)."""
import io
import json

from rich.console import Console

from reagentlive.board import Watch
from reagentlive.cli import console, console_rich
from reagentlive.client.status import tick_count_ms


def recording(width=160):
    return Console(record=True, file=io.StringIO(), width=width, force_terminal=True, color_system='standard')


def agent(rows=(), **fields):
    out = {'prefix': 'p', 'pid': 12, 'exe': 'Game.exe', 'state': 'live', 'uptime_ms': 65_000, 'tick': 50,
           'last_tick': 'engine', 'last_engine_tick_age_ms': 10, 'ticks_per_second': 120.0, 'tick_budget_us': 8000,
           'mods': len(rows), 'mod_cost_us': 800, 'lua_bytes': 3 << 20, 'lua_cap_bytes': 256 << 20,
           'connections': 1, 'sessions': len(rows), 'generation': 1, 'build': 'b', 'endpoint': 'e', 'rows': list(rows)}
    out.update(fields)
    return out


def row(name, state, **fields):
    out = {'name': name, 'state': state, 'strikes': 0, 'restarts': 0, 'cost_avg_us': 12, 'cost_max_us': 30,
           'uptime_ms': 5000, 'reason': '', 'note': '', 'owner': 0, 'calls': 3, 'ticks': 40, 'skipped': 4}
    out.update(fields)
    return out


def event(kind, text, session='', ms=0):
    return {'type': 'event', 'prefix': 'p', 'pid': 12, 'kind': kind, 'session': session, 'text': text, 'ms': ms}


def test_the_rich_screen_shows_the_header_the_mod_table_and_the_events():
    events = console.Events()
    events.add(event('mod', 'off: runtime: boom', 'mod:bad'), 0)
    for text in ('x=1', 'x=2', 'x=3'):
        events.add(event('note', text, 'mod:fly'), 0)
    snapshot = {'agents': [agent([row('mod:fly', 'running', strikes=1, restarts=2, note='speed 2'),
                                  row('mod:bad', 'off', strikes=3, reason='runtime: boom')])]}
    out = recording()
    out.print(console_rich.screen(snapshot, events, prefix='p', pid=12))
    text = out.export_text()
    assert 'reagentlive console (pid 12; read-only; Ctrl+C quits)' in text
    assert 'Game.exe pid 12  connected  up 1m  tick armed, 120/s  mods 2, 800 us (10% of tick)' in text
    assert 'Lua 3.0/256.0 MiB' in text
    for title in ('NAME', 'STATE', 'STRIKES', 'RESTARTS', 'AVG us', 'MAX us', 'UP', 'REASON / NOTE'):
        assert title in text
    assert 'OWNER' not in text and 'gen 1' not in text   # --verbose only
    fly = next(line for line in text.splitlines() if 'mod:fly' in line and 'running' in line)
    assert '1/3' in fly and 'speed 2' in fly
    bad = next(line for line in text.splitlines() if 'mod:bad' in line and 'off ' in line)
    assert '3/3' in bad and 'runtime: boom' in bad
    notes = [line for line in text.splitlines() if 'note:' in line]
    assert len(notes) == 1 and 'x=3 (x3)' in notes[0]


def test_the_rich_screen_verbose_columns_and_header():
    snapshot = {'agents': [agent([row('mod:fly', 'running'), row('scan', 'idle', owner=3, calls=9)])]}
    out = recording()
    out.print(console_rich.screen(snapshot, console.Events(), prefix=None, pid=None, verbose=True))
    text = out.export_text()
    assert 'every prefix' in text and 'gen 1' in text and 'endpoint e' in text and 'connections 1' in text
    for title in ('OWNER', 'CALLS', 'TICKS', 'SKIPPED'):
        assert title in text
    fly = next(line for line in text.splitlines() if 'mod:fly' in line).split()
    assert fly[fly.index('agent'):fly.index('agent') + 4] == ['agent', '3', '40', '4']


def test_states_and_errors_are_coloured():
    table = console_rich.sessions([row('mod:a', 'running'), row('mod:b', 'paused'), row('mod:c', 'off', strikes=3),
                                   row('mod:d', 'starting'), row('mod:e', 'held'), row('mod:f', 'waiting')], False)
    states = table.columns[1]._cells
    assert [cell.spans[0].style for cell in states] == ['green', 'yellow', 'bold red', 'cyan', 'yellow', 'yellow']
    assert table.columns[2]._cells[2].spans[0].style == 'red'   # 3 strikes
    events = console.Events()
    events.add(event('call_failed', 'runtime: boom', 'mod:a'), 0)
    events.add(event('mod', 'restart strikes=1: boom', 'mod:a'), 0)
    events.add(event('mod', 'running', 'mod:a'), 0)
    assert [lvl for _, _, lvl in events.entries()] == ['error', 'warn', '']
    lines = console_rich.events_panel(events).renderable.renderables
    assert [line.style for line in lines] == ['red', 'yellow', '']


def test_target_text_is_never_markup():
    snapshot = {'agents': [agent([row('mod:[bold]x', 'running', note='[red]note[/red]', reason='[link=x]r')],
                                 exe='[blink]G.exe')]}
    events = console.Events()
    events.add(event('note', '[on red]hi[/]', 'mod:[bold]x'), 0)
    out = recording(200)
    out.print(console_rich.screen(snapshot, events, prefix='p', pid=12))
    text = out.export_text()
    for literal in ('mod:[bold]x', '[red]note[/red]', '[link=x]r', '[blink]G.exe', '[on red]hi[/]'):
        assert literal in text


def test_run_draws_the_rich_view_and_falls_back_to_plain(fake, monkeypatch):
    fake.board.row(0, 'mod:fly', state='mod_running', owner=0, ticks=40, started_ms=1, note='speed 2')
    out = recording()
    watch = Watch(fake.prefix)
    assert console.run(fake.prefix, None, as_json=False, details=True, watch=watch, rich_console=out, sleep=lambda s: None,
                       polls=2) == 0
    text = out.export_text()
    assert 'mod:fly' in text and 'running' in text and 'speed 2' in text and 'events' in text
    # Not a terminal, or no Rich: the plain screen.
    monkeypatch.setattr(console.sys.stdout, 'isatty', lambda: False, raising=False)
    assert console._rich_console() is None
    monkeypatch.setattr(console.sys.stdout, 'isatty', lambda: True, raising=False)
    monkeypatch.setitem(__import__('sys').modules, 'rich.console', None)
    assert console._rich_console() is None


class FakeGame:
    """The followed process: exits after `polls` checks with `code`."""

    def __init__(self, polls, code=0):
        self.polls, self.code, self.checks = polls, code, 0

    def exited(self):
        self.checks += 1
        return self.checks > self.polls

    def exit_code(self):
        return self.code


def close_with_game(fake, game, *, as_json=False, wait=None, details=True):
    screens, slept, waited = [], [], []
    code = console.run(fake.prefix, fake.pid, as_json=as_json, details=details, watch=Watch(fake.prefix, fake.pid),
                       emit=screens.append, sleep=slept.append, close_with_game=True, game=game,
                       wait_close=wait or (lambda: waited.append(True)), polls=50)
    return code, screens, slept, waited


def test_a_clean_exit_closes_after_the_grace(fake):
    fake.board.row(0, 'mod:fly', state='mod_running', owner=0, started_ms=1)
    code, screens, slept, waited = close_with_game(fake, FakeGame(3))
    assert code == 0 and not waited
    assert slept[-1] == console.GRACE
    assert f'game exited (pid {fake.pid}); closing in 5 s' in screens[-1]


def test_an_off_mod_a_crash_or_a_recent_error_keeps_it_open(fake):
    fake.board.row(0, 'mod:bad', state='mod_off', owner=0, reason='runtime: boom')
    code, screens, slept, waited = close_with_game(fake, FakeGame(3))
    assert code == 0 and waited == [True] and console.GRACE not in slept
    assert 'this window stays open' in screens[-1] and 'mod:bad is off: runtime: boom' in screens[-1]
    assert 'Press Enter to close.' in screens[-1]

    fake.board.free(0)
    fake.board.row(0, 'mod:fly', state='mod_running', owner=0)
    _, screens, _, waited = close_with_game(fake, FakeGame(3, code=0xC0000005))
    assert waited and 'the game crashed (exit code 0xC0000005)' in screens[-1]

    game = FakeGame(3)
    real_exited = game.exited

    def exited():   # an error event while it runs
        if game.checks == 1:
            fake.board.push('call_failed', 'runtime: kaboom', session='mod:fly')
        return real_exited()
    game.exited = exited
    _, screens, _, waited = close_with_game(fake, game)
    assert waited and 'call_failed: runtime: kaboom' in screens[-1]


def test_a_takeover_keeps_following_and_closes_clean(fake):
    game = FakeGame(6)
    real_exited = game.exited

    def exited():
        if game.checks == 2:
            fake.takeover()
        return real_exited()
    game.exited = exited
    code, screens, slept, waited = close_with_game(fake, game)
    assert code == 0 and not waited and slept[-1] == console.GRACE


def test_keep_open_reasons():
    now = tick_count_ms()
    live = agent([row('mod:a', 'running')])
    assert console.keep_open_reasons(0, live, [], now) == []
    assert console.keep_open_reasons(console.STATUS_CONTROL_C_EXIT, live, [], now) == []
    assert console.keep_open_reasons(0, None, [], now) == ['no agent was seen in the game']
    assert console.keep_open_reasons(0, {**live, 'state': 'gone'}, [], now) == [
        'the agent had stopped before the game exited']
    old, recent = (now - console.RECENT_MS - 1, 'old error'), (now - 1000, 'new error')
    assert console.keep_open_reasons(0, live, [old, recent], now) == ['new error']


def test_the_mutex_keeps_one_console_per_process(fake):
    held = console.hold_mutex(fake.prefix, fake.pid)
    try:
        assert held and console.hold_mutex(fake.prefix, fake.pid) is False
        lines = []
        assert console.run(fake.prefix, fake.pid, as_json=False, emit=lines.append, close_with_game=True,
                           game=FakeGame(0)) == 0
        assert lines == [f'a console already follows {fake.prefix} pid {fake.pid}']
    finally:
        console._k32.CloseHandle(held)
    # Released when its console ends: the next one takes it.
    again = console.hold_mutex(fake.prefix, fake.pid)
    assert again
    console._k32.CloseHandle(again)


def test_a_mutex_that_cannot_be_created_is_no_reason_to_stop(fake, monkeypatch):
    fake.board.row(0, 'mod:fly', state='mod_running', owner=0, started_ms=1)
    monkeypatch.setattr(console._k32, 'CreateMutexW', lambda *args: None)
    assert console.hold_mutex(fake.prefix, fake.pid) is None
    code, screens, slept, waited = close_with_game(fake, FakeGame(3))
    assert code == 0 and not waited and slept[-1] == console.GRACE
    assert not any('already follows' in screen for screen in screens)


def test_the_mutex_is_released_before_the_enter_wait(fake):
    fake.board.row(0, 'mod:bad', state='mod_off', owner=0, reason='boom')
    taken = []

    def wait():   # a console for a new process with the same pid could start now
        handle = console.hold_mutex(fake.prefix, fake.pid)
        taken.append(handle)
        if handle:
            console._k32.CloseHandle(handle)
    _, screens, _, _ = close_with_game(fake, FakeGame(3), wait=wait)
    assert 'Press Enter to close.' in screens[-1]
    assert len(taken) == 1 and taken[0] not in (None, False)


def test_a_python_error_with_close_with_game_shows_its_traceback_and_waits(fake, capsys):
    class Broken(FakeGame):
        def exited(self):
            raise RuntimeError('broken game check')
    code, _, _, waited = close_with_game(fake, Broken(3))
    assert code == 1 and waited == [True]
    captured = capsys.readouterr()
    assert 'RuntimeError: broken game check' in captured.err
    assert 'Press Enter to close.' in captured.out

    class Interrupted(FakeGame):
        def exited(self):
            raise KeyboardInterrupt
    code, _, _, waited = close_with_game(fake, Interrupted(3))
    assert code == 0 and not waited   # Ctrl+C still just quits


class ScriptedWatch:
    """A Watch that answers each poll from a script: (messages, agents)."""

    def __init__(self, script):
        self.script, self.current = list(script), {'agents': []}

    def poll(self):
        messages, agents = self.script.pop(0) if self.script else ([], [])
        self.current = {'agents': agents}
        return messages

    def snapshot(self):
        return self.current

    def close(self):
        pass


def test_an_agent_that_leaves_because_the_process_exited_is_no_stop():
    live = agent([row('mod:fly', 'running')], pid=12)

    def follow(why):
        watch = ScriptedWatch([([], [live]),
                               ([{'type': 'agent', 'event': 'gone', 'prefix': 'p', 'pid': 12, 'why': why}], [])])
        screens, waited = [], []
        console.run('p', 12, as_json=False, details=True, watch=watch, emit=screens.append, sleep=lambda s: None,
                    close_with_game=True, game=FakeGame(2), wait_close=lambda: waited.append(True), polls=10)
        return screens, waited
    screens, waited = follow('the process exited')
    assert not waited and 'closing in 5 s' in screens[-1]
    screens, waited = follow('the board header is unreadable')
    assert waited and 'the agent had stopped before the game exited' in screens[-1]


def test_trouble_words_match_whole_words():
    def agent_event(text):
        return console.level(event('agent', text))
    assert agent_event('the game crashed') == 'error'
    assert agent_event('console: not opened: no console.json') == 'error'
    assert agent_event('an error in mod fly') == 'error'
    assert agent_event('mirror ready') == ''
    assert agent_event('loaded 3 mods, no errors') == ''
    assert agent_event('terrorform mode') == ''


def test_close_with_game_as_json_says_the_exit(fake):
    fake.board.row(0, 'mod:bad', state='mod_off', owner=0, reason='boom')
    code, lines, slept, waited = close_with_game(fake, FakeGame(2, code=3), as_json=True)
    exited = json.loads(lines[-1])
    assert code == 0 and not waited and console.GRACE not in slept
    assert exited == {'type': 'game', 'event': 'exited', 'prefix': fake.prefix, 'pid': fake.pid, 'exit_code': 3,
                      'keep_open': ['mod:bad is off: boom']}


def test_the_cli_takes_close_with_game_only_with_prefix_and_pid(capsys):
    from reagentlive.cli import main, parser
    args = parser().parse_args(['console', '--prefix', 'p', '--pid', '7', '--close-with-game'])
    assert args.close_with_game
    assert main(['console', '--pid', '7', '--close-with-game']) == 2
    assert 'needs --prefix and --pid' in capsys.readouterr().out


def test_the_events_are_cut_to_the_terminal_keeping_the_newest():
    events = console.Events(size=20)
    for index in range(20):
        events.add(event('agent', f'line {index}'), 0)
    snapshot = {'agents': [agent([row('mod:fly', 'running')])]}
    out = recording()
    out.print(console_rich.screen(snapshot, events, prefix='p', pid=12, height=20))
    text = out.export_text()
    shown = [int(line.split('line ')[1].split()[0]) for line in text.splitlines() if 'agent: line ' in line]
    assert shown == list(range(20 - len(shown), 20)) and 3 <= len(shown) < 20
    assert len(text.splitlines()) <= 20
