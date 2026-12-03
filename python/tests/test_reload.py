"""The reloading front (mcp/front.py): a change to the code it watches (the package's Python, the host
config) reaches the next call without restarting the front, calls cut by a reload, calls during one,
sessions, mods, a worker that fails to load, and --no-reload. A project's only watched file is its host
config, so these tests edit that."""
import asyncio
import json
import time

import pytest

from reagentlive.verbs.mods import START_CHUNK
from stdio_server import Server, untargeted


def write_config(project, enabled: bool):
    (project / 'reagentlive.json').write_text(json.dumps({'names': {'enabled': enabled}}), encoding='utf-8')


@pytest.fixture
def project(tmp_path):
    write_config(tmp_path, False)
    return tmp_path


@pytest.fixture
def server_of():
    started = []

    def start(*args, envelope=False):
        server = Server(*args, envelope=envelope)
        started.append(server)
        server.initialize()
        return server
    yield start
    for server in started:
        server.kill()


def wait_for(condition, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(0.2)
    return condition()


def code_of(server) -> dict:
    """The code identity `targets` reports."""
    ok, text = server.call('targets')
    assert ok, text
    return json.loads(text)['code']


def test_a_change_reaches_the_next_call(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    front = server.process.pid
    assert 'reload' in server.tools()
    before = code_of(server)['python']
    write_config(project, True)
    assert wait_for(lambda: code_of(server)['python'] != before)
    assert server.process.pid == front and server.process.poll() is None
    assert code_of(server)['stale'] is False


def test_a_call_cut_by_reload_fails_clearly_and_one_during_it_waits(server_of, fake):
    async def slow(request, conn):
        await asyncio.sleep(3)
        return 'late'
    fake.on('return "slow"', slow)
    server = server_of('--prefix', fake.prefix)
    cut = server.request('tools/call', {'name': 'lua_read', 'arguments': {'chunk': 'return "slow"'}})
    wait_for(lambda: any(request.chunk == 'return "slow"' for request in fake.requests))
    reload = server.request('tools/call', {'name': 'reload', 'arguments': {}})
    waits = server.request('tools/call', {'name': 'lua_read', 'arguments': {'chunk': 'return ...', 'args': [7]}})
    ok, text = server.text_of(server.answer(cut))
    assert not ok and 'reloading' in json.loads(text)['error']['message']
    ok, text = server.text_of(server.answer(reload))
    assert ok and json.loads(text)['reloaded'] is True
    assert untargeted(server.text_of(server.answer(waits))) == (True, '[7]')


def test_sessions_after_reload_say_they_are_new(server_of, fake):
    server = server_of('--prefix', fake.prefix)
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [1], 'session': 's'})[0]
    assert server.call('reload')[0]
    ok, text = server.call('lua_read', {'chunk': 'return ...', 'args': [2], 'session': 's'})
    assert ok
    notices = json.loads(text)['notices']
    assert any('session s is new' in notice and 'reloaded' in notice for notice in notices)


def test_a_reload_leaves_tick_mods_to_the_agent(server_of, fake, project):
    """Mods run in the agent: a reload neither waits for them nor stops them."""
    async def started(request, conn):
        return {'name': request.args[0], 'state': 'running'}
    fake.on(START_CHUNK, started)
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    ok, text = server.call('mod_start', {'name': 'm', 'chunk': 'function on_tick() end'})
    assert ok and json.loads(text)['state'] == 'running', text
    sent = len(fake.requests)
    before = code_of(server)['python']
    write_config(project, True)
    assert wait_for(lambda: code_of(server)['python'] != before, 10)   # reloaded unasked
    assert not any('mod_stop' in (request.chunk or '') for request in fake.requests[sent:])


def test_a_worker_that_fails_to_load_says_why_and_recovers(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    (project / 'reagentlive.json').write_text('{"names": [', encoding='utf-8')   # not JSON
    ok, text = server.call('reload')
    assert not ok and 'failed to load' in text, text
    ok, text = server.call('lua_read', {'chunk': 'return 1'})
    assert not ok and 'failed to load' in text
    write_config(project, False)
    assert wait_for(lambda: untargeted(server.call('lua_read', {'chunk': 'return ...', 'args': [3]})) == (True, '[3]'),
                    30)


def test_no_reload_serves_in_one_process(server_of, fake):
    server = server_of('--prefix', fake.prefix, '--no-reload')
    assert 'reload' not in server.tools()
    code = code_of(server)
    assert code['reload'] == 'off' and code['stale'] is False


def test_front_idles_and_ends_its_worker_with_stdin(server_of, fake):
    server = server_of('--prefix', fake.prefix)
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [1]})[0]
    assert server.cpu_over(2.0) < 0.2
    server.process.stdin.close()
    assert server.exited_within(10.0), ''.join(server.stderr)
    assert wait_for(lambda: not fake.conns, 5), 'the worker kept its connection'


def test_a_broken_project_at_start_still_stops_the_server(project):
    (project / 'reagentlive.json').write_text('{"names": 1}', encoding='utf-8')
    server = Server('--prefix', 'rltest-nobody', '--project', str(project))
    try:
        assert server.exited_within(20.0) and server.process.returncode == 2
    finally:
        server.kill()


@pytest.mark.parametrize('envelope', [False, True], ids=['handshake', 'envelope'])
def test_an_edit_reloads_within_seconds_with_no_call_running(server_of, fake, project, envelope):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=envelope)
    before = code_of(server)['python']
    write_config(project, True)
    time.sleep(4.0)   # idle: only the front's watch can reload
    code = code_of(server)
    assert code['stale'] is False and code['python'] != before, code


def test_an_envelope_client_keeps_its_era_through_reloads(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=True)
    assert 'reload' in server.tools()
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [1]}) == (True, '[1]')
    ok, text = server.call('reload')
    assert ok and json.loads(text)['code']['stale'] is False, text
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [2]}) == (True, '[2]')
    before = code_of(server)['python']
    write_config(project, True)
    assert wait_for(lambda: code_of(server)['python'] != before)
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [3]}) == (True, '[3]')
    assert not any(note.get('method') == 'notifications/tools/list_changed' for note in server.notifications)
