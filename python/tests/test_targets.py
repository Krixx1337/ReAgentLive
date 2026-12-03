"""One server over every live agent (verbs/targets.py): a call's target resolved among the live agents, the pool
of clients (a re-inject reconnects, an exited process is dropped), the targets tool over several agents, the
answer naming its target, and a project's names gated to the games its config names."""
import asyncio
import json
import os
import pathlib
import subprocess
import sys
import uuid

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from fake_agent import FakeAgent
from reagentlive import runtime, scripts
from reagentlive.cli import main as cli_main
from reagentlive.client import Client, status
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.mcp.server import tool_list
from reagentlive.verbs import Tools
from reagentlive.verbs.project import load
from reagentlive.verbs.targets import Agent, Pool, TargetError, exe_stem, live, resolve
from stdio_server import env

HERE = pathlib.Path(__file__).resolve().parent
GAME = Agent('pfx', 10, 'Game')
OTHER = Agent('pfx', 20, 'Other')
TWIN = Agent('other-dll', 10, 'Game')   # a second DLL in the same process


def test_no_target_means_the_one_live_agent():
    assert resolve(None, [GAME]) is GAME
    with pytest.raises(TargetError, match='no agent: inject the DLL'):
        resolve(None, [])
    with pytest.raises(TargetError, match='2 agents are live') as raised:
        resolve(None, [GAME, OTHER])
    assert 'pfx:10' in str(raised.value) and 'pfx:20' in str(raised.value) and 'Other' in str(raised.value)


def test_a_target_is_a_name_a_pid_or_prefix_pid():
    agents = [GAME, OTHER]
    assert resolve('game', agents) is GAME and resolve('OTHER.exe', agents) is OTHER
    assert resolve(20, agents) is OTHER and resolve('20', agents) is OTHER
    assert resolve('pfx:10', agents) is GAME
    with pytest.raises(TargetError, match='no live agent has name Nope') as raised:
        resolve('Nope', agents)
    assert 'Game pid 10' in str(raised.value)
    with pytest.raises(TargetError, match='no live agent has pid 30'):
        resolve(30, agents)
    with pytest.raises(TargetError, match='target is a name'):
        resolve(True, agents)


def test_a_name_or_pid_two_agents_share_lists_prefix_pid_choices():
    agents = [GAME, TWIN, OTHER]
    for ambiguous in ('Game', 10):
        with pytest.raises(TargetError, match='names 2 agents') as raised:
            resolve(ambiguous, agents)
        assert '"pfx:10"' in str(raised.value) and '"other-dll:10"' in str(raised.value)
    assert resolve('other-dll:10', agents) is TWIN


def test_an_unreadable_exe_name_falls_back_to_the_prefix():
    nameless = Agent('mydll', 5, None)
    assert resolve('mydll', [nameless, OTHER]) is nameless


@pytest.fixture
def fakes():
    started = []

    def start(**options):
        started.append(FakeAgent(**options))
        return started[-1]
    yield start
    for agent in started:
        agent.close()


def answering(fake, value, chunk=None):
    """The fake answers `value` to this chunk (None: a call of files alone)."""
    async def handler(request, conn):
        return value
    fake.on(chunk, handler)


def pool_over(*agents, **options) -> Pool:
    """A pool that sees these fake agents alone (the machine may run others)."""
    prefixes = {agent.prefix for agent in agents}

    def make(prefix, pid):
        return Tools(Client(prefix, pid, stall=5.0), CallLog('', client='mcp'))
    return Pool(make, find=lambda: [agent for agent in live() if agent.prefix in prefixes], named=True, **options)


def serve(pool: Pool, body, **options):
    async def go():
        try:
            async with McpClient(build(pool, **options)) as mcp:
                return await body(mcp)
        finally:
            await pool.close()
    return asyncio.run(go())


def me() -> str:
    return exe_stem(status.process_name(os.getpid()))


def test_live_lists_the_fake_with_its_exe_name(fakes):
    fake = fakes()
    assert live(fake.prefix) == [Agent(fake.prefix, fake.pid, me())]


def test_discovery_needs_no_board_and_skips_other_sections(fakes):
    import mmap
    fake = fakes(board=False, prefix=f'rl-test-{uuid.uuid4().hex[:8]}')   # a prefix with dashes
    assert live(fake.prefix) == [Agent(fake.prefix, fake.pid, me())]
    assert (fake.prefix, fake.pid) in status.agents()
    # Another app's section that matches the name pattern holds no status header: not an agent.
    other = f'rl-other-{uuid.uuid4().hex[:8]}'
    stranger = mmap.mmap(-1, 4096, tagname=f'Local\\{other}-{os.getpid()}')
    try:
        assert live(other) == [] and all(prefix != other for prefix, _ in status.agents())
    finally:
        stranger.close()
    # One whose pages are only reserved (SEC_RESERVE) is never read: reading it would fault this process.
    import ctypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileMappingW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                       ctypes.c_uint32, ctypes.c_wchar_p]
    k32.CreateFileMappingW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    reserved = k32.CreateFileMappingW(ctypes.c_void_p(-1), None, 0x04 | 0x4000000, 0, 1 << 20,   # PAGE_READWRITE, SEC_RESERVE
                                      f'Local\\{other}-{os.getpid()}')
    assert reserved
    try:
        assert live(other) == []
    finally:
        k32.CloseHandle(reserved)

    async def body(mcp):
        return await mcp.call_tool('targets', {})
    [row] = json.loads(serve(pool_over(fake), body).content[0].text)['targets']
    assert row['state'] == 'live' and row['prefix'] == fake.prefix and row['uptime_s'] >= 0


def test_one_agent_answers_with_its_target_named_first(fakes):
    fake = fakes()

    async def body(mcp):
        return (await mcp.call_tool('lua_read', {'chunk': 'return ...', 'args': [7]}),
                await mcp.call_tool('lua_read', {'chunk': 'return ...', 'args': [8], 'target': fake.pid}))
    first, second = serve(pool_over(fake), body)
    label = f'{me()} ({fake.prefix}:{fake.pid})'
    assert first.content[0].text == json.dumps({'target': label, 'result': [7]}, separators=(',', ':'))
    assert list(json.loads(second.content[0].text)) == ['target', 'result']


def test_several_agents_need_a_target_and_never_get_a_guess(fakes):
    one, two = fakes(), fakes()   # two DLLs in one process: same pid, same exe name
    for fake in (one, two):
        answering(fake, fake.prefix, 'return 1')

    async def body(mcp):
        bare = await mcp.call_tool('lua_read', {'chunk': 'return 1'})
        by_name = await mcp.call_tool('lua_read', {'chunk': 'return 1', 'target': me()})
        exact = await mcp.call_tool('lua_read', {'chunk': 'return 1', 'target': f'{two.prefix}:{two.pid}'})
        return bare, by_name, exact
    bare, by_name, exact = serve(pool_over(one, two), body)
    assert bare.is_error and error_of(bare.content[0].text)['kind'] == 'agent'
    assert '2 agents are live' in error_of(bare.content[0].text)['message']
    assert by_name.is_error and 'names 2 agents' in error_of(by_name.content[0].text)['message']
    assert not one.requests and len(two.requests) == 1
    assert result_of(exact.content[0].text) == two.prefix


def test_targets_reads_every_agent_and_asks_a_live_one_for_its_modules(fakes):
    one, two = fakes(), fakes()
    from reagentlive.verbs import MODULES_CHUNK
    answering(one, {'modules': [{'name': 'ue', 'state': 'ready'}], 'mods': 2}, MODULES_CHUNK)

    async def body(mcp):
        return await mcp.call_tool('targets', {})
    targets = serve(pool_over(one, two), body)
    rows = json.loads(targets.content[0].text)['targets']
    assert sorted(row['prefix'] for row in rows) == sorted([one.prefix, two.prefix])
    assert all(row['pid'] == os.getpid() and row['name'] == me() and row['state'] == 'live' and 'armed' in row
               and 'uptime_s' in row and 'generation' in row for row in rows)
    mine = next(row for row in rows if row['prefix'] == one.prefix)
    assert mine['modules'] == [{'name': 'ue', 'state': 'ready'}] and mine['mods'] == 2 and 'names' not in mine
    assert [request.chunk for request in one.requests] == [MODULES_CHUNK]


def test_targets_asks_busy_agents_at_once_and_keeps_their_rows(fakes):
    import time
    from reagentlive.verbs import MODULES_CHUNK
    from reagentlive.verbs.targets import TARGETS_TIMEOUT
    one, two = fakes(), fakes()

    async def busy(request, conn):
        await asyncio.sleep(10)
    for fake in (one, two):
        fake.on(MODULES_CHUNK, busy, cancellable=False)   # not even a cancel answers
    pool = pool_over(one, two)

    async def go():
        try:
            started = time.monotonic()
            rows = await pool.targets()
            return rows, time.monotonic() - started
        finally:
            await pool.close()
    rows, took = asyncio.run(go())
    assert took < TARGETS_TIMEOUT + 1.0, took   # one timeout, not the sum of two
    assert sorted(row['prefix'] for row in rows) == sorted([one.prefix, two.prefix])
    for row in rows:
        assert row['state'] == 'live' and row['forced'] is False
        assert 'busy' in row['modules']['unknown']


def test_targets_does_not_ask_an_agent_whose_tick_is_stale(fakes):
    import time
    from reagentlive.verbs import MODULES_CHUNK
    fake = fakes()
    answering(fake, {'modules': [], 'mods': 0}, MODULES_CHUNK)
    fake.frozen = True
    time.sleep(1.8)
    pool = pool_over(fake)

    async def go():
        try:
            return await pool.targets()
        finally:
            await pool.close()
    [row] = asyncio.run(go())
    assert 'not asked' in row['modules']['unknown'] and not fake.requests


def test_targets_with_none_live_says_inject(fakes):
    async def body(mcp):
        return await mcp.call_tool('targets', {})
    pool = Pool(lambda prefix, pid: None, find=lambda: [])
    targets = serve(pool, body)
    assert json.loads(targets.content[0].text) == {'note': 'no agent: inject the DLL into the target (the user\'s '
                                                            'step: ask them), or it is still starting: call again',
                                                   'targets': []}


def test_every_target_facing_tool_takes_target_and_targets_takes_none():
    for tool in tool_list(False):
        properties = tool.input_schema['properties']
        assert ('target' in properties) == (tool.name != 'targets'), tool.name


def test_a_reinject_reconnects_the_pooled_client(fakes):
    fake = fakes()
    pool = pool_over(fake)

    async def body():
        tools = await pool.resolve()
        first = await tools.lua('lua_read', chunk='return ...', args=[1])
        fake.takeover()
        again = await pool.resolve()
        second = await tools.lua('lua_read', chunk='return ...', args=[2])
        await pool.close()
        return tools, again, first, second
    tools, again, first, second = asyncio.run(body())
    assert again is tools and first.ok and second.ok
    assert first.record['generation'] != second.record['generation']


def agent_process(prefix: str) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, str(HERE / 'agent_process.py'), prefix], stdout=subprocess.PIPE,
                               env=env(PYTHONPATH=f'{HERE};{env()["PYTHONPATH"]}'))
    assert int(process.stdout.readline()) == process.pid
    return process


def test_an_exited_process_is_dropped_and_the_next_one_is_told_so():
    prefix = f'rltest-{uuid.uuid4().hex[:10]}'
    started = []

    async def body():
        pool = Pool(lambda p, n: Tools(Client(p, n, stall=5.0)), prefix=prefix)
        try:
            first = agent_process(prefix)
            started.append(first)
            tools = await pool.resolve()
            assert (await tools.lua('lua_read', chunk='return 1', session='s')).ok
            first.kill()
            first.wait(10)
            with pytest.raises(TargetError, match=f'process {first.pid} exited'):
                await pool.resolve()
            assert not pool.pooled
            second = agent_process(prefix)
            started.append(second)
            fresh = await pool.resolve()
            assert fresh is not tools and fresh.client.pid == second.pid
            outcome = await fresh.client.run(chunk='return 1', session='s')
            assert outcome.ok
            assert any(f'process {second.pid}' in notice and f'{first.pid}' in notice for notice in outcome.notices)
            assert any('session s is new' in notice and 'exited' in notice for notice in outcome.notices)
        finally:
            await pool.close()
    try:
        runtime.run(body())
    finally:
        for process in started:
            process.kill()
            process.wait(10)


def project_of(tmp_path, monkeypatch, targets: list | None):
    monkeypatch.setattr(scripts, '_ADDED', [])
    (tmp_path / 'lua').mkdir(exist_ok=True)
    (tmp_path / 'lua' / 'where.lua').write_text('return "here"\n', encoding='utf-8')
    section = {'enabled': True, **({'targets': targets} if targets is not None else {})}
    (tmp_path / 'reagentlive.json').write_text(json.dumps({'names': section}), encoding='utf-8')
    return load(str(tmp_path))


def test_a_projects_names_serve_only_the_games_its_config_names(tmp_path, monkeypatch):
    elsewhere = project_of(tmp_path, monkeypatch, ['SomeGame'])
    assert elsewhere.names.targets == ('somegame',) and not elsewhere.serves(Agent('p', 1, me()))
    mine = project_of(tmp_path, monkeypatch, [f'{me().upper()}.exe'])
    assert mine.serves(Agent('p', 1, me()))
    anywhere = project_of(tmp_path, monkeypatch, None)
    assert anywhere.names.targets == () and anywhere.serves(None)
    assert any(row['file'].endswith('where.lua') for row in scripts.index('where'))


def test_the_project_names_apply_only_where_it_serves(fakes, monkeypatch):
    fake = fakes()
    named, published = [], []

    class Names:
        def publish(self, exe):
            published.append(exe)
    monkeypatch.setattr(Tools, 'use_names', lambda self, host: named.append(host))
    pool = pool_over(fake)
    pool.names, pool.serves = Names(), lambda agent: False

    async def body():
        await pool.resolve()
        await pool.close()
        pool.serves = lambda agent: True
        await pool.resolve()
        await pool.close()
    asyncio.run(body())
    assert named == [pool.names] and published == [me()]   # its names file, for the game's next agent


def test_targets_counts_the_agents_names_and_its_names_file(fakes, tmp_path):
    from reagentlive import names
    from reagentlive.verbs import MODULES_CHUNK
    fake = fakes()
    answering(fake, {'modules': [], 'mods': 0, 'names': 3}, MODULES_CHUNK)   # loaded an older file
    path = pathlib.Path(names.names_file(me()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('_a\tA\n_b\tB\n', encoding='utf-8')
    pool = pool_over(fake)

    async def go():
        try:
            return await pool.targets()
        finally:
            await pool.close()
    [row] = asyncio.run(go())
    assert row['names'] == {'agent_rows': 3, 'file_rows': 2}


def test_a_read_only_server_takes_target_and_still_serves_no_lua_write(fakes):
    fake = fakes()

    async def body(mcp):
        listed = {tool.name for tool in (await mcp.list_tools()).tools}
        return (listed, await mcp.call_tool('lua_write', {'chunk': 'return 1', 'target': fake.pid}),
                await mcp.call_tool('lua_read', {'chunk': 'return ...', 'args': [3], 'target': fake.pid}))
    listed, write, read = serve(pool_over(fake), body, read_only=True)
    assert 'lua_write' not in listed and 'targets' in listed
    assert write.is_error and 'read-only' in write.content[0].text
    assert not read.is_error and result_of(read.content[0].text) == [3]
    assert all('mutating' not in request.body for request in fake.requests)


def test_the_cli_takes_target_and_refuses_it_on_mcp(fakes, capsys):
    one, two = fakes(), fakes()
    answering(one, 'one', 'return 1')
    base = ['tool', 'lua_read', 'chunk=return 1', '--prefix', one.prefix, '--log', '']
    assert cli_main(base + ['--target', str(one.pid)]) == 0
    assert json.loads(capsys.readouterr().out) == 'one'   # a CLI answer names no target
    assert cli_main(['tool', 'lua_read', 'chunk=return 1', '--log', '', '--target', 'nobody-at-all']) == 1
    assert 'no live agent has name nobody-at-all' in capsys.readouterr().out
    assert cli_main(['tool', 'lua_read', 'chunk=return 1', '--prefix', one.prefix, '--target', f'{one.prefix}:{one.pid}',
                     '--log', '']) == 0
    assert json.loads(capsys.readouterr().out) == 'one'
    assert not two.requests
    assert cli_main(['mcp', '--target', 'x']) == 2
    assert '--target is per call' in capsys.readouterr().out
