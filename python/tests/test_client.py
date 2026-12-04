"""The client against the fake agent: the status section, what a call sends, timeouts and cancel, stalls,
takeover and broken connections. What the agent itself does with the wire is tested against a real one
(tests/native_python/test_real_agent_wire.py).

The rule every test here keeps: a call always ends, with a clear error kind."""
import asyncio
import os
import time

import pytest

from fake_agent import NO_ANSWER, Error, wait_until
from reagentlive.client import Client, StatusError, StatusView
from reagentlive.client import status as status_module
from reagentlive.client.client import library_sources


def run(coro):
    return asyncio.run(coro)


def client_for(fake, **options):
    options.setdefault('stall', 5.0)
    return Client(fake.prefix, fake.pid, **options)


async def one(fake, **call):
    async with client_for(fake) as client:
        return await client.run(**call)


# The status section

def test_the_header_reads_one_generation_and_the_ticks_move(fake):
    view = StatusView(fake.prefix, fake.pid)
    try:
        header = view.header()
        assert header.generation == 1 and header.agent_id == 100 and header.protocol_major == 2
        assert header.endpoint == f'{fake.prefix}-{fake.pid}-1'
        assert header.build == 'fake-build' and header.registry_hash == 0x1234_5678_9ABC_DEF0
        assert view.images() == [(0x180000000, 0x200000)]
        first = view.tick()
        assert wait_until(lambda: view.tick() > first) and view.ticks().kind == 'engine'
        assert view.process_alive()
        fake.section[0:4] = b'\0\0\0\0'   # a takeover writing: no header, never a torn one
        assert view.header() is None
    finally:
        view.close()


def test_the_agent_is_found_by_prefix_alone(fake):
    view = status_module.find(fake.prefix)
    try:
        assert view.pid == os.getpid()
    finally:
        view.close()
    with pytest.raises(StatusError, match=r"no agent found: .*injected, which is the user's step"):
        status_module.find('rltest-nobody')
    with pytest.raises(StatusError, match='no agent in process'):
        StatusView('rltest-nobody', os.getpid())


def test_no_agent_fails_at_once_with_agent():
    async def go():
        async with Client('rltest-nobody', None) as client:
            return await client.run(chunk='return 1')
    started = time.monotonic()
    outcome = run(go())
    assert outcome.error_kind == 'agent' and 'no agent found' in outcome.envelope['error']['message']
    assert time.monotonic() - started < 3


def test_another_protocol_major_is_refused(fake):
    fake.set_major(3)
    outcome = run(one(fake, chunk='return 1'))
    assert outcome.error_kind == 'agent' and 'protocol major 3' in outcome.envelope['error']['message']


# Calls

def test_a_call_sends_the_run_request_and_returns_the_envelope(fake, tmp_path):
    lib = tmp_path / 'lib.lua'
    lib.write_text('-- a helper\nfunction twice(x) return 2 * x end\n', encoding='utf-8')
    outcome = run(one(fake, chunk='return twice(...)', file=str(lib), args=['0x7ff600001000', 5, 'name'],
                      session='s1', mutating=False, max_rows=7))
    assert outcome.ok, outcome.envelope
    assert outcome.envelope['value'] == ['0x7ff600001000', 5, 'name']   # the client sends args as given
    body = fake.requests[-1].body
    assert body['chunk'] == 'return twice(...)' and body['session'] == 's1'
    assert 'deadline' not in body and body['max_rows'] == 7 and 'mutating' not in body
    library = library_sources()
    assert [f['name'] for f in body['files'][:len(library)]] == [source.name for source in library]
    assert body['files'][len(library):] == [{'name': outcome.sources[0].name, 'text': lib.read_text(encoding='utf-8')}]
    assert outcome.sources[0].name.endswith('lib.lua') and len(outcome.sources[0].hash) == 16
    assert outcome.request_id == fake.requests[-1].id and outcome.generation == 1 and outcome.bytes > 0


def test_the_library_goes_once_per_named_session_and_again_when_it_changes(fake, tmp_path):
    root = tmp_path / 'lib'
    (root / 'mod').mkdir(parents=True)
    (root / 'base.lua').write_text('base = 1', encoding='utf-8')
    (root / 'mod' / 'part.lua').write_text('part = 2', encoding='utf-8')

    async def go():
        async with Client(fake.prefix, fake.pid, library=str(root)) as client:
            names = []
            for session in ('s', 's', None, None):
                await client.run(chunk='return 1', session=session)
                names.append([f['name'] for f in fake.requests[-1].body.get('files', [])])
            (root / 'mod' / 'part.lua').write_text('part = 3', encoding='utf-8')
            await client.run(chunk='return 1', session='s')
            names.append([f['name'] for f in fake.requests[-1].body.get('files', [])])
            return names
    names = run(go())
    library = ['lib/base.lua', 'lib/mod/part.lua']
    assert names == [library, [], library, library, library]


def test_a_missing_file_fails_before_sending(fake, tmp_path):
    outcome = run(one(fake, file=str(tmp_path / 'nope.lua')))
    assert outcome.error_kind == 'compile' and 'nope.lua' in outcome.envelope['error']['message']
    assert not fake.requests


def test_an_oversized_request_is_refused_with_limit(fake):
    outcome = run(one(fake, chunk='x' * (9 << 20)))
    assert outcome.error_kind == 'limit' and not fake.requests





def test_request_ids_keep_growing_across_reconnects(fake):
    async def go():
        async with client_for(fake) as client:
            first = await client.run(chunk='return 1')
            fake.drop_all()
            await asyncio.sleep(0.1)
            second = await client.run(chunk='return 1')
            return first, second
    first, second = run(go())
    assert second.ok and second.request_id == first.request_id + 1


# Timeouts and cancel

def test_a_timeout_sends_cancel_and_fails_with_limit(fake):
    async def hang(request, conn):
        await request.cancelled.wait()
        return Error('limit', 'cancelled')
    fake.on('hang', hang)

    async def go():
        async with client_for(fake) as client:
            started = time.monotonic()
            timed = await client.run(chunk='hang', session='s', timeout=0.4)
            return timed, time.monotonic() - started
    timed, took = run(go())
    assert timed.error_kind == 'limit' and 'cancelled (cancelled)' in timed.envelope['error'][
        'message']
    assert 0.35 < took < 1.5
    assert fake.cancels == [timed.request_id]


def test_a_cancel_the_agent_never_answers_still_ends_the_call(fake):
    async def deaf(request, conn):
        await asyncio.sleep(60)
    fake.on('deaf', deaf, cancellable=False)

    async def go():
        async with client_for(fake, cancel_grace=0.3) as client:
            started = time.monotonic()
            outcome = await client.run(chunk='deaf', timeout=0.3)
            return outcome, time.monotonic() - started
    outcome, took = run(go())
    assert outcome.error_kind == 'limit' and 'did not answer it' in outcome.envelope['error']['message']
    assert took < 1.5


def test_a_result_that_lands_inside_the_grace_is_kept(fake):
    async def late(request, conn):
        await request.cancelled.wait()
        return 'done anyway'
    fake.on('late', late, cancellable=False)
    outcome = run(one(fake, chunk='late', timeout=0.2))
    assert outcome.ok and outcome.envelope['value'] == 'done anyway'


# Stalls

def test_a_frozen_tick_counter_fails_a_waiting_call_with_agent(fake):
    async def hang(request, conn):
        await request.cancelled.wait()
        return NO_ANSWER
    fake.on('hang', hang)

    async def go():
        async with client_for(fake, stall=0.5, poll=0.05) as client:
            await asyncio.sleep(0.05)   # a tick or more first
            fake.frozen = True
            started = time.monotonic()
            outcome = await client.run(chunk='hang', timeout=10)
            return outcome, time.monotonic() - started
    outcome, took = run(go())
    message = outcome.envelope['error']['message']
    assert outcome.error_kind == 'agent' and message.startswith('stalled: no tick for 0.5 s') and 'engine' in message
    assert 0.45 < took < 2
    assert wait_until(lambda: fake.cancels == [outcome.request_id])


def test_a_long_call_on_a_ticking_agent_is_not_a_stall(fake):
    async def long(request, conn):
        await asyncio.sleep(1.0)
        return 'finished'
    fake.on('long', long)

    async def go():
        async with client_for(fake, stall=0.3, poll=0.05) as client:
            return await client.run(chunk='long', timeout=5)
    assert run(go()).envelope['value'] == 'finished'


# Takeover and broken connections

def test_a_takeover_fails_the_call_in_flight_and_the_next_call_reconnects(fake):
    async def hang(request, conn):
        await request.cancelled.wait()
        return NO_ANSWER
    fake.on('hang', hang)

    async def go():
        async with client_for(fake) as client:
            await client.run(chunk='return 1', session='keep')
            waiting = asyncio.ensure_future(client.run(chunk='hang', session='other'))
            await asyncio.sleep(0.2)
            await asyncio.to_thread(fake.takeover, 0.3)
            lost = await waiting
            again = await client.run(chunk='return 2', args=[2], session='keep')
            return lost, again
    lost, again = run(go())
    assert lost.error_kind == 'agent'
    assert 'replaced (generation 1 to 2)' in lost.envelope['error']['message'] or 'takeover' in lost.envelope['error'][
        'message']
    assert again.ok and again.generation == 2 and again.envelope['value'] == [2]
    assert again.notices and 'session keep is new' in again.notices[0]


def test_a_new_generation_is_used_even_when_the_old_pipe_lingers(fake):
    async def go():
        async with client_for(fake) as client:
            first = await client.run(chunk='return 1')
            await asyncio.to_thread(fake.takeover)
            second = await client.run(chunk='return 1')
            return first, second
    first, second = run(go())
    assert first.generation == 1 and second.ok and second.generation == 2


def test_an_agent_that_never_listens_fails_within_the_connect_wait(fake):
    fake.takeover(listen=False)
    started = time.monotonic()

    async def go():
        async with client_for(fake, connect_wait=0.5) as client:
            return await client.run(chunk='return 1')
    outcome = run(go())
    assert outcome.error_kind == 'agent' and 'not listening' in outcome.envelope['error']['message']
    assert time.monotonic() - started < 2


def test_a_malformed_frame_fails_the_calls_and_the_next_call_reconnects(fake):
    async def garbage(request, conn):
        conn.transport.write(b'\x05\0\0\0\x03\0\x01\0' + request.id.to_bytes(4, 'little') + b'\0' * 9)
        return NO_ANSWER
    fake.on('garbage', garbage)

    async def go():
        async with client_for(fake) as client:
            bad = await client.run(chunk='garbage')
            good = await client.run(chunk='return 1', args=[3])
            return bad, good
    bad, good = run(go())
    assert bad.error_kind == 'agent' and 'malformed frame' in bad.envelope['error']['message']
    assert good.ok and good.envelope['value'] == [3]


def test_a_dropped_connection_ends_the_call_with_agent(fake):
    async def drop(request, conn):
        conn.transport.abort()
        return NO_ANSWER
    fake.on('drop', drop)
    started = time.monotonic()
    outcome = run(one(fake, chunk='drop', timeout=20))
    assert outcome.error_kind == 'agent' and 'closed the connection' in outcome.envelope['error']['message']
    assert time.monotonic() - started < 3




