"""Tick mods from the client's side (verbs/mods.py) over the fake agent: each verb is one call; start sends
the mod's files alone (the agent runs its own library and names) as rl.mod_start's arguments through the writing
path, and fails
when the mod went off; stop and list do not write, so a read-only server serves them; the CLI's mod start,
stop and list. The supervisor itself (strikes, restarts, not_ready, pauses, the tick's share, takeover) runs
in the agent tests (tests/agent/mods_tests.cpp) and against a real host (tests/live)."""
import asyncio
import json

from mcp import Client as McpClient

from conftest import error_of
from stdio_server import untargeted
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.verbs import Tools
from reagentlive.verbs.targets import Pool
from reagentlive.names import NAMES_OFF
from reagentlive.verbs.mods import LIST_CHUNK, START_CHUNK, STOP_CHUNK

MOD = 'function on_tick() end'


def session(fake, body, read_only=False, prelude=None):
    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        if prelude is not None:
            client.prelude = lambda: prelude
        tools = Tools(client, CallLog('', client='mcp'))
        try:
            async with McpClient(build(Pool.of(tools), read_only=read_only)) as mcp:
                return await body(mcp)
        finally:
            await tools.close()
            await client.close()
    return asyncio.run(go())


def answering(fake, chunk, value):
    """The fake answers `chunk` with value(request)."""
    async def handler(request, conn):
        return value(request)
    fake.on(chunk, handler)


def doc(result):
    return json.loads(untargeted((True, result.content[0].text))[1])


def only(fake, chunk):
    return [request for request in fake.requests if request.chunk == chunk]


def test_start_is_one_writing_call_carrying_the_mods_files(fake, tmp_path, agent_names_file):
    answering(fake, START_CHUNK, lambda request: {'name': request.args[0], 'state': 'running', 'strikes': 0})
    helper, main = tmp_path / 'helper.lua', tmp_path / 'fly.lua'
    helper.write_text('H = 1', encoding='utf-8')
    main.write_text(MOD, encoding='utf-8')

    async def body(mcp):
        return await mcp.call_tool('mod_start', {'name': 'fly', 'file': [str(helper), str(main)], 'chunk': 'X = 2',
                                                 'replace': True})
    started = session(fake, body, prelude='-- the natives')
    assert not started.is_error and doc(started)['state'] == 'running'
    (request,) = only(fake, START_CHUNK)
    assert request.body['mutating'] is True and request.session is None
    name, files, chunk, opts, wait_us = request.args
    assert (name, chunk, opts, wait_us) == ('fly', 'X = 2', {'replace': True}, 20_000_000)
    # No library, no prelude: a mod runs as it would from the mods folder, but with the host's names off
    # (none configured here) and a names file the agent loads, its session turns the agent's names off first.
    assert [file['name'] for file in files[:1]] == ['names-off'] and files[0]['text'] == NAMES_OFF
    files = files[1:]
    assert len(files) == 2
    assert files[0]['name'].endswith('helper.lua') and files[1]['name'].endswith('fly.lua')
    assert files[0]['text'] == 'H = 1' and files[1]['text'] == MOD


def test_a_mod_that_went_off_while_starting_fails_the_start(fake):
    answering(fake, START_CHUNK, lambda request: {
        'name': 'fly', 'state': 'off', 'strikes': 0,
        'last_error': {'kind': 'runtime', 'message': 'boom', 'traceback': 'mod:fly:1'}})

    async def body(mcp):
        return await mcp.call_tool('mod_start', {'name': 'fly', 'chunk': MOD})
    started = session(fake, body)
    assert started.is_error
    error = error_of(started.content[0].text)
    assert error['kind'] == 'runtime' and error['message'] == 'mod fly is off: boom'


def test_refusals_send_nothing(fake):
    async def body(mcp):
        return [await mcp.call_tool('mod_start', {'name': 'no spaces', 'chunk': MOD}),
                await mcp.call_tool('mod_start', {'name': 'fly'}),
                await mcp.call_tool('mod_stop', {'name': 'bad/name'})]
    for answer in session(fake, body):
        assert answer.is_error
    assert not fake.requests


def test_stop_and_list_do_not_write(fake):
    answering(fake, STOP_CHUNK, lambda request: {'name': request.args[0], 'state': 'stopped'})
    answering(fake, LIST_CHUNK, lambda request: [{'name': 'fly', 'state': 'running'}])

    async def body(mcp):
        return [doc(await mcp.call_tool('mod_stop', {'name': 'fly'})),
                doc(await mcp.call_tool('mod_stop', {'name': '*'})),
                doc(await mcp.call_tool('mod_list', {})),
                doc(await mcp.call_tool('mod_list', {'name': 'fly'}))]
    stopped, every, listed, named = session(fake, body)
    assert stopped == {'name': 'fly', 'state': 'stopped'} and every['name'] == '*'
    assert listed == named == [{'name': 'fly', 'state': 'running'}]
    stops, lists = only(fake, STOP_CHUNK), only(fake, LIST_CHUNK)
    assert [request.args for request in stops] == [['fly', 12_000_000], ['*', 12_000_000]]
    assert [request.args for request in lists] == [[], ['fly']]
    assert not any(request.body.get('mutating') for request in stops + lists)


def test_a_read_only_server_lists_and_stops_but_cannot_start(fake):
    answering(fake, STOP_CHUNK, lambda request: {'name': request.args[0], 'state': 'stopping'})
    answering(fake, LIST_CHUNK, lambda request: [])

    async def body(mcp):
        listed = {tool.name for tool in (await mcp.list_tools()).tools}
        return listed, [await mcp.call_tool('mod_start', {'name': 'fly', 'chunk': MOD}),
                        await mcp.call_tool('mod_stop', {'name': 'fly'}),
                        await mcp.call_tool('mod_list', {})]
    listed, (start, stop, list_) = session(fake, body, read_only=True)
    assert {'mod_stop', 'mod_list'} <= listed and 'mod_start' not in listed
    assert start.is_error and 'read-only' in start.content[0].text
    assert not stop.is_error and not list_.is_error
    assert not only(fake, START_CHUNK) and not any(request.body.get('mutating') for request in fake.requests)


def cli(fake, tool, *pairs):
    return cli_main(['tool', tool, '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', '--write', *pairs])


def test_the_cli_starts_stops_and_lists(fake, tmp_path, capsys):
    answering(fake, START_CHUNK, lambda request: {'name': request.args[0], 'state': 'waiting'})
    answering(fake, STOP_CHUNK, lambda request: [{'name': 'oar_maps', 'state': 'stopped'}])
    answering(fake, LIST_CHUNK, lambda request: [{'name': 'oar_maps', 'state': 'waiting'}])
    mod = tmp_path / 'oar_maps.lua'
    mod.write_text(MOD, encoding='utf-8')
    assert cli(fake, 'mod_start', 'name=oar_maps', f'file={mod}') == 0
    assert json.loads(capsys.readouterr().out)['name'] == 'oar_maps'
    assert cli(fake, 'mod_start', 'name=other', f'file={mod}', 'replace=true') == 0
    capsys.readouterr()
    assert only(fake, START_CHUNK)[-1].args[0] == 'other' and only(fake, START_CHUNK)[-1].args[3] == {'replace': True}
    assert cli(fake, 'mod_list') == 0
    assert json.loads(capsys.readouterr().out) == [{'name': 'oar_maps', 'state': 'waiting'}]
    assert cli(fake, 'mod_stop', 'name=*') == 0
    capsys.readouterr()
    assert only(fake, STOP_CHUNK)[-1].args[0] == '*'
    # Refused before any call: no chunk or file, no name.
    sent = len(fake.requests)
    assert cli(fake, 'mod_start', 'name=x') == 1
    assert cli(fake, 'mod_stop') == 1
    assert 'needs name' in error_of(capsys.readouterr().out.splitlines()[-1])['message']
    assert len(fake.requests) == sent
