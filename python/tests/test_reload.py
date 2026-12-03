"""The reloading front (mcp/front.py): a change to the Python reaches the next call without restarting the
front, list_changed when the tools change, calls cut by a reload, calls during one, sessions, mods, a worker
that fails to load, and --no-reload."""
import asyncio
import json
import textwrap
import time

import pytest

from reagentlive.verbs.mods import START_CHUNK
from stdio_server import Server, untargeted

VERBS = '''\
from reagentlive.verbs.project import HostVerb
VERBS = [HostVerb('probe', 'Answers its version.', 'lua/probe.lua', args=lambda a: [{version!r}]){extra}]
'''
EXTRA = ",\n         HostVerb('added', 'A verb added while the server ran.', 'lua/probe.lua')"


def write_verbs(project, version: str, extra: bool = False):
    (project / 'verbs.py').write_text(VERBS.format(version=version, extra=EXTRA if extra else ''), encoding='utf-8')


@pytest.fixture
def project(tmp_path):
    (tmp_path / 'lua').mkdir()
    (tmp_path / 'lua' / 'probe.lua').write_text('-- probe.lua: echoes.\nreturn ...\n', encoding='utf-8')
    write_verbs(tmp_path, 'first')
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


def test_a_change_reaches_the_next_call_and_list_changed_is_sent(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    front = server.process.pid
    assert 'reload' in server.tools() and 'added' not in server.tools()
    assert server.value('probe') == (True, '["first"]')
    write_verbs(project, 'second', extra=True)
    assert server.wait_notification('notifications/tools/list_changed')
    assert 'added' in server.tools()
    assert server.value('probe') == (True, '["second"]')
    assert server.process.pid == front and server.process.poll() is None
    ok, text = server.call('status')
    assert ok and json.loads(text)['code']['stale'] is False


def test_a_description_change_alone_sends_list_changed(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    assert 'probe' in server.tools()
    (project / 'verbs.py').write_text(VERBS.format(version='first', extra='').replace('Answers its version.',
                                                                                      'Answers its version, reworded.'),
                                      encoding='utf-8')
    assert server.wait_notification('notifications/tools/list_changed')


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
    write_verbs(project, 'second')
    assert wait_for(lambda: server.value('probe') == (True, '["second"]'), 10)   # reloaded unasked
    assert not any('mod_stop' in (request.chunk or '') for request in fake.requests[sent:])


def test_a_worker_that_fails_to_load_says_why_and_recovers(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    (project / 'verbs.py').write_text('VERBS = [\n', encoding='utf-8')   # a syntax error
    ok, text = server.call('reload')
    assert not ok and 'failed to load' in text and 'SyntaxError' in text, text
    ok, text = server.call('lua_read', {'chunk': 'return 1'})
    assert not ok and 'failed to load' in text
    write_verbs(project, 'third')
    assert server.value('probe', timeout=30) == (True, '["third"]')


def test_no_reload_serves_in_one_process(server_of, fake):
    server = server_of('--prefix', fake.prefix, '--no-reload')
    assert 'reload' not in server.tools()
    code = json.loads(server.call('status')[1])['code']
    assert code['reload'] == 'off' and code['stale'] is False


def test_front_idles_and_ends_its_worker_with_stdin(server_of, fake):
    server = server_of('--prefix', fake.prefix)
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [1]})[0]
    assert server.cpu_over(2.0) < 0.2
    server.process.stdin.close()
    assert server.exited_within(10.0), ''.join(server.stderr)
    assert wait_for(lambda: not fake.conns, 5), 'the worker kept its connection'


@pytest.mark.parametrize('broken', [textwrap.dedent('VERBS = [1]')])
def test_a_broken_project_at_start_still_stops_the_server(project, broken):
    (project / 'verbs.py').write_text(broken, encoding='utf-8')
    server = Server('--prefix', 'rltest-nobody', '--project', str(project))
    try:
        assert server.exited_within(20.0) and server.process.returncode == 2
    finally:
        server.kill()


@pytest.mark.parametrize('envelope', [False, True], ids=['handshake', 'envelope'])
def test_an_edit_reloads_within_seconds_with_no_call_running(server_of, fake, project, envelope):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=envelope)
    assert server.value('probe') == (True, '["first"]')
    write_verbs(project, 'second')
    time.sleep(4.0)   # idle: only the front's watch can reload
    ok, text = server.call('status')
    assert json.loads(text)['code']['stale'] is False, text
    assert server.value('probe') == (True, '["second"]')


def test_an_edit_to_the_host_config_reloads_too(server_of, fake, project):
    (project / 'reagentlive.json').write_text('{}', encoding='utf-8')
    server = server_of('--prefix', fake.prefix, '--project', str(project))
    before = json.loads(server.call('status')[1])['code']['python']
    (project / 'reagentlive.json').write_text('{"names": {"enabled": false}}', encoding='utf-8')
    time.sleep(4.0)   # idle: only the front's watch can reload
    code = json.loads(server.call('status')[1])['code']
    assert code['stale'] is False and code['python'] != before, code


def test_an_envelope_client_keeps_its_era_through_reloads(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=True)
    assert 'reload' in server.tools()
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [1]}) == (True, '[1]')
    ok, text = server.call('reload')
    assert ok and json.loads(text)['code']['stale'] is False, text
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [2]}) == (True, '[2]')
    write_verbs(project, 'second', extra=True)
    deadline = time.monotonic() + 15
    while 'added' not in server.tools() and time.monotonic() < deadline:
        time.sleep(0.5)
    assert 'added' in server.tools()
    assert server.value('probe') == (True, '["second"]')
    assert not any(note.get('method') == 'notifications/tools/list_changed' for note in server.notifications)


def test_an_envelope_client_is_told_when_its_tool_list_went_stale(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=True)
    assert 'added' not in server.tools()
    write_verbs(project, 'second', extra=True)

    def told():
        ok, text = server.call('status')
        return json.loads(text).get('tools_changed') if ok else None
    changed = wait_for(told)
    assert changed and changed['added'] == ['added'] and changed['removed'] == [], changed
    assert 'reconnect' in changed['note']
    assert told()   # every status says it
    ok, text = server.value('probe')   # another call: said once per change, and status already said it
    assert ok and text == '["second"]'
    assert 'added' in server.tools()   # the client listed again: nothing more to say
    assert told() is None


def test_an_envelope_client_is_told_when_a_tool_description_changed(server_of, fake, project):
    server = server_of('--prefix', fake.prefix, '--project', str(project), envelope=True)
    assert 'probe' in server.tools()
    (project / 'verbs.py').write_text(VERBS.format(version='first', extra='').replace('Answers its version.',
                                                                                      'Answers its version, reworded.'),
                                      encoding='utf-8')

    def told():
        ok, text = server.call('status')
        return json.loads(text).get('tools_changed') if ok else None
    changed = wait_for(told)
    assert changed and changed['changed'] == ['probe'] and changed['added'] == changed['removed'] == [], changed
    server.tools()   # the client listed again: nothing more to say
    assert told() is None
