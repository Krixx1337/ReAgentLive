import json
import random

from conftest import envelope, wire
from reagentlive.budget import render, render_value

GOLDEN = {
    'status': 'cut to a digest: the value is 2714 characters, past max_chars 1600',
    'digest': {
        'chars': 2714, 'max_chars': 1600,
        'shape': ['value: map, 3 entries, 2714 chars',
                  'value.base: addr, 13 chars = "0x140000000"',
                  'value.module: str, 13 chars = "example.exe"',
                  'value.rows: array, 40 entries, 2661 chars',
                  'value.rows[]: 40 map, 160 entries, 2620 chars',
                  'value.rows[].a: 40 addr, 640 chars',
                  'value.rows[].hp: 40 int, 70 chars',
                  'value.rows[].name: 40 str, 310 chars',
                  'value.rows[].tag: 40 bin, 520 chars'],
        'rows': {'of': 'value.rows', 'total': 40, 'shown': 5,
                 'first': [{'a': f'0x7ff6000010{i}0', 'hp': i, 'name': f'Obj_{i}', 'tag': 'bin[2] 0102'}
                           for i in range(5)]},
        'more': ['The whole value is `last` in session "s1". Refine it there with another chunk:',
                 'return #last.rows  -- count',
                 'return {table.unpack(last.rows, 6, 25)}  -- rows 6 to 25',
                 'Or filter, sort or pick fields in Lua and return only that; max_chars 3000 shows it whole.']}}

NO_SESSION = ('This call named no session, so its value was not kept. Rerun it with a session name to keep '
              'it as `last`, or narrow the chunk (fewer rows, fewer fields); max_chars 3000 shows it whole.')


def golden_value():
    return {'module': 'example.exe', 'base': 0x140000000,
            'rows': [{'a': 0x7ff600001000 + i * 16, 'name': f'Obj_{i}', 'hp': i, 'tag': b'\x01\x02'}
                     for i in range(40)]}


def doc(out):
    return json.loads(out.text)


def test_digest_is_one_stable_json_document():
    out = render(envelope(golden_value()), max_chars=1600, session='s1')
    assert doc(out) == GOLDEN
    assert list(doc(out)) == ['status', 'digest']
    assert (out.cut, out.truncated, out.total, out.shown, out.chars) == (True, True, 40, 5, 2714)


def test_digest_ignores_key_order():
    value = golden_value()
    shuffled = dict(random.Random(1).sample(list(value.items()), len(value)))
    shuffled['rows'] = [dict(reversed(list(row.items()))) for row in value['rows']]
    assert doc(render(envelope(shuffled), max_chars=1600, session='s1')) == GOLDEN


def test_no_session_hint():
    out = doc(render(envelope(golden_value()), max_chars=1600))
    assert out['digest']['more'] == [NO_SESSION]


def test_a_tool_without_sessions_gives_its_own_hint():
    out = doc(render(envelope(golden_value()), max_chars=1600, more='page with view {limit}'))
    assert out['digest']['more'] == ['This tool keeps no session: page with view {limit}; max_chars 3000 shows it whole.']
    assert 'session name' not in json.dumps(out)


def test_cut_at_the_boundary():
    value = wire({'rows': list(range(100))})
    chars = len(render_value(value))
    exact = render(envelope(value), max_chars=chars)
    assert not exact.cut and exact.text == render_value(value) and exact.chars == chars
    over = render(envelope(value), max_chars=chars - 1)
    assert over.cut and doc(over)['status'].startswith(f'cut to a digest: the value is {chars} characters')


def test_zero_max_chars_never_cuts(rows):
    out = render(envelope(rows), max_chars=0)
    assert not out.cut and out.text == render_value(wire(rows))


def test_digest_fits_the_budget(rows):
    for max_chars in (2000, 5000, 25000):
        out = render(envelope({'rows': rows}), max_chars=max_chars, session='s')
        assert out.cut and len(out.text) <= max_chars
        assert out.shown > 0 and out.total == 3000
        assert len(doc(out)['digest']['rows']['first']) == out.shown


def test_big_array_default_budget(rows):
    out = render(envelope(rows), session='s')
    assert out.cut and len(out.text) <= 25000
    body = doc(out)['digest']
    assert any(line.startswith('value: array, 3000 entries, ') for line in body['shape'])
    assert any(line.startswith('value[].a: 3000 addr, ') for line in body['shape'])
    assert body['rows']['first'][0] == {'a': '0x7ff600001000', 'hp': 0, 'name': 'Obj_0'}
    assert body['rows']['of'] == 'value' and body['rows']['shown'] == out.shown
    assert 'return #last  -- count' in body['more']
    assert (f'return {{table.unpack(last, {out.shown + 1}, {2 * out.shown})}}'
            f'  -- rows {out.shown + 1} to {2 * out.shown}') in body['more']


def test_nested_tables_lead_to_the_main_list():
    value = {'data': {'inner': {'rows': list(range(2000)), 'n': 2000}}, 'ok': True}
    body = doc(render(envelope(value), max_chars=1000, session='t'))['digest']
    assert 'value.data.inner.rows: array, 2000 entries, 8891 chars' in body['shape']
    assert 'value.ok: bool, 4 chars = true' in body['shape']
    assert body['rows']['of'] == 'value.data.inner.rows'
    assert 'return #last.data.inner.rows  -- count' in body['more']


def test_a_small_map_of_scalars_shows_its_values():
    value = {'kinds': {'call': 3, 'lea': 1, 'jmp': 0}, 'rows': [{'name': f'r{i}'} for i in range(300)]}
    body = doc(render(envelope(value), max_chars=1500, session='s'))['digest']
    assert 'value.kinds: map, 3 entries, 26 chars = {"call":3,"jmp":0,"lea":1}' in body['shape']
    assert not any(line.startswith('value.kinds.') for line in body['shape'])


def test_map_with_int_keys():
    value = {i * 2: {'ptr': i} for i in range(1, 400)}
    out = render(envelope(value), max_chars=1500, session='s')
    body = doc(out)['digest']
    assert 'value[]: 399 map, 399 entries, 5715 chars' in body['shape']
    assert 'value[].ptr: 399 addr, 2523 chars' in body['shape']
    assert list(body['rows']['first'].items())[:2] == [('2', {'ptr': '0x1'}), ('4', {'ptr': '0x2'})]
    assert 'local n = 0 for _ in pairs(last) do n = n + 1 end return n  -- count' in body['more']
    assert out.total == 399


def test_wide_string_keyed_map_folds():
    value = {'by_name': {f'Name_{i:04}': i for i in range(500)}}
    body = doc(render(envelope(value), max_chars=2000, session='s'))['digest']
    assert any(line.startswith('value.by_name[]: 500 int, ') for line in body['shape'])
    assert not any('value.by_name.Name_0000' in line for line in body['shape'])
    assert body['rows']['first']['Name_0000'] == 0
    assert any('pairs(last.by_name)' in line for line in body['more'])


def test_odd_keys_in_lua_paths():
    value = {'my rows': {'end': list(range(3000))}}
    body = doc(render(envelope(value), max_chars=2000, session='s'))['digest']
    assert 'return #last["my rows"]["end"]  -- count' in body['more']


def test_one_row_larger_than_the_room_is_cut():
    value = [{'blob': 'y' * 5000}, {'blob': 'z'}]
    out = render(envelope(value), max_chars=2000, session='s')
    first = doc(out)['digest']['rows']['first']
    assert len(first) == 1 and first[0].endswith(' ...(row cut)') and out.shown == 1
    assert len(out.text) <= 2000


def test_bin_values_in_a_cut_result():
    value = [bytes([i]) * 1000 for i in range(50)]
    body = doc(render(envelope(value), max_chars=3000, session='s'))['digest']
    assert any(line.startswith('value[]: 50 bin, ') for line in body['shape'])
    assert body['rows']['first'][0].startswith('bin[1000] 00000000 ') and body['rows']['first'][0].endswith(' ...')


def test_long_text_root():
    out = render(envelope('x' * 5000), max_chars=1000, session='t')
    body = doc(out)['digest']
    assert body['text']['of'] == 5000 and body['text']['first'] == 'x' * body['text']['shown']
    assert any(line.startswith('return last:sub(') for line in body['more'])
    assert out.total is None and len(out.text) <= 1000


def test_the_shape_counts_the_characters_the_header_does():
    # A ref renders as its short text (ue:Class@0x...#index), so the shape counts that text, not its map.
    from reagentlive.budget.digest import Profile
    value = {'base': 0x140000000, 'rows': [
        {'name': f'Fn{i}', 'addr': 0x7FF600000000 + i, 'tag': b'\x01\x02', 7: i, 'gone': None,
         'ref': {'ref': [i, 0, 0x20A00000000 + i], 'kind': 'ue', 'class': 'Function'}} for i in range(50)]}
    assert Profile(value).chars == len(render_value(value))
    body = doc(render(envelope(value), max_chars=1200))
    head = body['digest']['chars']
    assert f'value: map, 2 entries, {head} chars' in body['digest']['shape']
    assert any(line.startswith('value.rows[].ref: 50 ref, ') for line in body['digest']['shape'])


def test_escaped_text_still_fits_the_budget():
    for text in ('\x01' * 20000, '"' * 20000):
        for max_chars in (1000, 3000):
            out = render(envelope(text), max_chars=max_chars, session='t')
            assert out.cut and len(out.text) <= max_chars, (repr(text[0]), max_chars, len(out.text))
            body = doc(out)['digest']['text']
            assert body['first'] == text[:body['shown']] and body['shown'] > 0
