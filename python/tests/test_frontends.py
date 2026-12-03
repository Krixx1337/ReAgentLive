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
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import CHEAT_SHEET, build
from reagentlive.mcp.server import tool_list
from reagentlive.ue.verbs import BYTECODE_SCRIPT, NAMES_SCRIPT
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
    for tool in tool_list(False):
        text = tool.description + ' ' + json.dumps(tool.input_schema)
        words = REMOVED_MOD if tool.name.startswith('mod_') else REMOVED
        for word in words:
            assert not re.search(r'\b' + re.escape(word) + r'\b', text), (tool.name, word)


def test_the_tool_list_and_the_read_only_server(fake):
    async def tools(mcp):
        return {tool.name: tool for tool in (await mcp.list_tools()).tools}
    full = mcp_session(fake, tools)
    code = {'bytecode', 'disasm', 'xrefs', 'touches', 'disp_scan', 'vcalls', 'sig_check', 'sig_bytes', 'labels_sign',
            'labels_port'}
    exports = {'export_labels', 'export_layout', 'sdk_dump', 'assets_export', 'ida_workspace'}
    mods = {'mod_start', 'mod_stop', 'mod_list'}
    assert set(full) == {'lua_read', 'lua_write', 'describe', 'targets'} | code | exports | mods
    assert len(full) == 22
    assert full['mod_start'].annotations.destructive_hint and full['mod_list'].annotations.read_only_hint
    assert all(full[name].annotations.read_only_hint for name in code - {'labels_sign', 'labels_port'})
    # The labels and export tools write local files only: listed in read-only mode (lua_write stays blocked).
    for non_read_only in ('labels_sign', 'labels_port', 'export_labels', 'export_layout', 'sdk_dump', 'assets_export',
                          'ida_workspace'):
        assert not full[non_read_only].annotations.read_only_hint and not full[non_read_only].annotations.destructive_hint
    assert full['lua_read'].description == CHEAT_SHEET and len(CHEAT_SHEET) < 2500
    assert 'cheat-sheet' in full['lua_write'].description
    assert full['lua_read'].annotations.read_only_hint and full['lua_write'].annotations.destructive_hint
    assert full['lua_read'].input_schema['additionalProperties'] is False
    assert set(mcp_session(fake, tools, read_only=True)) == (
        {'lua_read', 'describe', 'targets', 'mod_stop', 'mod_list'} | code | exports)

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


def test_the_bytecode_tool_runs_both_scripts_and_checks_its_arguments(fake):
    fn = {'ref': [12, 0, 0x7ff600001000], 'kind': 'ue', 'class': 'Function'}

    async def bytecode(request, conn):
        return {'fn': fn, 'address': 0x7ff600001000, 'name': 'Tick', 'owner': 'Actor_C', 'code': b'S'}

    async def symbols(request, conn):
        return {'objects': [], 'properties': [], 'names': []}
    with open(BYTECODE_SCRIPT, encoding='utf-8') as first, open(NAMES_SCRIPT, encoding='utf-8') as second:
        fake.on(first.read(), bytecode)
        fake.on(second.read(), symbols)

    async def body(mcp):
        return (await mcp.call_tool('bytecode', {'object': 'ue:Actor_C@0x7ff600002000#14', 'function': 'Tick',
                                                 'match': 'nop'}),
                await mcp.call_tool('bytecode', {'function': 'Tick'}),
                await mcp.call_tool('bytecode', {'object': 'A', 'entry': -1}))
    ok, missing, negative = mcp_session(fake, body, read_only=True)
    assert not ok.is_error
    out = result_of(text(ok))
    assert out['function'] == 'Actor_C:Tick' and out['statements'] == [{'offset': '+0x0', 'op': 'Nothing', 'text': 'nop'}]
    assert fake.requests[0].args == [{'ref': [14, 0, 0x7ff600002000], 'kind': 'ue', 'class': 'Actor_C'}, 'Tick', True, True]
    assert fake.requests[0].body['files'][-1]['name'].endswith('bytecode.lua')
    assert fake.requests[0].body.get('mutating') is None and fake.requests[1].body.get('mutating') is None
    assert missing.is_error and 'bytecode needs object' in text(missing)
    assert negative.is_error and 'entry must be at least 0' in text(negative)
    assert len(fake.requests) == 2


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


def test_describe(fake):
    async def described(request, conn):
        filter, options = request.args
        out = {'ops': [{'name': 'mem.read', 'sig': 'mem.read(a, n) -> bytes'}], 'modules': [{'name': 'ue',
                                                                                             'state': 'ready'}]}
        if filter == '?':
            return out['modules']
        if options.get('globals'):
            out['globals'] = [{'name': 'twice', 'type': 'function'}]
        return out
    from reagentlive.verbs import DESCRIBE_CHUNK
    fake.on(DESCRIBE_CHUNK, described)

    async def body(mcp):
        plain = await mcp.call_tool('describe', {'filter': 'mem'})
        globals_ = await mcp.call_tool('describe', {'session': 's'})
        return plain, globals_
    plain, globals_ = mcp_session(fake, body)
    assert 'mem.read(a, n)' in text(plain) and 'globals' not in text(plain)
    assert fake.requests[0].args == ['mem', {'examples': False, 'globals': False}]
    assert '"twice"' in text(globals_)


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

def cli(fake, *argv):
    return cli_main([argv[0], '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', *argv[1:]])


def test_cli_has_only_mcp_and_tool(capsys):
    for gone in ('console', 'run', 'describe', 'status', 'disasm', 'verb', 'mod', 'ida-workspace', 'sdk-dump',
                 'capture'):
        with pytest.raises(SystemExit) as stopped:
            cli_main([gone])
        assert stopped.value.code == 2, gone
        assert "invalid choice" in error_of(capsys.readouterr().out)['message']


def test_cli_prints_text_the_console_code_page_cannot_hold(fake, monkeypatch):
    # Game text holds emoji; a pipe on a cp1252 console would raise UnicodeEncodeError mid-print.
    import io
    import sys
    out = io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='strict')
    monkeypatch.setattr(sys, 'stdout', out)

    async def echo(request, conn):
        return request.args
    fake.on(None, echo)
    assert cli(fake, 'tool', 'lua_read', 'chunk=return ...', 'args=["Gol 😀 é"]') == 0
    out.flush()
    assert json.loads(out.buffer.getvalue().decode('utf-8')) == ['Gol 😀 é']


def test_cli_without_an_agent_exits_1(capsys):
    assert cli_main(['tool', 'lua_read', 'chunk=return 1', '--prefix', 'rltest-nobody', '--log', '']) == 1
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
        cli_main(['tool', '--no-such-flag'])
    assert stopped.value.code == 2
    out = capsys.readouterr()
    assert error_of(out.out)['kind'] == 'usage' and 'no-such-flag' in error_of(out.out)['message'] and not out.err


def test_cli_tool_reaches_every_mcp_tool_through_one_path(fake, tmp_path, capsys):
    async def echo(request, conn):
        return request.args
    fake.on('return ...', echo)
    # --json and pairs together; a text-only key keeps its text (a number stays text for a string schema).
    assert cli(fake, 'tool', 'lua_read', '--json', '{"args": [3]}', 'chunk=return ...') == 0
    assert json.loads(capsys.readouterr().out) == [3]
    assert cli(fake, 'tool', 'lua_read', 'chunk=12') == 0
    capsys.readouterr()
    assert fake.requests[-1].body['chunk'] == '12'
    script = tmp_path / 'echo.lua'
    script.write_text('return ...\n', encoding='utf-8')
    fake.on('return ...\n', echo)
    assert cli(fake, 'tool', 'lua_read', f'file={script}', 'args=["0x20", "name"]') == 0
    assert capsys.readouterr().out.strip() == '[32,"name"]'
    assert fake.requests[-1].body['files'][-1]['text'] == 'return ...\n'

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
    assert cli(fake, 'tool', 'lua_read', 'chunk=x', 'max_rows=-1') == 1
    assert 'max_rows must be at least' in error_of(capsys.readouterr().out)['message']
    assert cli(fake, 'tool', 'no_such_tool') == 2
    assert error_of(capsys.readouterr().out)['kind'] == 'usage'
    assert cli(fake, 'tool', 'lua_read', 'oops') == 2
    assert 'key=value' in error_of(capsys.readouterr().out)['message']
    assert cli(fake, 'tool', '--list') == 0
    listed = {tool['name']: tool for tool in json.loads(capsys.readouterr().out)['tools']}
    assert {'lua_read', 'lua_write', 'bytecode', 'disasm', 'mod_start', 'mod_stop', 'mod_list', 'targets'} <= set(listed)
    assert listed['bytecode']['read_only'] and not listed['lua_write']['read_only']
    assert 'object' in listed['bytecode']['input_schema']['properties']
