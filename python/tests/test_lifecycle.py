"""The server never spins and never outlives its client: the event loop's self-pipe, idle CPU with no agent,
an agent that vanishes and a dropped connection, stdin's end and the parent's exit; it serves both MCP protocol
eras and refuses a broken project at start."""
import asyncio
import ctypes
import os
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

from reagentlive import runtime
from stdio_server import Server, env

IDLE_SECONDS = 2.0
IDLE_CPU = 0.2      # CPU seconds a server may use over IDLE_SECONDS idle; a spin uses about IDLE_SECONDS


def close_peer(loop, how: str):
    if how == 'eof':
        loop._csock.shutdown(socket.SHUT_WR)
    else:   # a reset: the read fails instead of ending
        loop._csock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('hh', 1, 0))
        loop._csock.close()


@pytest.mark.parametrize('how', ['eof', 'reset'])
def test_self_pipe_peer_closed_is_rebuilt(how):
    async def main():
        loop = asyncio.get_running_loop()
        await asyncio.sleep(0.05)
        close_peer(loop, how)
        for _ in range(200):
            if loop.self_pipe_rebuilds:
                break
            await asyncio.sleep(0.01)
        started = time.process_time()
        await asyncio.sleep(1.0)
        spent = time.process_time() - started
        woken = loop.create_future()
        threading.Timer(0.1, loop.call_soon_threadsafe, (woken.set_result, True)).start()
        await asyncio.wait_for(woken, 2.0)   # a thread's wakeup still reaches the loop
        return loop.self_pipe_rebuilds, spent

    rebuilds, spent = runtime.run(main())
    assert rebuilds == 1
    assert spent < 0.3


def test_self_pipe_closed_again_at_once_waits_between_rebuilds():
    async def main():
        loop = asyncio.get_running_loop()
        await asyncio.sleep(0.05)
        close_peer(loop, 'eof')
        while not loop.self_pipe_rebuilds:
            await asyncio.sleep(0.01)
        close_peer(loop, 'eof')   # the new pair dies at once too
        started = time.process_time()
        await asyncio.sleep(1.5)
        return loop.self_pipe_rebuilds, time.process_time() - started

    rebuilds, spent = runtime.run(main())
    assert rebuilds == 2
    assert spent < 0.3


@pytest.fixture
def server_of():
    started = []

    def start(*args, **options):
        server = Server(*args, **options)
        started.append(server)
        server.initialize()
        return server
    yield start
    for server in started:
        server.kill()


def test_idle_without_agent(server_of):
    server = server_of('--prefix', 'rltest-nobody')
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU
    ok, text = server.call('lua_read', {'chunk': 'return 1'})
    assert not ok and '"agent"' in text
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU


def test_idle_after_agent_vanishes(server_of):
    from fake_agent import FakeAgent
    fake = FakeAgent()
    try:
        server = server_of('--prefix', fake.prefix)
        assert server.call('lua_read', {'chunk': 'return ...', 'args': [1], 'session': 's'})[0]
        assert server.cpu_over(IDLE_SECONDS / 2) < IDLE_CPU
    finally:
        fake.close()
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU
    ok, text = server.call('lua_read', {'chunk': 'return 1', 'session': 's'})
    assert not ok and '"agent"' in text
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU


def test_idle_after_connection_drops(server_of, fake):
    server = server_of('--prefix', fake.prefix)
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [1], 'session': 's'})[0]
    fake.drop_all()
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [2], 'session': 's'})[0]
    assert server.cpu_over(IDLE_SECONDS) < IDLE_CPU


def test_exits_when_stdin_ends(server_of, fake):
    server = server_of('--prefix', fake.prefix)
    assert server.call('lua_read', {'chunk': 'return ...', 'args': [1], 'session': 's'})[0]
    server.process.stdin.close()
    assert server.exited_within(5.0), ''.join(server.stderr)


def test_an_envelope_client_is_served(server_of, fake):
    """The 2026-07-28 era: no handshake, the envelope on every request."""
    server = server_of('--prefix', fake.prefix, envelope=True)
    assert 'lua_read' in server.tools()
    assert server.value('lua_read', {'chunk': 'return ...', 'args': [1]}) == (True, '[1]')


def test_a_broken_project_at_start_stops_the_server(tmp_path):
    (tmp_path / 'reagentlive.json').write_text('{"names": 1}', encoding='utf-8')
    server = Server('--prefix', 'rltest-nobody', '--project', str(tmp_path))
    try:
        assert server.exited_within(20.0) and server.process.returncode == 2
    finally:
        server.kill()


_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_k32.OpenProcess.restype = ctypes.c_void_p
_k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]

LAUNCHER = ('import subprocess, sys, time\n'
            'child = subprocess.Popen(sys.argv[1:], stdin=sys.stdin, stdout=subprocess.DEVNULL, '
            'stderr=subprocess.DEVNULL)\n'
            'print(child.pid, flush=True)\n'
            'time.sleep(600)\n')


def test_exits_when_parent_dies_with_stdin_open(tmp_path):
    """The parent dies while another process (this test) still holds stdin's write end, so stdin never ends."""
    from stdio_server import command
    read, write = os.pipe()
    pid = None
    launcher = subprocess.Popen([sys.executable, '-c', LAUNCHER, *command('--prefix', 'rltest-nobody')],
                                stdin=read, stdout=subprocess.PIPE, env=env())
    os.close(read)
    handle = None
    try:
        pid = int(launcher.stdout.readline())
        handle = _k32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        assert handle
        assert _k32.WaitForSingleObject(handle, 1500) == 0x102   # serving: still running
        launcher.kill()
        launcher.wait(10)
        assert _k32.WaitForSingleObject(handle, 5000) == 0, 'the server outlived its parent'
    finally:
        if handle:
            if _k32.WaitForSingleObject(handle, 0) == 0x102:
                os.kill(pid, 9)
            _k32.CloseHandle(handle)
        os.close(write)
        if launcher.poll() is None:
            launcher.kill()
