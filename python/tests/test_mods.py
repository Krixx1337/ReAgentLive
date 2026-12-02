"""Tick mods (verbs/mods.py) through the MCP tools over the fake agent: start, list, stop, the count cap,
strikes and turning off, a stale_ref restart, laps under the call cap, a failed start, a dropped connection,
a takeover between calls, the read-only server, and starts and stops racing each other. The real driver runs
in the agent tests (tests/agent) and against a real host (tests/live)."""
import asyncio
import json
import time

from mcp import Client as McpClient

from conftest import error_of
from fake_agent import Error
from reagentlive.client.client import DEADLINE_HINT, Outcome, failed
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.verbs import Tools
from reagentlive.verbs.mods import (DRIVER, DRIVER_DEADLINE_US, MAX_MODS, MAX_STRIKES, MIN_BUDGET_US, NOT_READY_HINT,
                                   START_CHUNK, STOP_CHUNK, Mods)

MOD = 'function on_tick() n = (n or 0) + 1 end'


def run_mods(fake, body, read_only=False, **mods_options):
    """body(mcp, tools) on an MCP server whose mods run with short laps and restarts."""
    mods_options.setdefault('first_lap', 0.05)
    mods_options.setdefault('lap', 0.1)
    mods_options.setdefault('restart_delay', 0.01)

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        tools = Tools(client, CallLog('', client='mcp'))
        tools.mods = Mods(client, **mods_options)
        server = build(tools, read_only=read_only)
        try:
            async with McpClient(server) as mcp:
                return await body(mcp, tools)
        finally:
            await tools.close()
            await client.close()
    return asyncio.run(go())


def driver(fake, script=None):
    """The fake's driver: each call sleeps its lap and counts 3 ticks and 1 skip, unless
    script(n, request) (n from 1) returns a value or an Error for it."""
    calls = []

    async def handler(request, conn):
        calls.append(request)
        step = script(len(calls), request) if script else None
        if step is not None:
            return step
        await asyncio.sleep(request.args[1] / 1e6)
        return {'ticks': 3, 'skipped': 1}
    fake.on(DRIVER, handler)
    return calls


def doc(result):
    return json.loads(result.content[0].text)


async def until(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, 'condition not met in time'
        await asyncio.sleep(0.01)


def requests_for(fake, chunk):
    return [request for request in fake.requests if request.chunk == chunk]


def test_start_list_and_stop(fake):
    calls = driver(fake)

    async def body(mcp, tools):
        started = await mcp.call_tool('mod_start', {'name': 'fly', 'chunk': MOD})
        await until(lambda: len(calls) >= 2)
        listed = await mcp.call_tool('mod_list', {})
        stopped = await mcp.call_tool('mod_stop', {'name': 'fly'})
        after = await mcp.call_tool('mod_list', {})
        unknown = await mcp.call_tool('mod_stop', {'name': 'fly'})
        return started, listed, stopped, after, unknown
    started, listed, stopped, after, unknown = run_mods(fake, body)
    assert not started.is_error
    row = doc(started)
    assert row['name'] == 'fly' and row['state'] == 'running' and row['ticks'] == 3 and row['skipped'] == 1
    assert row['strikes'] == 0 and 'uptime_s' in row
    define = requests_for(fake, MOD)[0]
    assert define.session == 'mod:fly' and define.body['mutating'] is True
    assert calls[0].args == [MIN_BUDGET_US, 50000] and calls[0].body['mutating'] is True
    assert all(call.body['deadline'] == DRIVER_DEADLINE_US for call in calls)   # an on_tick past it is killed
    start = requests_for(fake, START_CHUNK)   # on_start: its own call, with a full deadline
    assert len(start) == 1 and start[0].session == 'mod:fly' and 'deadline' not in start[0].body
    assert fake.requests.index(define) < fake.requests.index(start[0]) < fake.requests.index(calls[0])
    assert [m['name'] for m in doc(listed)['mods']] == ['fly'] and doc(listed)['mods'][0]['state'] == 'running'
    assert not stopped.is_error and doc(stopped)['state'] == 'stopped'
    # on_stop runs after the driver call is cancelled, in the same session, and closes it.
    stop = requests_for(fake, STOP_CHUNK)
    assert len(stop) == 1 and stop[0].session == 'mod:fly'
    assert stop[0].body['close'] is True and stop[0].body['mutating'] is True
    assert calls[-1].id in fake.cancels
    assert fake.requests.index(stop[0]) > fake.requests.index(calls[-1])
    assert stop[0].first_tick >= calls[-1].first_tick
    assert doc(after) == {'mods': []}
    assert unknown.is_error and "no mod 'fly'" in error_of(unknown.content[0].text)['message']


def test_at_most_two_mods_run_at_once(fake):
    driver(fake)

    async def body(mcp, tools):
        a = await mcp.call_tool('mod_start', {'name': 'a', 'chunk': MOD})
        again = await mcp.call_tool('mod_start', {'name': 'a', 'chunk': MOD})
        b = await mcp.call_tool('mod_start', {'name': 'b', 'chunk': MOD})
        defines = len(requests_for(fake, MOD))
        c = await mcp.call_tool('mod_start', {'name': 'c', 'chunk': MOD})
        refused_defines = len(requests_for(fake, MOD))
        await mcp.call_tool('mod_stop', {'name': 'a'})
        c2 = await mcp.call_tool('mod_start', {'name': 'c', 'chunk': MOD})
        bad = await mcp.call_tool('mod_start', {'name': 'no spaces', 'chunk': MOD})
        empty = await mcp.call_tool('mod_start', {'name': 'd'})
        return a, again, b, c, c2, bad, empty, defines, refused_defines
    a, again, b, c, c2, bad, empty, defines, refused_defines = run_mods(fake, body)
    assert MAX_MODS == 2
    assert not a.is_error and not b.is_error and not c2.is_error
    assert again.is_error and 'is running' in error_of(again.content[0].text)['message']
    error = error_of(c.content[0].text)
    assert c.is_error and error['kind'] == 'limit' and 'at most 2' in error['message']
    assert refused_defines == defines == 2   # the refused start sent nothing
    assert bad.is_error and empty.is_error and 'needs chunk or file' in empty.content[0].text


def test_errors_and_overruns_are_strikes_and_three_turn_the_mod_off(fake):
    def script(n, request):
        if n == 2:
            return Error('limit', 'deadline (4000 us)')   # an overrun: the VM killed the call
        if n >= 3:
            return Error('runtime', 'boom')
    calls = driver(fake, script)

    async def body(mcp, tools):
        started = await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        await until(lambda: tools.mods.mods['m'].state == 'off')
        await until(lambda: requests_for(fake, STOP_CHUNK))
        listed = await mcp.call_tool('mod_list', {})
        forgotten = await mcp.call_tool('mod_stop', {'name': 'm'})
        return started, listed, forgotten
    started, listed, forgotten = run_mods(fake, body)
    assert not started.is_error
    row = doc(listed)['mods'][0]
    assert MAX_STRIKES == 3
    assert row['state'] == 'off' and row['strikes'] == 3 and row['restarts'] == 2
    assert row['last_error'] == {'kind': 'runtime', 'message': 'boom' + NOT_READY_HINT}   # says how to wait instead
    assert len(calls) == 4
    assert len(requests_for(fake, MOD)) == len(requests_for(fake, START_CHUNK)) == 3   # each restart reloads
    stop = requests_for(fake, STOP_CHUNK)
    # on_stop before each restart's on_start (the session lives on), then once more, closing, when it turned off.
    assert [bool(request.body.get('close')) for request in stop] == [False, False, True]
    order = [request.chunk for request in fake.requests if request.chunk in (STOP_CHUNK, START_CHUNK)]
    assert order == [START_CHUNK, STOP_CHUNK, START_CHUNK, STOP_CHUNK, START_CHUNK, STOP_CHUNK]
    assert not forgotten.is_error and doc(forgotten)['state'] == 'stopped'
    assert len(requests_for(fake, STOP_CHUNK)) == 3   # an off mod is only forgotten


def test_an_overrun_in_the_first_lap_turns_the_mod_off_and_says_what_belongs_in_on_start(fake):
    driver(fake, lambda n, request: Error('limit', 'deadline (2000 us)'))   # on_tick walked: unreal.pawn()

    async def body(mcp, tools):
        return await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD}), tools.mods.mods.get('m')
    started, mod = run_mods(fake, body)
    error = error_of(started.content[0].text)
    assert started.is_error and error['kind'] == 'limit' and error['message'].startswith('deadline (2000 us); ')
    assert 'belong in on_start' in error['message'] and DEADLINE_HINT not in error['message']
    assert mod is None or mod.state == 'off'
    assert len(requests_for(fake, MOD)) == 1   # off at once: no restart, no strikes


def test_a_stale_ref_or_a_stall_restarts_without_a_strike(fake):
    def script(n, request):
        if 2 <= n <= 6:
            return Error('stale_ref', 'the object is gone')   # a map change
        if n == 7:
            return Error('agent', 'stalled: no tick for 30.0 s')   # a long loading screen; the connection lives
    calls = driver(fake, script)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        await until(lambda: len(calls) >= 9)
        return doc(await mcp.call_tool('mod_list', {}))['mods'][0]
    row = run_mods(fake, body)
    assert row['state'] == 'running' and row['strikes'] == 0 and row['restarts'] == 6
    assert row['last_error']['kind'] == 'agent'
    assert len(requests_for(fake, START_CHUNK)) >= 7   # each restart runs on_start again
    stop = requests_for(fake, STOP_CHUNK)   # after on_stop, so originals are not saved over
    assert len(stop) >= 6 and not any(request.body.get('close') for request in stop)


def test_laps_end_before_the_call_cap_and_the_driver_is_run_again(fake):
    calls = driver(fake)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        await asyncio.sleep(1.2)   # three caps
        return doc(await mcp.call_tool('mod_list', {}))['mods'][0], tools.mods.mods['m'].laps, list(fake.cancels)
    row, laps, cancels = run_mods(fake, body, cap=0.4, lap=10.0)
    assert laps >= 3 and len(calls) >= laps
    assert all(call.args[1] <= 200000 for call in calls)   # every lap under half the cap
    assert row['state'] == 'running' and row['strikes'] == 0 and 'last_error' not in row
    assert row['ticks'] == 3 * laps and row['skipped'] == laps   # counted per finished lap
    assert not cancels   # no lap reached the cap


def test_a_start_that_fails_turns_the_mod_off_with_its_error(fake):
    driver(fake, lambda n, request: Error('runtime', 'mod: the mod defines no on_tick()'))

    async def body(mcp, tools):
        started = await mcp.call_tool('mod_start', {'name': 'm', 'chunk': 'x = 1'})
        listed = await mcp.call_tool('mod_list', {})
        return started, listed
    started, listed = run_mods(fake, body)
    assert started.is_error and 'defines no on_tick' in error_of(started.content[0].text)['message']
    assert doc(listed) == {'mods': []}
    assert len(requests_for(fake, STOP_CHUNK)) == 1   # on_stop still ran, and closed the session


def test_a_dropped_connection_turns_mods_off_without_a_strike(fake):
    calls = driver(fake)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        count = len(calls)
        await until(lambda: len(calls) > count)   # a later lap is running
        fake.drop_all()
        await until(lambda: tools.mods.mods['m'].state == 'off')
        return tools.mods.mods['m'].row()
    row = run_mods(fake, body, lap=5.0)
    assert row['strikes'] == 0 and row['last_error']['kind'] == 'agent'
    assert not requests_for(fake, STOP_CHUNK)   # its session went with the connection


def test_the_read_only_server_has_no_mod_tools(fake):
    async def body(mcp, tools):
        names = {tool.name for tool in (await mcp.list_tools()).tools}
        return names, await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
    names, refused = run_mods(fake, body, read_only=True)
    assert not names & {'mod_start', 'mod_stop', 'mod_list'}
    assert refused.is_error and 'read-only' in refused.content[0].text and not fake.requests


# Starts and stops racing each other; a cancelled stop; the connection changing between calls.

def slow_stop(fake, seconds=0.3):
    """on_stop takes `seconds`; returns its requests."""
    stops = []

    async def handler(request, conn):
        stops.append(request)
        await asyncio.sleep(seconds)
        return None
    fake.on(STOP_CHUNK, handler)
    return stops


def first_lap_fails(fake, session):
    """The fake's driver, whose first call in `session` fails (the mod turns off at start); returns all calls."""
    seen = set()

    def script(n, request):
        if request.session == session and session not in seen:
            seen.add(session)
            return Error('runtime', 'boom')
    return driver(fake, script)


def drivers_in(fake, session):
    return [request for request in requests_for(fake, DRIVER) if request.session == session]


async def off_in_cleanup(mods, stops, name):
    """Starts `name` (its first lap fails) in the background; returns once its on_stop is running."""
    task = asyncio.ensure_future(mods.start(name, chunk=MOD))
    await until(lambda: name in mods.mods and mods.mods[name].state == 'off' and stops)
    return task


async def settled(fake, session):
    """No driver call in `session` arrives over a few laps: nothing runs there."""
    count = len(drivers_in(fake, session))
    await asyncio.sleep(0.4)
    return len(drivers_in(fake, session)) == count


def test_a_stop_and_a_start_of_one_name_at_once_leave_one_mod_that_stop_ends(fake):
    driver(fake)
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        await mods.start('x', chunk=MOD)

        async def start_once_on_stop_runs():
            await until(lambda: stops)
            return await mods.start('x', chunk=MOD)
        (row, clean), started = await asyncio.gather(mods.stop('x'), start_once_on_stop_runs())
        listed = mods.list()
        await mods.stop('x')
        return row, clean, started, listed, mods.list(), await settled(fake, 'mod:x')
    row, clean, started, listed, after, quiet = run_mods(fake, body)
    assert row['state'] == 'stopped' and clean
    assert started['state'] == 'running'   # it waited for the stop, then started fresh
    assert [(m['name'], m['state']) for m in listed] == [('x', 'running')]   # the stop removed only its own mod
    assert after == [] and quiet   # the later stop ended it: no orphan keeps writing


def test_a_failed_start_and_a_stop_forgetting_it_at_once_both_answer(fake):
    first_lap_fails(fake, 'mod:x')
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        start = await off_in_cleanup(mods, stops, 'x')
        (row, clean), failure = await asyncio.gather(mods.stop('x'), start)
        return row, failure, mods.list()
    row, failure, after = run_mods(fake, body)
    assert row['state'] == 'stopped' and isinstance(failure, Outcome) and failure.error_kind == 'runtime'
    assert after == []


def test_two_starts_of_one_name_while_its_old_mod_cleans_up_start_it_once(fake):
    first_lap_fails(fake, 'mod:x')
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        old = await off_in_cleanup(mods, stops, 'x')
        answers = await asyncio.gather(mods.start('x', chunk=MOD), mods.start('x', chunk=MOD),
                                       return_exceptions=True)
        await old
        running = mods.running()
        await mods.stop('x')
        return answers, running, mods.list(), await settled(fake, 'mod:x')
    answers, running, after, quiet = run_mods(fake, body)
    rows = [answer for answer in answers if isinstance(answer, dict)]
    refused = [answer for answer in answers if not isinstance(answer, dict)]
    assert len(rows) == 1 and rows[0]['state'] == 'running'
    assert len(refused) == 1 and 'is running' in refused[0].message
    assert running == ['x'] and after == [] and quiet


def test_a_start_waiting_on_an_old_mods_cleanup_checks_the_cap_again(fake):
    first_lap_fails(fake, 'mod:x')
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        await mods.start('a', chunk=MOD)
        old = await off_in_cleanup(mods, stops, 'x')
        answers = await asyncio.gather(mods.start('x', chunk=MOD), mods.start('y', chunk=MOD),
                                       return_exceptions=True)
        await old
        return answers, mods.running()
    (x, y), running = run_mods(fake, body)
    assert isinstance(y, dict) and y['state'] == 'running'
    assert not isinstance(x, dict) and x.kind == 'limit'   # y took the last place while x waited
    assert running == ['a', 'y']


def test_a_cancelled_stop_still_runs_on_stop_and_frees_the_name(fake):
    driver(fake)
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        await mods.start('x', chunk=MOD)
        stop = asyncio.ensure_future(mods.stop('x'))
        await until(lambda: stops)
        stop.cancel()   # the MCP request was cancelled mid-stop
        await asyncio.wait([stop])
        await until(lambda: 'x' not in mods.mods)   # the stop finished on its own
        again = await mods.start('x', chunk=MOD)
        row, clean = await mods.stop('x')
        return stop.cancelled(), again, row, clean
    cancelled, again, row, clean = run_mods(fake, body)
    assert cancelled
    assert not any(request.id in fake.cancels for request in requests_for(fake, STOP_CHUNK))   # on_stop ran whole
    assert again['state'] == 'running' and row['state'] == 'stopped' and clean


def test_a_stop_during_the_first_lap_makes_start_answer_stopped(fake):
    calls = driver(fake)

    async def body(mcp, tools):
        mods = tools.mods
        start = asyncio.ensure_future(mods.start('x', chunk=MOD))
        await until(lambda: calls)
        row, clean = await mods.stop('x')
        return await start, row
    started, row = run_mods(fake, body, first_lap=2.0)
    assert started['state'] == 'stopped' and row['state'] == 'stopped'


def test_a_takeover_during_a_restart_turns_the_mod_off_and_sends_nothing_to_the_new_agent(fake):
    calls = driver(fake, lambda n, request: Error('runtime', 'boom') if n == 2 else None)

    async def body(mcp, tools):
        mods = tools.mods
        await mods.start('m', chunk=MOD)
        await until(lambda: mods.mods['m'].restarts == 1)   # its on_stop and the restart delay come next
        await asyncio.to_thread(fake.takeover)
        sent = len(fake.requests)
        await until(lambda: mods.mods['m'].state == 'off')
        await asyncio.sleep(0.4)   # past the restart delay
        return mods.mods['m'].row(), fake.requests[sent:]
    row, later = run_mods(fake, body, restart_delay=0.2)
    assert row['strikes'] == 1 and row['last_error']['kind'] == 'agent'
    assert [request for request in later if request.session == 'mod:m'] == []   # no reload into the new session
    assert len(calls) == 2


def test_the_clients_in_flight_refusal_restarts_a_mod_without_a_strike(fake):
    driver(fake)

    async def body(mcp, tools):
        mods, client = tools.mods, tools.mods.client
        real, drivers = client.run, []

        async def run(**options):
            if options.get('chunk') == DRIVER:
                drivers.append(options)
                if len(drivers) == 2:   # nothing sent: too many calls in flight on the connection
                    return Outcome(failed(0, 'limit', '256 calls on this connection are not answered yet'), 0,
                                   client.connection.generation, connection=client.connection)
            return await real(**options)
        client.run = run
        await mods.start('m', chunk=MOD)
        await until(lambda: len(drivers) >= 4)
        return mods.mods['m'].row()
    row = run_mods(fake, body)
    assert row['state'] == 'running' and row['strikes'] == 0 and row['restarts'] == 1


def test_a_drop_and_a_reconnect_by_another_call_during_a_restart_turn_the_mod_off(fake):
    calls = driver(fake, lambda n, request: Error('runtime', 'boom') if n == 2 else None)

    async def body(mcp, tools):
        mods, client = tools.mods, tools.mods.client
        await mods.start('m', chunk=MOD)
        await until(lambda: requests_for(fake, STOP_CHUNK))   # its restart's on_stop; the restart delay comes next
        await asyncio.sleep(0.05)
        fake.drop_all()
        await until(lambda: not client.connection.alive)
        sent = len(fake.requests)
        other = await client.run(chunk='return 1')   # reconnects: the same generation, a new connection
        await until(lambda: mods.mods['m'].state == 'off')
        await asyncio.sleep(0.4)   # past the restart delay
        return other, mods.mods['m'].row(), fake.requests[sent:]
    other, row, later = run_mods(fake, body, restart_delay=0.2)
    assert other.ok
    assert row['state'] == 'off' and row['last_error']['kind'] == 'agent'
    assert [request for request in later if request.session == 'mod:m'] == []   # nothing into the new session
    assert len(calls) == 2


def test_a_new_generation_in_the_header_turns_the_mod_off_before_it_sends(fake):
    calls = driver(fake, lambda n, request: Error('runtime', 'boom') if n == 2 else None)

    async def body(mcp, tools):
        mods = tools.mods
        await mods.start('m', chunk=MOD)
        await until(lambda: requests_for(fake, STOP_CHUNK))
        await asyncio.sleep(0.05)
        # The next agent is live while the old connection still is: its drop has not reached the client.
        fake.call(fake._live(fake.generation + 1))
        sent = len(fake.requests)
        await until(lambda: mods.mods['m'].state == 'off')
        await asyncio.sleep(0.4)
        return mods.mods['m'].row(), fake.requests[sent:]
    row, later = run_mods(fake, body, restart_delay=0.2)
    assert row['state'] == 'off' and row['last_error']['kind'] == 'agent'
    assert [request for request in later if request.session == 'mod:m'] == []   # not even its text
    assert len(calls) == 2


def test_a_start_waiting_on_cleanup_when_the_mods_close_is_refused_and_sends_nothing(fake):
    first_lap_fails(fake, 'mod:x')
    stops = slow_stop(fake)

    async def body(mcp, tools):
        mods = tools.mods
        old = await off_in_cleanup(mods, stops, 'x')
        waiting = asyncio.ensure_future(mods.start('x', chunk=MOD))
        await asyncio.sleep(0.05)   # parked on the old mod's cleanup
        defines = len(requests_for(fake, MOD))
        await mods.close()
        answer = (await asyncio.gather(asyncio.wait_for(waiting, 2), return_exceptions=True))[0]
        await asyncio.gather(old, return_exceptions=True)
        await asyncio.sleep(0.2)
        return answer, len(requests_for(fake, MOD)) - defines, mods.list()
    answer, defines, after = run_mods(fake, body)
    assert not isinstance(answer, dict) and getattr(answer, 'kind', None) == 'agent'
    assert defines == 0 and after == []


def test_a_start_whose_loop_is_cancelled_before_its_first_step_answers(fake):
    driver(fake)

    async def body(mcp, tools):
        mods = tools.mods
        start = asyncio.ensure_future(mods.start('x', chunk=MOD))
        await asyncio.sleep(0)   # start inserted the mod and spawned its loop, which has not run yet
        assert 'x' in mods.mods
        await mods.close()
        return (await asyncio.gather(asyncio.wait_for(start, 2), return_exceptions=True))[0]
    answer = run_mods(fake, body)
    assert not isinstance(answer, TimeoutError)
    assert not isinstance(answer, dict) and getattr(answer, 'kind', None) == 'agent'


def test_on_stop_in_a_session_without_on_tick_does_not_blame_the_connection():
    # A first lap that failed before on_tick existed (a compile error) cleans up in a session without it.
    message = STOP_CHUNK.split("error('", 1)[1].split("', 0)", 1)[0]
    assert 'no on_tick' in message and 'connection' not in message


def test_not_ready_from_on_start_waits_without_a_strike_and_backs_off(fake):
    from reagentlive.verbs.mods import WAIT_BACKOFF
    starts = []

    async def on_start(request, conn):
        starts.append((time.monotonic(), request.args))
        return {'not_ready': 'no world'} if len(starts) <= 5 else None
    fake.on(START_CHUNK, on_start)
    calls = driver(fake)

    async def body(mcp, tools):
        started = doc(await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD}))
        await until(lambda: len(calls) >= 1)
        return started, doc(await mcp.call_tool('mod_list', {}))['mods'][0]
    started, row = run_mods(fake, body, wait_scale=0.02)
    # The first lap answers with the waiting row: a mod can start in a menu.
    assert started['state'] == 'waiting' and started['waiting'] == 'no world' and started['strikes'] == 0
    assert row['state'] == 'running' and row['strikes'] == 0 and row['restarts'] == 0 and 'waiting' not in row
    assert len(starts) == 6 and len(requests_for(fake, MOD)) == 1   # on_start alone is retried
    assert [args for _, args in starts] == [[True]] + [[False]] * 5   # only the first try announces it
    gaps = [later - earlier for (earlier, _), (later, _) in zip(starts, starts[1:])]
    assert WAIT_BACKOFF == (0.5, 1.0, 2.0, 4.0, 5.0)
    assert gaps[3] > gaps[0] and gaps[4] >= 0.02 * 4.5   # it backs off: 0.5, 1, 2, 4, then 5 s (scaled)


def test_not_ready_from_on_tick_runs_on_stop_then_waits_for_on_start(fake):
    calls = driver(fake, lambda n, request: {'ticks': 2, 'skipped': 0, 'not_ready': True} if n == 2 else None)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        await until(lambda: len(calls) >= 3)
        return doc(await mcp.call_tool('mod_list', {}))['mods'][0]
    row = run_mods(fake, body, wait_scale=0.02)
    assert row['state'] == 'running' and row['strikes'] == 0 and row['restarts'] == 0
    order = [request.chunk for request in fake.requests if request.chunk in (STOP_CHUNK, START_CHUNK, DRIVER)]
    assert order[:5] == [START_CHUNK, DRIVER, DRIVER, STOP_CHUNK, START_CHUNK]
    (stop,) = requests_for(fake, STOP_CHUNK)
    assert stop.args == ['waiting'] and not stop.body.get('close')   # its note on the board
    assert row['ticks'] >= 3 + 2   # the not-ready lap's ticks count


def test_a_strike_notes_the_restart_and_the_off_cleanup_on_the_board(fake):
    driver(fake, lambda n, request: Error('runtime', 'boom') if n >= 2 else None)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'm', 'chunk': MOD})
        await until(lambda: tools.mods.mods['m'].state == 'off')
        await until(lambda: len(requests_for(fake, STOP_CHUNK)) == 3)
    run_mods(fake, body)
    notes = [request.args[0] for request in requests_for(fake, STOP_CHUNK)]
    assert notes[0].startswith('restart strikes=1: boom') and notes[1].startswith('restart strikes=2: boom')
    assert notes[2].startswith('off: boom')


def test_mod_list_shows_live_ticks_cost_and_other_clients_mods_from_the_board(fake):
    driver(fake)

    async def body(mcp, tools):
        await mcp.call_tool('mod_start', {'name': 'fly', 'chunk': MOD})
        fake.board.row(0, 'mod:fly', state='running', ticks=90, cost=(20, 18, 44), note='ticks=40 skipped=2')
        fake.board.row(1, 'mod:theirs', state='running', owner=77, cost=(5, 6, 7), note='ticks=11 skipped=0')
        fake.board.row(2, 'scan', owner=77)
        return doc(await mcp.call_tool('mod_list', {}))['mods']
    mine, theirs = run_mods(fake, body, lap=10.0)
    assert mine['name'] == 'fly' and mine['ticks'] == 3 + 40 and mine['skipped'] == 1 + 2   # finished laps + this one
    assert mine['cost_avg_us'] == 18 and mine['cost_max_us'] == 44 and 'owner' not in mine
    assert theirs == {'name': 'theirs', 'owner': 'other', 'state': 'running', 'cost_avg_us': 6, 'cost_max_us': 7,
                      'note': 'ticks=11 skipped=0', 'lap_ticks': 11}
