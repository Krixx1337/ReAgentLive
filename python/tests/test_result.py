import json

from conftest import envelope
from reagentlive.budget import Options, render


def test_plain_result_has_no_status():
    out = render(envelope({'a': 0x1000, 'hp': 3}))
    assert out.text == '{"a":"0x1000","hp":3}'
    assert not out.cut and not out.truncated and out.total is None


def test_envelope_fields_go_to_the_log_not_the_text():
    out = render(envelope([1, 2], request_id=42, first_tick=7, last_tick=7, held_us=10, thread='game'))
    assert out.text == '[1,2]'
    assert out.log == {'request_id': 42, 'first_tick': 7, 'last_tick': 7, 'held_us': 10, 'thread': 'game',
                       'ok': True, 'chars': 5, 'returned': 5, 'digest': False, 'truncated': False}


def test_status_spanned_ticks_and_held_over_budget():
    out = render(envelope(1, first_tick=10, last_tick=12, held_us=6200))
    assert out.text == ('{"status":"spanned 3 ticks; held one tick 6200 us, over the 4000 us tick budget (soft: '
                        'no error; rl.yield() between slow steps spreads it)","result":1}')
    engine = render(envelope(1, held_us=26000, held_lua_us=1200))
    assert engine.text == ('{"status":"held one tick 26000 us (Lua 1200 us, 24800 us in engine calls), over the 4000 us '
                           'tick budget (soft: no error; rl.yield() between slow steps spreads it)","result":1}')
    lua = render(envelope(1, held_us=5410, held_lua_us=5407))   # a few us in the engine: not worth a word
    assert lua.text == ('{"status":"held one tick 5410 us, over the 4000 us tick budget (soft: no error; rl.yield() '
                        'between slow steps spreads it)","result":1}')
    held = render(envelope(1, held_us=6200), options=Options(tick_budget_us=8000))
    assert held.text == '1'


def test_status_comes_first_in_a_map_result():
    out = render(envelope({'y': 2, 'x': 1}, first_tick=1, last_tick=2))
    assert out.text == '{"status":"spanned 2 ticks","x":1,"y":2}'
    assert list(json.loads(out.text)) == ['status', 'x', 'y']


def test_a_map_holding_a_reserved_key_is_always_under_result():
    assert render(envelope({'status': 'mine', 'n': 1})).text == '{"result":{"n":1,"status":"mine"}}'
    out = json.loads(render(envelope({'result': 5}, first_tick=1, last_tick=3)).text)
    assert out == {'status': 'spanned 3 ticks', 'result': {'result': 5}}


def test_notices_come_before_the_value():
    out = json.loads(render(envelope([1]), notices=['snapshot copied']).text)
    assert list(out) == ['notices', 'result'] and out['notices'] == ['snapshot copied']


def test_status_agent_truncated():
    named = json.loads(render(envelope([1], truncated=True), session='s').text)
    assert named == {'status': 'the agent cut the value at max_bytes or max_rows; all of it is `last` in session "s"',
                     'result': [1]}
    unnamed = json.loads(render(envelope([1], truncated=True)).text)
    assert unnamed['status'].startswith('the agent cut the value at max_bytes or max_rows; rerun with a session name')


def test_nil_value():
    assert render(envelope(None)).text == 'null'
    assert render(envelope(None) | {'value': None}).text == 'null'


def test_error_body():
    error = {'kind': 'runtime', 'message': 'bad argument #1 to mem.u64 (integer expected)', 'chunk_line': 3,
             'op': 'mem.u64(a: int)', 'traceback': 'chunk:3: in main chunk\n[C]: in ?', 'partial': False}
    out = render(envelope(ok=False, error=error))
    assert json.loads(out.text) == {'error': {'kind': 'runtime', 'message': 'bad argument #1 to mem.u64 (integer expected)',
                                              'chunk_line': 3, 'op': 'mem.u64(a: int)',
                                              'traceback': ['chunk:3: in main chunk', '[C]: in ?']}}
    assert not out.ok and out.log['error'] == 'runtime'


def test_error_optional_keys_omitted():
    out = render(envelope(ok=False, error={'kind': 'limit', 'message': 'deadline', 'traceback': None,
                                           'chunk_line': None, 'op': None, 'partial': False}))
    assert out.text == '{"error":{"kind":"limit","message":"deadline"}}'


def test_partial_rows_kept_and_marked(rows):
    out = render(envelope(rows, ok=False, error={'kind': 'fault', 'message': 'read at 0x10', 'partial': True}),
                 max_chars=3000, session='s')
    doc = json.loads(out.text)
    assert list(doc) == ['status', 'error', 'digest'] and doc['status'].startswith('cut to a digest')
    assert doc['error'] == {'kind': 'fault', 'message': 'read at 0x10',
                            'partial': 'rows were emitted before the error; result (or digest) holds them, incomplete'}
    assert out.cut and out.total == 3000 and len(out.text) <= 3000


def test_partial_rows_uncut_are_the_result():
    out = json.loads(render(envelope([1, 2], ok=False, error={'kind': 'fault', 'message': 'x', 'partial': True})).text)
    assert list(out) == ['error', 'result'] and out['result'] == [1, 2]


def test_an_empty_map_beside_a_status_stays_visible():
    assert json.loads(render(envelope({}, first_tick=1, last_tick=2)).text) == {'status': 'spanned 2 ticks', 'result': {}}
    assert render(envelope({})).text == '{}'
