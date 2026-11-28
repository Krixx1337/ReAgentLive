"""The client's bounds against the fake agent: cancelled tasks, stalls that meet
timeouts, a large send beside a short call, the runs-in-flight cap, local
argument checks, and a status section that stops making sense under a call."""
import asyncio
import struct

import pytest

from fake_agent import wait_until
from reagentlive.client import Client
from reagentlive.client.client import convert_args


def run(coro):
    return asyncio.run(coro)


def client_for(fake, **options):
    options.setdefault('stall', 5.0)
    return Client(fake.prefix, fake.pid, **options)


async def one(fake, **call):
    async with client_for(fake) as client:
        return await client.run(**call)


async def hang(request, conn):
    await asyncio.sleep(60)


def test_a_cancelled_task_sends_cancel_and_frees_its_session(fake):
    fake.on('hang', hang)

    async def go():
        async with client_for(fake) as client:
            task = asyncio.ensure_future(client.run(chunk='hang', session='s', timeout=20))
            await asyncio.to_thread(wait_until, lambda: fake.requests)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            pending = dict(client.connection.pending)
            after = await client.run(chunk='return 1', args=[1], session='s', timeout=3)
            return pending, after
    pending, after = run(go())
    assert not pending
    assert wait_until(lambda: fake.cancels == [fake.requests[0].id])
    assert after.ok and after.envelope['value'] == [1]


@pytest.mark.parametrize('stall, timeout', [(0.5, 0.5), (5.0, 0.5)])
def test_a_stall_is_reported_when_the_stall_time_and_the_timeout_meet(fake, stall, timeout):
    async def go():
        async with client_for(fake, stall=stall, poll=0.05) as client:
            fake.frozen = True
            return await client.run(chunk='return 1', timeout=timeout)
    outcome = run(go())
    assert outcome.error_kind == 'agent' and outcome.envelope['error']['message'].startswith('stalled')


def test_a_timeout_names_the_last_tick(fake):
    fake.on('hang', hang)
    outcome = run(one(fake, chunk='hang', timeout=0.3))
    assert outcome.error_kind == 'limit' and '(last tick engine, ' in outcome.envelope['error']['message']


def test_a_short_timeout_beside_a_large_send_keeps_the_connection(fake):
    fake.on('hang', hang)

    async def length(request, conn):
        return len(request.args[0])
    fake.on('length', length)

    async def go():
        async with client_for(fake, cancel_grace=0.5) as client:
            await client.run(chunk='return 1')
            fake.read_delay = 0.004   # the agent drains the large request slowly, as a busy service would
            big = asyncio.ensure_future(client.run(chunk='length', args=['y' * (7 << 20)], timeout=20))
            await asyncio.sleep(0.05)
            short = await client.run(chunk='hang', timeout=0.2)
            return short, await big, client.connection.alive
    short, big, alive = run(go())
    assert short.error_kind == 'limit'
    assert big.ok and big.envelope['value'] == 7 << 20 and alive


def test_a_timeout_while_the_request_still_travels_is_answered_by_the_agent(fake):
    # The cancel frame queues behind the request's bytes, so the agent sees the
    # request whole, then the cancel, and kills it (or answers it unstarted).
    fake.on('hang', hang)

    async def go():
        async with client_for(fake, cancel_grace=5) as client:
            await client.run(chunk='return 1')
            fake.read_delay = 0.002
            return await client.run(chunk='hang', args=['y' * (4 << 20)], timeout=0.05)
    outcome = run(go())
    assert outcome.error_kind == 'limit' and outcome.envelope['error']['message'].endswith('cancelled (cancelled)')


def test_the_runs_in_flight_cap_is_kept_locally(fake):
    async def go():
        async with client_for(fake) as client:
            await client.run(chunk='return 1')
            client.connection.abandoned.update(range(10**6, 10**6 + 256))
            return await client.run(chunk='return 1')
    outcome = run(go())
    assert outcome.error_kind == 'limit' and '256 given up on' in outcome.envelope['error']['message']
    assert len(fake.requests) == 1


@pytest.mark.parametrize('call', [{'session': 'x' * 64}, {'session': 'a\x01'}, {'timeout': float('inf')},
                                  {'timeout': float('nan')}, {'timeout': -1}])
def test_bad_session_names_and_timeouts_are_refused_before_sending(fake, call):
    outcome = run(one(fake, chunk='return 1', **call))
    assert outcome.error_kind == 'runtime' and not fake.requests


def test_a_section_that_names_another_process_is_refused(fake):
    struct.pack_into('<I', fake.section, 8, fake.pid + 4)
    outcome = run(one(fake, chunk='return 1'))
    assert outcome.error_kind == 'agent' and 'names process' in outcome.envelope['error']['message']


def test_a_closed_view_ends_the_call_with_agent(fake):
    fake.on('hang', hang)

    async def go():
        async with client_for(fake) as client:
            task = asyncio.ensure_future(client.run(chunk='hang', timeout=5))
            await asyncio.to_thread(wait_until, lambda: fake.requests)
            client.view.close()
            return await task
    outcome = run(go())
    assert outcome.error_kind == 'agent' and 'closed' in outcome.envelope['error']['message']


def test_a_stopped_agent_says_so(fake):
    fake.on('hang', hang)

    async def go():
        async with client_for(fake) as client:
            task = asyncio.ensure_future(client.run(chunk='hang', timeout=5))
            await asyncio.to_thread(wait_until, lambda: fake.requests)
            await asyncio.to_thread(fake.stop)
            return await task
    outcome = run(go())
    assert outcome.error_kind == 'agent' and 'the agent stopped' in outcome.envelope['error']['message']


def test_hex_args_convert_and_an_apostrophe_keeps_the_text():
    given = ['0x10', '-0x10', "'0x10", "'-0x1", 'x0x1', ['0xff'], {'a': '0x1'}, "''0x1"]
    assert convert_args(given) == [16, -16, '0x10', '-0x1', 'x0x1', [255], {'a': 1}, "''0x1"]


def test_a_long_file_path_keeps_its_file_name_in_lua_messages():
    from reagentlive.client.client import SOURCE_NAME_SHOWN, source_name
    name = source_name('C:/Users/someone/AppData/Local/Temp/pytest-of-someone/pytest-34/case0/scripts/boom.lua')
    assert name.startswith('.../') and name.endswith('/boom.lua') and len(name) <= SOURCE_NAME_SHOWN
    assert source_name('boom.lua') == 'boom.lua'
