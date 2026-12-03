"""The board reader (reagentlive.board), over the fake agent's board (fake_agent.FakeBoard, laid out as the
agent writes it): rows and events, the loss count, read-only mapping, finding agents, following one across a
takeover and its exit, and that watching takes no connection. The agent side of the board runs in tests/agent (board_tests.cpp)."""
import ctypes
from ctypes import wintypes

from fake_agent import FakeBoard

from reagentlive.board import (EVENTS, MAGIC, ROW_BYTES, ROWS_AT, STUCK, BoardError, BoardView, Busy, EventTail, Target,
                               Watch, agents, parse_board_name)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_rows_header_and_events(fake):
    board = BoardView(fake.prefix, fake.pid)
    try:
        header = board.header()
        assert header.generation == 1 and header.pid == fake.pid and header.rows == 16 and header.events == EVENTS
        fake.board.row(3, 'scan', owner=4, calls=2, ticks=7, cost=(5, 6, 9), note='step\x01two')
        fake.board.row(5, 'mod:fly', state='mod_waiting', owner=0, ticks=100, strikes=1, restarts=2, overruns=3,
                       start_us=900, started_ms=77, reason='not ready: no world')
        fake.board.counts(1, 2)
        fake.board.agent(5 << 20, 1, 120)
        rows = board.rows()
        assert [row.name for row in rows] == ['mod:fly', 'scan']   # mods first
        scan = rows[1].to_dict()
        assert scan == {'name': 'scan', 'state': 'idle', 'owner': 4, 'calls': 2, 'ticks': 7, 'last_tick': 0,
                        'cost_last_us': 5, 'cost_avg_us': 6, 'cost_max_us': 9, 'note': 'step two', 'strikes': 0,
                        'restarts': 0, 'overruns': 0, 'start_us': 0, 'started_ms': 0, 'reason': ''}
        fly = rows[0]
        assert fly.mod and not rows[1].mod
        assert (fly.state, fly.strikes, fly.restarts, fly.overruns, fly.start_us, fly.started_ms, fly.reason) == (
            'waiting', 1, 2, 3, 900, 77, 'not ready: no world')
        header = board.header()
        assert header.layout == 4 and header.connections == 1 and header.sessions == 2
        assert (header.lua_bytes, header.lua_cap_bytes, header.tick_budget_us, header.mods, header.mod_cost_us) == (
            5 << 20, 256 << 20, 8000, 1, 120)
        assert header.live_ms > 0 and header.next == 1   # the first event's seq is 1
        tail = EventTail(0)
        fake.board.push('session_open', 'owner 4', session='scan', tick=9)
        fake.board.push('note', 'hello', session='scan')
        events, lost = tail.poll(board)
        assert [(event.kind, event.session, event.text) for event in events] == [
            ('session_open', 'scan', 'owner 4'), ('note', 'scan', 'hello')]
        assert events[0].tick == 9 and lost == 0
    finally:
        board.close()


def test_a_lapped_reader_counts_what_it_lost(fake):
    board = BoardView(fake.prefix, fake.pid)
    try:
        tail = EventTail(0)
        for index in range(EVENTS + 44):
            fake.board.push('agent', f'e{index}')
        events, lost = tail.poll(board)
        assert lost == 44 and len(events) == EVENTS and events[0].text == 'e44' and events[-1].text == f'e{EVENTS + 43}'
        assert tail.poll(board) == ([], 0)
        # A tail from now on (None) sees only later events.
        late = EventTail()
        assert late.poll(board) == ([], 0)
        fake.board.push('agent', 'late')
        assert [event.text for event in late.poll(board)[0]] == ['late']
    finally:
        board.close()


def test_an_event_claimed_and_never_written_is_lost_after_a_second(fake):
    board = BoardView(fake.prefix, fake.pid)
    clock = Clock()
    try:
        tail = EventTail(0, clock=clock)
        fake.board.push('agent', 'first')
        fake.board.next += 1                       # a writer claimed a seq and was lapped mid-write
        fake.board._put('<Q', 40, fake.board.next)
        fake.board.push('agent', 'third')
        events, lost = tail.poll(board)
        assert [event.text for event in events] == ['first'] and lost == 0   # it may still come
        clock.now += STUCK
        events, lost = tail.poll(board)
        assert [event.text for event in events] == ['third'] and lost == 1
    finally:
        board.close()


def test_the_board_is_mapped_read_only(fake):
    board = BoardView(fake.prefix, fake.pid)
    try:
        class Info(ctypes.Structure):
            _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                        ('AllocationProtect', wintypes.DWORD), ('PartitionId', wintypes.WORD),
                        ('RegionSize', ctypes.c_size_t), ('State', wintypes.DWORD), ('Protect', wintypes.DWORD),
                        ('Type', wintypes.DWORD)]
        query = ctypes.WinDLL('kernel32').VirtualQuery
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info), ctypes.c_size_t]
        info = Info()
        assert query(board._view, ctypes.byref(info), ctypes.sizeof(info))
        assert info.Protect == 0x02   # PAGE_READONLY
    finally:
        board.close()


def test_agents_are_found_by_their_boards(fake):
    assert parse_board_name('my-host-1234-board3') == ('my-host', 1234)
    assert parse_board_name('my-host-1234-board') == ('my-host', 1234)   # layout 2's name: still an agent
    assert parse_board_name('x-board3') is None and parse_board_name('a-1234') is None
    assert parse_board_name('a-1234-boardx') is None
    assert (fake.prefix, fake.pid) in agents()
    assert agents(fake.prefix) == [(fake.prefix, fake.pid)]
    assert agents(fake.prefix, pid=fake.pid + 1) == []


class Switch:
    """A Target whose process a test can end."""

    def __init__(self, prefix, pid):
        self.inner = Target(prefix, pid)
        self.status, self.board = self.inner.status, self.inner.board
        self.ended = False

    def alive(self):
        return not self.ended and self.inner.alive()

    def close(self):
        self.inner.close()


def test_watch_follows_an_agent_across_a_takeover_and_its_exit(fake):
    opened = []

    def open_target(prefix, pid):
        opened.append(Switch(prefix, pid))
        return opened[-1]
    clock = Clock()
    watch = Watch(fake.prefix, open_target=open_target, clock=clock, rescan=1.0)
    try:
        fake.board.push('agent', 'before')
        found = watch.poll()
        assert found[0] == {'type': 'agent', 'event': 'found', 'prefix': fake.prefix, 'pid': fake.pid}
        assert [m['text'] for m in found if m['type'] == 'event'] == ['before']   # recent context
        fake.board.row(0, 'mod:fly', state='mod_running', owner=0, started_ms=1)
        fake.board.push('note', 'on the board', session='mod:fly')
        messages = watch.poll()
        assert [(m['session'], m['text']) for m in messages if m['type'] == 'event'] == [('mod:fly', 'on the board')]
        snapshot = watch.snapshot()
        (agent,) = snapshot['agents']
        assert agent['generation'] == 1 and agent['state'] == 'live' and agent['rows'][0]['name'] == 'mod:fly'
        assert agent['exe'] and agent['exe'].lower().endswith('.exe')   # this test process: the fake's pid
        assert agent['tick_budget_us'] == 8000 and agent['uptime_ms'] >= 0 and agent['rows'][0]['uptime_ms'] > 0
        # A takeover: the same section, the next generation; the ring goes on.
        fake.takeover()
        fake.board.push('agent', 'after')
        messages = watch.poll()
        assert {'type': 'agent', 'event': 'generation', 'prefix': fake.prefix, 'pid': fake.pid, 'from': 1,
                'to': 2} in messages
        assert [m['text'] for m in messages if m['type'] == 'event'] == ['after']
        assert watch.snapshot()['agents'][0]['rows'] == []   # the new generation's rows are its own
        # The process ends: dropped, then found again (a new run) on the next scan.
        opened[-1].ended = True
        messages = watch.poll()
        assert messages[0]['event'] == 'gone' and watch.snapshot()['agents'] == []
        clock.now += 1.0
        assert watch.poll()[0]['event'] == 'found' and len(opened) == 2
    finally:
        watch.close()


def test_watch_says_waiting_while_a_takeover_writes(fake):
    watch = Watch(fake.prefix, pid=fake.pid)
    try:
        watch.poll()
        fake._put('<I', 0, 0)   # the status header is being rewritten
        messages = watch.poll()
        assert [m['event'] for m in messages if m['type'] == 'agent'] == ['waiting']
        assert watch.poll() == []   # said once
        fake.write_header(fake.endpoint)
        watch.poll()
        assert watch.snapshot()['agents'][0]['state'] == 'live'
    finally:
        watch.close()


def test_watching_takes_no_connection(fake):
    watch = Watch(fake.prefix)
    try:
        for _ in range(5):
            watch.poll()
            watch.snapshot()
        assert not fake.conns and not fake.requests
    finally:
        watch.close()
