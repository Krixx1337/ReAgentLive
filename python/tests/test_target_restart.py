"""A target process that exits and a new one with the agent: the first call after the loss says so at once,
and the next call after the new one appears reconnects, with no client restart."""
import json
import pathlib
import subprocess
import sys
import time
import uuid

import pytest

from reagentlive import runtime
from reagentlive.client.client import Client
from stdio_server import Server, env

HERE = pathlib.Path(__file__).resolve().parent


def target(prefix: str) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, str(HERE / 'agent_process.py'), prefix], stdout=subprocess.PIPE,
                               env=env(PYTHONPATH=f'{HERE}{";"}{env()["PYTHONPATH"]}'))
    assert int(process.stdout.readline()) == process.pid
    return process


@pytest.fixture
def prefix():
    return f'rltest-{uuid.uuid4().hex[:10]}'


@pytest.fixture
def targets():
    started = []
    yield lambda prefix: started.append(target(prefix)) or started[-1]
    for process in started:
        process.kill()
        process.wait(10)


def test_client_reconnects_to_the_next_target(prefix, targets):
    async def body():
        async with Client(prefix) as client:
            first = targets(prefix)
            ok = await client.run(chunk='return ...', args=[1], session='s')
            assert ok.ok
            first.kill()
            first.wait(10)
            started = time.monotonic()
            lost = await client.run(chunk='return ...', args=[2], session='s')
            assert time.monotonic() - started < 3.0
            assert lost.error_kind == 'agent'
            assert f'process {first.pid} exited' in lost.envelope['error']['message']
            second = targets(prefix)
            back = await client.run(chunk='return ...', args=[3], session='s')
            assert back.ok and back.envelope['value'] == [3]
            assert any(f'process {second.pid}' in notice and f'{first.pid}' in notice for notice in back.notices)
            assert any('session s is new' in notice and 'exited' in notice for notice in back.notices)
            again = await client.run(chunk='return ...', args=[4], session='s')
            assert again.ok and again.notices == []
    runtime.run(body())


def test_mcp_server_reconnects_to_the_next_target(prefix, targets):
    server = Server('--prefix', prefix)
    try:
        server.initialize()
        first = targets(prefix)
        assert server.call('lua_read', {'chunk': 'return ...', 'args': [1]})[0]
        first.kill()
        first.wait(10)
        started = time.monotonic()
        ok, text = server.call('lua_read', {'chunk': 'return ...', 'args': [2]})
        assert time.monotonic() - started < 3.0
        assert not ok and f'process {first.pid} exited' in json.loads(text)['error']['message']
        second = targets(prefix)
        ok, text = server.call('lua_read', {'chunk': 'return ...', 'args': [3]})
        assert ok and f'process {second.pid}' in text
        assert server.value('lua_read', {'chunk': 'return ...', 'args': [4]}) == (True, '[4]')
    finally:
        server.kill()
