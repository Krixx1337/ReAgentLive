"""The MCP server and the CLI over the fake agent, and the per-call JSONL log."""
import asyncio
import json
import re
import time

import pytest

from mcp import Client as McpClient

from conftest import error_of, result_of
from fake_agent import Error, wait_until
from stdio_server import untargeted
from reagentlive.cli import main as cli_main
from reagentlive.cli import parse_arg
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import CHEAT_SHEET, build
from reagentlive.mcp.server import tool_list
from reagentlive.ue.verbs import (EACH_CHUNK, FIND_CHUNK, GAME_THREAD_CHUNK, GET_CHUNK, READ_CHUNK, SCRIPT_CHUNK,
                                  SYMBOLS_CHUNK)
from reagentlive.verbs import Tools
from reagentlive.verbs.targets import Pool


def mcp_session(fake, body, log_path=None, read_only=False, **client_options):
    client_options.setdefault('stall', 5.0)

    async def go():
        client = Client(fake.prefix, fake.pid, **client_options)
        server = build(Pool.of(Tools(client, CallLog(log_path or '', client='mcp'))), read_only=read_only)
        try:
            async with McpClient(server) as mcp:
                return await body(mcp)
        finally:
            await client.close()
    return asyncio.run(go())


def text(result):
    """A tool's answer without the `target` key the server names first (test_targets checks it)."""
    return untargeted((True, result.content[0].text))[1]


# Concepts the agent dropped (hard deadlines, held mods, skipped ticks, fair shares): no tool text names them.
REMOVED = ('deadline_us', 'deadline overrun', 'fair share', 'half-tick', 'half tick')
REMOVED_MOD = REMOVED + ('held', 'skipped')


def test_tool_texts_name_no_removed_concepts():
    for native in (False, True):
        for tool in tool_list(False, native=native):
            text = tool.description + ' ' + json.dumps(tool.input_schema)
            words = REMOVED_MOD if tool.name.startswith('mod_') else REMOVED
            for word in words:
                assert not re.search(r'\b' + re.escape(word) + r'\b', text), (tool.name, word)


def test_the_tool_list_and_the_read_only_server(fake):
    async def tools(mcp):
        return {tool.name: tool for tool in (await mcp.list_tools()).tools}
    full = mcp_session(fake, tools)
    typed = {'find', 'get', 'each', 'read', 'peek', 'script'}
    code = {'disasm', 'xrefs', 'touches', 'disp_scan', 'vcalls', 'sig_check', 'sig_bytes', 'labels_sign', 'labels_port',
            'labels_check'}
    exports = {'export_labels', 'export_layout', 'sdk_dump', 'assets_export', 'ida_workspace'}
    mods = {'mod_start', 'mod_stop', 'mod_list'}
    assert set(full) == {'lua_read', 'lua_write', 'describe', 'game_thread', 'status', 'targets'} | typed | code | exports | mods
    assert full['mod_start'].annotations.destructive_hint and full['mod_list'].annotations.read_only_hint
    assert all(full[name].annotations.read_only_hint for name in typed | code - {'labels_sign', 'labels_port'})
    # Labels, export and game_thread tools stay available in read-only mode (lua_write stays blocked).
    for non_read_only in ('labels_sign', 'labels_port', 'export_labels', 'export_layout', 'sdk_dump', 'assets_export',
                          'ida_workspace', 'game_thread'):
        assert not full[non_read_only].annotations.read_only_hint and not full[non_read_only].annotations.destructive_hint
    assert full['lua_read'].description == CHEAT_SHEET and len(CHEAT_SHEET) < 2500
    assert 'cheat-sheet' in full['lua_write'].description
    assert full['lua_read'].annotations.read_only_hint and full['lua_write'].annotations.destructive_hint
    assert full['lua_read'].input_schema['additionalProperties'] is False
    assert set(mcp_session(fake, tools, read_only=True)) == (
        {'lua_read', 'describe', 'game_thread', 'status', 'targets', 'mod_stop', 'mod_list'} | typed | code | exports)

    async def sneaky(mcp):
        return await mcp.call_tool('lua_write', {'chunk': 'return 1'})
    refused = mcp_session(fake, sneaky, read_only=True)
    assert refused.is_error and 'read-only' in text(refused) and not fake.requests


def test_lua_read_and_lua_write_differ_only_in_the_mutating_bit(fake):
    async def body(mcp):
        read = await mcp.call_tool('lua_read', {'chunk': 'return ...', 'args': ['0x10', 2], 'session': 's'})
        write = await mcp.call_tool('lua_write', {'chunk': 'return ...', 'args': [1]})
        return read, write
    read, write = mcp_session(fake, body)
    assert not read.is_error and text(read) == '[16,2]'   # hex text in MCP args arrives as the integer
    assert not write.is_error
    assert 'mutating' not in fake.requests[0].body and fake.requests[1].body['mutating'] is True


def test_arguments_are_checked_before_anything_is_sent(fake):
    async def body(mcp):
        return (await mcp.call_tool('lua_read', {'chunk': 'x', 'sesion': 's'}),
                await mcp.call_tool('lua_read', {'timeout': 3}),
                await mcp.call_tool('lua_read', {'chunk': 'x', 'close': 'yes'}),
                await mcp.call_tool('lua_read', {'chunk': 'x', 'session': None}))
    guessed, empty, wrong, nulls = mcp_session(fake, body)
    assert guessed.is_error and "unknown argument 'sesion'" in text(guessed)
    assert empty.is_error and 'needs chunk or file' in text(empty)
    assert wrong.is_error and 'close must be boolean' in text(wrong)
    assert not nulls.is_error
    assert len(fake.requests) == 1


def test_the_typed_reads_call_the_library_with_converted_args(fake):
    seen = []

    async def answer(request, conn):
        seen.append((request.body['chunk'], request.args, [f['name'] for f in request.body.get('files', [])]))
        return [{'ref': {'ref': [12, 0, 0x7ff600001000], 'kind': 'ue', 'class': 'Actor'}, 'name': 'Actor_0'}]
    for chunk in (FIND_CHUNK, GET_CHUNK, EACH_CHUNK, READ_CHUNK):
        fake.on(chunk, answer)

    async def body(mcp):
        return [await mcp.call_tool('find', {'class': 'Actor', 'live': True, 'max': 5}),
                await mcp.call_tool('get', {'object': 'ue:Actor@0x7ff600001000#12', 'paths': ['Health', 'Stats.Armor']}),
                await mcp.call_tool('each', {'class': 'Actor', 'fields': ['Health']}),
                await mcp.call_tool('read', {'at': '0x7ff600001000', 'n': 8}),
                await mcp.call_tool('get', {})]
    find, get, each, read, missing = mcp_session(fake, body)
    assert not find.is_error and text(find) == '[{"name":"Actor_0","ref":"ue:Actor@0x7ff600001000#12"}]'
    assert 'unreal.find(options)' in seen[0][0]
    # one shape whatever the walk found: {rows, more, note?}; each adds failed?
    assert FIND_CHUNK.endswith('return {rows = rows, more = more == true, note = note}')
    assert EACH_CHUNK.endswith('return {rows = rows, more = more == true, note = note, failed = failed}')
    assert seen[0][1] == [{'class': 'Actor', 'live': True, 'max': 5}]
    assert seen[0][2] and all(name.startswith('lib/') for name in seen[0][2])   # the library goes along
    assert seen[1][1] == [{'ref': [12, 0, 0x7ff600001000], 'kind': 'ue', 'class': 'Actor'}, ['Health', 'Stats.Armor'], {}]
    assert seen[2][1] == [{'class': 'Actor', 'fields': ['Health'], 'live': True}]
    assert seen[3][1] == [0x7ff600001000, 0, 8, None]
    assert missing.is_error and 'get needs object' in text(missing) and len(seen) == 4


def test_the_script_tool_runs_both_chunks_and_checks_its_arguments(fake):
    fn = {'ref': [12, 0, 0x7ff600001000], 'kind': 'ue', 'class': 'Function'}

    async def bytecode(request, conn):
        return {'fn': fn, 'address': 0x7ff600001000, 'name': 'Tick', 'owner': 'Actor_C', 'code': b'S'}

    async def symbols(request, conn):
        return {'objects': [], 'properties': [], 'names': []}
    fake.on(SCRIPT_CHUNK, bytecode)
    fake.on(SYMBOLS_CHUNK, symbols)

    async def body(mcp):
        return (await mcp.call_tool('script', {'object': 'ue:Actor_C@0x7ff600002000#14', 'function': 'Tick',
                                               'match': 'nop'}),
                await mcp.call_tool('script', {'function': 'Tick'}),
                await mcp.call_tool('script', {'object': 'A', 'entry': -1}))
    ok, missing, negative = mcp_session(fake, body, read_only=True)
    assert not ok.is_error
    out = result_of(text(ok))
    assert out['function'] == 'Actor_C:Tick' and out['statements'] == [{'offset': '+0x0', 'op': 'Nothing', 'text': 'nop'}]
    assert fake.requests[0].args == [{'ref': [14, 0, 0x7ff600002000], 'kind': 'ue', 'class': 'Actor_C'}, 'Tick', True, True]
    assert fake.requests[0].body.get('mutating') is None and fake.requests[1].body.get('mutating') is None
    assert missing.is_error and 'script needs object' in text(missing)
    assert negative.is_error and 'entry must be at least 0' in text(negative)
    assert len(fake.requests) == 2


def test_game_thread_tool_and_cli_work_in_read_only_mode(fake, capsys):
    seen = []

    async def answer(request, conn):
        seen.append((request.args, bool(request.body.get('mutating'))))
        action = request.args[0]
        mode = {'state': 'off', 'find': 'found', 'arm': 'on', 'off': 'stopped'}[action]
        return {'mode': mode, 'text': action, 'thread': 42, 'viewport': 0x1000, 'table': 0x2000,
                'draw': 0x7ff600003000, 'entry': 0x7ff600003000, 'entry_in_code': True, 'last_tick_ms': 99}

    fake.on(GAME_THREAD_CHUNK, answer)

    async def body(mcp):
        return (await mcp.call_tool('game_thread', {}),
                await mcp.call_tool('game_thread', {'action': 'find', 'wait_ms': 500}),
                await mcp.call_tool('game_thread', {'action': 'arm'}),
                await mcp.call_tool('game_thread', {'action': 'off'}),
                await mcp.call_tool('game_thread', {'action': 'bogus'}))

    state, found, armed, off, bad = mcp_session(fake, body, read_only=True)
    assert not state.is_error and not found.is_error and not armed.is_error and not off.is_error
    assert bad.is_error and 'must be one of' in text(bad)
    assert seen == [
        (['state', False, 2000], False),
        (['find', False, 500], False),
        (['arm', False, 2000], True),
        (['off', False, 2000], True),
    ]
    parsed = json.loads(text(armed))
    assert parsed['mode'] == 'on' and parsed['viewport'] == '0x1000' and parsed['draw'] == '0x7ff600003000'
    assert parsed['thread'] == 42

    rc = cli_main(['game-thread', 'arm', '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', '--force'])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)['mode'] == 'on'
    assert seen[-1] == (['arm', True, 2000], True)


def test_errors_are_tool_errors_with_kind_and_traceback(fake, tmp_path):
    script = tmp_path / 'scan.lua'
    script.write_text('local x = nil\nreturn x.y\n', encoding='utf-8')

    async def broken(request, conn):
        name = request.body['files'][-1]['name']
        return Error('runtime', f"{name}:2: attempt to index a nil value (local 'x')",
                     traceback=f'{name}:2: in main chunk', chunk_line=2)
    fake.on(None, broken)

    async def body(mcp):
        return await mcp.call_tool('lua_read', {'file': str(script)})
    result = mcp_session(fake, body)
    assert result.is_error
    error = error_of(text(result))
    assert error['kind'] == 'runtime' and 'scan.lua:2:' in error['message']
    assert error['traceback'] and error['chunk_line'] == 2


def test_a_long_result_becomes_a_digest_that_points_at_last(fake):
    rows = [{'a': 0x7ff600000000 + i, 'name': f'Obj_{i}'} for i in range(2000)]

    async def many(request, conn):
        return rows
    fake.on('many', many)

    async def body(mcp):
        return await mcp.call_tool('lua_read', {'chunk': 'many', 'session': 'work', 'max_chars': 2000})
    result = mcp_session(fake, body)
    assert not result.is_error and len(text(result)) <= 2000
    out = json.loads(text(result))
    assert out['status'].startswith('cut to a digest') and '`last`' in out['digest']['more'][0]


def test_a_timeout_through_mcp_is_a_limit_error_and_never_hangs(fake):
    async def hang(request, conn):
        await request.cancelled.wait()
        return Error('limit', 'cancelled')
    fake.on('hang', hang)

    async def body(mcp):
        started = time.monotonic()
        result = await mcp.call_tool('lua_read', {'chunk': 'hang', 'timeout': 0.3})
        return result, time.monotonic() - started
    result, took = mcp_session(fake, body)
    assert result.is_error and error_of(text(result))['kind'] == 'limit'
    assert error_of(text(result))['message'].startswith('timeout: 0.3 s passed')
    assert took < 2


def test_two_named_sessions_at_once(fake):
    async def put(request, conn):
        conn.session(request)['v'] = request.args[0]
        await asyncio.sleep(0.2)
        return conn.session(request)['v']
    fake.on('put', put)

    async def body(mcp):
        return await asyncio.gather(mcp.call_tool('lua_read', {'chunk': 'put', 'args': [1], 'session': 'a'}),
                                    mcp.call_tool('lua_read', {'chunk': 'put', 'args': [2], 'session': 'b'}))
    started = time.monotonic()
    a, b = mcp_session(fake, body)
    assert result_of(text(a)) == 1 and result_of(text(b)) == 2   # with a status: spanned N ticks
    assert time.monotonic() - started < 2


def test_describe_and_status(fake):
    async def described(request, conn):
        filter, options = request.args
        out = {'ops': [{'name': 'mem.read', 'sig': 'mem.read(a, n) -> bytes'}], 'modules': [{'name': 'ue',
                                                                                             'state': 'ready'}]}
        if filter == '?':
            return out['modules']
        if options.get('globals'):
            out['globals'] = [{'name': 'twice', 'type': 'function'}]
        return out
    from reagentlive.verbs import DESCRIBE_CHUNK, MODULES_CHUNK
    fake.on(DESCRIBE_CHUNK, described)

    async def modules(request, conn):
        return [{'name': 'ue', 'state': 'ready'}]
    fake.on(MODULES_CHUNK, modules)

    async def body(mcp):
        plain = await mcp.call_tool('describe', {'filter': 'mem'})
        globals_ = await mcp.call_tool('describe', {'session': 's'})
        # The board, as the agent writes it: this server's session and another client's mod.
        fake.board.row(0, 's', owner=1, calls=2, ticks=2)
        fake.board.row(1, 'mod:other', state='running', owner=9, ticks=500, cost=(30, 25, 90), note='ticks=480 skipped=0')
        fake.board.counts(2, 2)
        return plain, globals_, await mcp.call_tool('status', {})
    plain, globals_, status = mcp_session(fake, body)
    assert 'mem.read(a, n)' in text(plain) and 'globals' not in text(plain)
    assert fake.requests[0].args == ['mem', {'examples': False, 'globals': False}]
    assert '"twice"' in text(globals_)
    report = json.loads(text(status))
    assert report['generation'] == 1 and report['build'] == 'fake-build' and report['last_tick'] == 'engine'
    assert report['ticks_per_second'] > 10 and report['modules'] == [{'name': 'ue', 'state': 'ready'}]
    assert report['connected'] is True and report['connections'] == 2
    assert [(row['name'], row['mine'], row['owner']) for row in report['sessions']] == [
        ('mod:other', False, 9), ('s', True, 1)]   # every client's, mod: first
    assert report['sessions'][0]['cost_max_us'] == 90 and report['sessions'][0]['note'] == 'ticks=480 skipped=0'


def test_status_without_an_agent_says_so():
    async def go():
        async with Client('rltest-nobody') as client:
            return await Tools(client).status()
    answer = asyncio.run(go())
    assert not answer.ok and error_of(answer.text)['kind'] == 'agent'
    assert error_of(answer.text)['message'].startswith('no agent found')


def test_the_log_has_one_record_per_call_joinable_by_request_id(fake, tmp_path):
    log = tmp_path / 'calls.jsonl'
    script = tmp_path / 'one.lua'
    script.write_text('return 1\n', encoding='utf-8')

    async def broken(request, conn):
        return Error('compile', '[string "chunk"]:1: unexpected symbol')
    fake.on('bad chunk(', broken)

    async def body(mcp):
        await mcp.call_tool('lua_read', {'file': str(script), 'chunk': 'return ...', 'args': [1], 'session': 's'})
        await mcp.call_tool('lua_read', {'chunk': 'bad chunk('})
    mcp_session(fake, body, log_path=str(log))
    good, bad = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
    assert good['request_id'] == fake.requests[0].id and bad['request_id'] == fake.requests[1].id
    assert good['tool'] == 'lua_read' and good['session'] == 's' and good['ok'] is True
    assert good['file'][0]['path'] == str(script) and len(good['file'][0]['hash']) == 16
    assert good['chunk_chars'] == len('return ...') and good['ticks'] >= 1 and good['bytes'] > 0
    assert {'duration_ms', 'chars', 'returned', 'digest', 'truncated', 'held_us', 'generation'} <= set(good)
    assert bad['ok'] is False and bad['error_kind'] == 'compile' and bad['chunk_text'] == 'bad chunk('


def test_the_agent_not_reading_ends_the_call_and_drops_the_connection(fake):
    async def stop_reading(request, conn):
        conn.transport.pause_reading()
        return 'paused'
    fake.on('stop', stop_reading)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0, write_stall=0.5) as client:
            await client.run(chunk='stop')
            started = time.monotonic()
            outcome = await client.run(chunk='x', args=['y' * (6 << 20)], timeout=10)
            return outcome, time.monotonic() - started, client.connection.alive
    outcome, took, alive = asyncio.run(go())
    assert outcome.error_kind == 'agent' and 'no read' in outcome.envelope['error']['message']
    assert took < 2.5 and not alive


# The CLI

def test_cli_args_parse_as_hex_numbers_json_or_text():
    given = ['0x7ff6', '-0x10', "'0x10", '"0x10"', '12', '1.5', 'true', 'null', '[1,2]', 'name', '0xzz']
    assert [parse_arg(a) for a in given] == [0x7ff6, -16, '0x10', '0x10', 12, 1.5, True, None, [1, 2], 'name',
                                             '0xzz']


def cli(fake, *argv):
    return cli_main([argv[0], '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', *argv[1:]])


def test_cli_run_describe_and_status(fake, tmp_path, capsys):
    script = tmp_path / 'echo.lua'
    script.write_text('return ...\n', encoding='utf-8')

    async def echo_file(request, conn):
        return request.args
    fake.on(None, echo_file)
    assert cli(fake, 'run', str(script), '0x20', 'name') == 0
    assert capsys.readouterr().out.strip() == '[32,"name"]'
    assert fake.requests[-1].body['files'][-1]['text'] == 'return ...\n'
    assert 'session' not in fake.requests[-1].body

    assert cli(fake, 'run', '-e', 'return ...', '5') == 0
    assert capsys.readouterr().out.strip() == '[5]'

    async def fails(request, conn):
        return Error('fault', 'mem.u64: 0x10 is not readable', op='mem.u64')
    fake.on('boom', fails)
    assert cli(fake, 'run', '-e', 'boom') == 1
    assert error_of(capsys.readouterr().out) == {'kind': 'fault', 'message': 'mem.u64: 0x10 is not readable',
                                                'op': 'mem.u64'}

    async def modules(request, conn):
        return []
    from reagentlive.verbs import MODULES_CHUNK
    fake.on(MODULES_CHUNK, modules)
    assert cli(fake, 'status') == 0
    assert json.loads(capsys.readouterr().out)['generation'] == 1
    assert cli(fake, 'run') == 2


def test_cli_prints_text_the_console_code_page_cannot_hold(fake, monkeypatch):
    # Game text holds emoji; a pipe on a cp1252 console would raise UnicodeEncodeError mid-print.
    import io
    import sys
    out = io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='strict')
    monkeypatch.setattr(sys, 'stdout', out)

    async def echo(request, conn):
        return request.args
    fake.on(None, echo)
    assert cli(fake, 'run', '-e', 'return ...', 'Gol 😀 é') == 0
    out.flush()
    assert json.loads(out.buffer.getvalue().decode('utf-8')) == ['Gol 😀 é']


def test_cli_without_an_agent_exits_1(capsys):
    assert cli_main(['run', '--prefix', 'rltest-nobody', '--log', '', '-e', 'return 1']) == 1
    assert 'no agent: inject the DLL' in capsys.readouterr().out


def test_cancelling_the_mcp_tool_call_cancels_the_agent_call(fake):
    async def hang(request, conn):
        await asyncio.sleep(60)
    fake.on('hang', hang)

    async def body(mcp):
        task = asyncio.ensure_future(mcp.call_tool('lua_read', {'chunk': 'hang', 'session': 's', 'timeout': 20}))
        await asyncio.to_thread(wait_until, lambda: fake.requests)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.to_thread(wait_until, lambda: fake.cancels)
        return await mcp.call_tool('lua_read', {'chunk': 'return 1', 'args': [7], 'session': 's', 'timeout': 3})
    after = mcp_session(fake, body)
    assert fake.cancels == [fake.requests[0].id]
    assert not after.is_error and result_of(text(after)) == [7]


def test_a_globals_describe_keeps_the_sessions_last(fake):
    async def body(mcp):
        await mcp.call_tool('describe', {'session': 's'})
    mcp_session(fake, body)
    assert fake.requests[0].body['keep_last'] is True and fake.requests[0].body['session'] == 's'


def test_negative_limits_are_refused_by_the_schema(fake):
    async def body(mcp):
        return (await mcp.call_tool('lua_read', {'chunk': 'x', 'max_rows': -1}),
                await mcp.call_tool('lua_read', {'chunk': 'x', 'timeout': 0}))
    rows, timeout = mcp_session(fake, body)
    assert rows.is_error and 'max_rows must be at least 0' in text(rows)
    assert timeout.is_error and 'timeout must be more than 0' in text(timeout)
    assert not fake.requests



def test_cli_usage_errors_are_the_error_document(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli_main(['run', '--no-such-flag'])
    assert stopped.value.code == 2
    out = capsys.readouterr()
    assert error_of(out.out)['kind'] == 'usage' and 'no-such-flag' in error_of(out.out)['message'] and not out.err


def test_cli_run_e_with_files_is_a_preamble_run_first(fake, tmp_path, capsys):
    script = tmp_path / 'main.lua'
    script.write_text('return x\n', encoding='utf-8')

    async def sources(request, conn):
        return [f['name'] for f in request.body['files'] if not f['name'].startswith('lib/')]
    fake.on(None, sources)
    assert cli(fake, 'run', '-e', 'x = 5', '--file', str(script), '7') == 0
    body = fake.requests[-1].body
    assert 'chunk' not in body and body['args'] == [7]
    names = json.loads(capsys.readouterr().out)
    assert names[0] == 'chunk' and names[-1].endswith('main.lua')   # -e first, the file's result last
    assert [f['text'] for f in body['files'] if f['name'] == 'chunk'] == ['x = 5']


def test_cli_tool_reaches_every_mcp_tool_through_one_path(fake, capsys):
    seen = []

    async def answer(request, conn):
        seen.append(request.args)
        return {'rows': [], 'more': False}
    fake.on(FIND_CHUNK, answer)
    assert cli(fake, 'tool', 'find', 'class=Actor', 'max=5', 'live=true') == 0
    assert json.loads(capsys.readouterr().out) == {'rows': [], 'more': False}
    assert seen[-1] == [{'class': 'Actor', 'live': True, 'max': 5}]
    # --json and pairs together; a text-only key keeps its text (a number stays text for a string schema).
    assert cli(fake, 'tool', 'find', '--json', '{"class": "Actor"}', 'name=12') == 0
    capsys.readouterr()
    assert seen[-1] == [{'class': 'Actor', 'name': '12'}]

    async def echo(request, conn):
        return request.args
    fake.on('return ...', echo)
    assert cli(fake, 'tool', 'lua_read', 'chunk=return ...', 'args=[1,"0x20"]') == 0
    assert json.loads(capsys.readouterr().out) == [1, 32]
    assert not fake.requests[-1].body.get('mutating')
    # Read-only unless --write, as run: a writing tool is refused, nothing sent.
    sent = len(fake.requests)
    assert cli(fake, 'tool', 'lua_write', 'chunk=return ...') == 1
    assert '--write' in error_of(capsys.readouterr().out)['message']
    assert cli(fake, 'tool', 'mod_start', 'name=fly', 'chunk=function on_tick() end') == 1
    assert '--write' in error_of(capsys.readouterr().out)['message']
    assert len(fake.requests) == sent
    assert cli(fake, 'tool', 'lua_write', 'chunk=return ...', '--write') == 0
    capsys.readouterr()
    assert fake.requests[-1].body.get('mutating') is True

    # The schema's own checks, the server's refusals, usage errors.
    assert cli(fake, 'tool', 'find', 'max=-1') == 1
    assert 'max must be at least' in error_of(capsys.readouterr().out)['message']
    assert cli(fake, 'tool', 'no_such_tool') == 2
    assert error_of(capsys.readouterr().out)['kind'] == 'usage'
    assert cli(fake, 'tool', 'find', 'oops') == 2
    assert 'key=value' in error_of(capsys.readouterr().out)['message']
    assert cli(fake, 'tool', '--list') == 0
    listed = {tool['name']: tool for tool in json.loads(capsys.readouterr().out)['tools']}
    assert {'lua_read', 'lua_write', 'find', 'get', 'each', 'script', 'disasm', 'mod_start', 'mod_stop', 'mod_list',
            'status'} <= set(listed)
    assert listed['find']['read_only'] and not listed['lua_write']['read_only']
    assert 'class' in listed['find']['input_schema']['properties']
