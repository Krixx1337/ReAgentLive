"""`python -m reagentlive mod run` (cli/mod_run.py) over the fake agent: its arguments, the cap refused
before anything starts, an interrupt stopping every mod with on_stop, the exit code once every mod is off,
and the JSON lines. The mods' loop itself is tested in test_mods.py."""
import asyncio
import json

from conftest import error_of
from fake_agent import Error
from reagentlive.cli import main as cli_main
from reagentlive.cli import mod_run
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.verbs import Tools
from reagentlive.verbs.mods import DRIVER, NOT_READY_HINT, STOP_CHUNK, Mods
from test_mods import MOD, driver, requests_for, until


def cli(fake, *argv):
    return cli_main(['mod', 'run', '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', *argv])


def mod_file(folder, name):
    path = folder / f'{name}.lua'
    path.write_text(MOD, encoding='utf-8')
    return str(path)


def run_cli(fake, files, body, **mods_options):
    """mod_run.run over `files` (named by stem) with short laps; body(task, tools, lines) drives it.
    Returns (exit code, lines as dicts)."""
    mods_options.setdefault('first_lap', 0.05)
    mods_options.setdefault('lap', 0.1)
    mods_options.setdefault('restart_delay', 0.01)
    lines = []

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        tools = Tools(client, CallLog('', client='cli'))
        tools.mods = Mods(client, **mods_options)
        try:
            task = asyncio.ensure_future(mod_run.run(tools, mod_run.plan(files, []), poll=0.02,
                                                     emit=lambda text: lines.append(json.loads(text))))
            await body(task, tools, lines)
            return await task
        finally:
            await tools.close()
            await client.close()
    return asyncio.run(go()), lines


def test_files_name_the_mods_and_the_cap_and_bad_names_are_usage_errors(fake, tmp_path, capsys):
    a, b, c = (mod_file(tmp_path, name) for name in 'abc')
    assert mod_run.plan([a, b], []) == [('a', a), ('b', b)]
    assert mod_run.plan([a], ['fly']) == [('fly', a)]
    for argv, words in (([a, b, c], 'at most 2'), ([a, b], 'once per file'), ([a, a], 'named alike'),
                        ([str(tmp_path / 'none.lua')], 'no file')):
        extra = ['--name', 'x'] if words == 'once per file' else []
        assert cli(fake, *argv, *extra) == 2
        error = error_of(capsys.readouterr().out)
        assert error['kind'] == 'usage' and words in error['message']
    spaced = tmp_path / 'my mod.lua'
    spaced.write_text(MOD, encoding='utf-8')
    assert cli(fake, str(spaced)) == 2 and '--name' in error_of(capsys.readouterr().out)['message']
    try:   # argparse: a file is required
        cli_main(['mod', 'run', '--log', ''])
        raise AssertionError('no usage error')
    except SystemExit as exit_:
        assert exit_.code == 2 and error_of(capsys.readouterr().out)['kind'] == 'usage'
    assert not fake.requests   # nothing was sent


def test_an_interrupt_stops_every_mod_with_on_stop_and_exits_0(fake, tmp_path):
    driver(fake)
    files = [mod_file(tmp_path, 'fly'), mod_file(tmp_path, 'jump')]

    async def body(task, tools, lines):
        await until(lambda: len(lines) == 2)
        task.cancel()   # what asyncio.run does on Ctrl+C
    code, lines = run_cli(fake, files, body)
    assert code == 0
    assert [(line['event'], line['mod']['name'], line['mod']['state']) for line in lines[:2]] == [
        ('start', 'fly', 'running'), ('start', 'jump', 'running')]
    stops = [line for line in lines if line['event'] == 'stop']
    assert sorted(line['mod']['name'] for line in stops) == ['fly', 'jump']
    assert all(line['mod']['state'] == 'stopped' and line['clean'] for line in stops)
    assert lines[-1] == {'event': 'exit', 'reason': 'interrupted', 'code': 0}
    stop = requests_for(fake, STOP_CHUNK)   # on_stop ran in each session, closing it
    assert sorted(request.session for request in stop) == ['mod:fly', 'mod:jump']
    assert all(request.body['close'] and 'deadline' not in request.body for request in stop)


def test_an_interrupt_during_the_first_lap_still_stops_the_mod(fake, tmp_path):
    calls = driver(fake)

    async def body(task, tools, lines):
        await until(lambda: calls)
        task.cancel()
    code, lines = run_cli(fake, [mod_file(tmp_path, 'fly')], body, first_lap=2.0)
    assert code == 0 and [line['event'] for line in lines] == ['stop', 'exit']
    assert [request.session for request in requests_for(fake, STOP_CHUNK)] == ['mod:fly']


def test_strikes_are_reported_and_the_run_exits_1_once_every_mod_is_off(fake, tmp_path):
    driver(fake, lambda n, request: Error('runtime', 'boom') if n >= 2 else None)

    async def body(task, tools, lines):
        pass
    code, lines = run_cli(fake, [mod_file(tmp_path, 'm')], body)
    assert code == 1
    assert lines[0]['event'] == 'start' and lines[0]['mod']['state'] == 'running'
    changes = [line['mod'] for line in lines if line['event'] == 'change']
    assert changes and changes[-1]['state'] == 'off' and changes[-1]['strikes'] == 3
    assert changes[-1]['last_error'] == {'kind': 'runtime', 'message': 'boom' + NOT_READY_HINT}
    assert lines[-1] == {'event': 'exit', 'reason': 'all_off', 'code': 1}
    stop = requests_for(fake, STOP_CHUNK)   # the off cleanup's on_stop ran whole before the exit closed the mods
    assert stop[-1].body['close'] is True and not any(request.id in fake.cancels for request in stop)


def test_a_start_that_fails_is_reported_and_nothing_left_exits_1(fake, tmp_path, capsys):
    driver(fake, lambda n, request: Error('runtime', 'mod: the mod defines no on_tick()'))
    assert cli(fake, mod_file(tmp_path, 'm')) == 1
    lines = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert lines[0]['event'] == 'start' and 'defines no on_tick' in lines[0]['mod']['error']['message']
    assert lines[-1] == {'event': 'exit', 'reason': 'none_started', 'code': 1}
    define = [request for request in fake.requests if request.body.get('files')][0]
    assert define.session == 'mod:m' and define.body['mutating'] is True   # the writing path
    assert requests_for(fake, DRIVER)


def test_ctrl_break_in_a_real_process_stops_the_mod_with_on_stop(fake, tmp_path):
    # The signal path end to end: a `python -m reagentlive mod run` child in its own process group.
    import os
    import signal
    import subprocess
    import sys
    from pathlib import Path
    driver(fake)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    child = subprocess.Popen([sys.executable, '-m', 'reagentlive', 'mod', 'run', mod_file(tmp_path, 'fly'),
                              '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', ''],
                             stdout=subprocess.PIPE, text=True, env=env,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        first = json.loads(child.stdout.readline())
        child.send_signal(signal.CTRL_BREAK_EVENT)
        out, _ = child.communicate(timeout=20)
    finally:
        child.kill()
    lines = [first] + [json.loads(text) for text in out.splitlines()]
    assert child.returncode == 0
    assert [line['event'] for line in lines] == ['start', 'stop', 'exit']
    assert lines[1]['clean'] and lines[2]['reason'] == 'interrupted'
    assert [request.session for request in requests_for(fake, STOP_CHUNK)] == ['mod:fly']
