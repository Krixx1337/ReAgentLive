from types import SimpleNamespace

import pytest

from reagentlive.client.connection import CallFailed
from reagentlive.values import number
from reagentlive.code.verbs import (_page, _view, address_of, explain_before, explain_holes, explain_near, explain_stop,
                                    explain_bounds, explain_thunks, explain_unread, fit_rows, lift_note, outside_note, parse_live, touched)

MODULES = [{'name': 'Game.exe', 'base': 0x140000000, 'size': 0x1000000},
           {'name': 'kernel32.dll', 'base': 0x7ff800000000, 'size': 0x100000}]


def test_a_named_module_is_found_in_any_case():
    assert touched('xrefs', {'addr': '0x140001000', 'module': 'KERNEL32.DLL'}, MODULES) == MODULES


def test_an_unknown_module_lists_the_loaded_ones():
    with pytest.raises(CallFailed) as raised:
        touched('disasm', {'addr': {'module': 'nope.dll', 'rva': 16}}, MODULES)
    assert raised.value.kind == 'module'
    assert "no loaded module named 'nope.dll'" in str(raised.value)
    assert 'Game.exe, kernel32.dll' in str(raised.value)
    with pytest.raises(CallFailed):
        touched('xrefs', {'addr': '0x140001000', 'module': 'nope.dll'}, MODULES)


def test_a_touches_page_past_max_chars_keeps_the_rows_that_fit_with_a_row_cursor():
    from reagentlive.budget.render import DEFAULT_OPTIONS
    rows = [{'function': {'start': hex(0x140001000 + i * 0x100)}, 'uses': ['x' * 400]} for i in range(13)]
    value = _page({'rows': rows, 'total': 13}, *_view({'cursor': 2}, 'touches'))
    notices = []
    fitted = fit_rows('touches', value, 2, 3000, DEFAULT_OPTIONS, notices)
    kept = len(fitted['rows'])
    assert 0 < kept < 11 and fitted['next_cursor'] == 2 + kept and fitted['total_rows'] == 13
    assert notices[0].startswith(f"touches: {kept} of the page's 11 rows fit max_chars 3000")
    assert f'view: {{cursor: {2 + kept}}}' in notices[0]
    # Within the budget, or no budget: unchanged.
    assert fit_rows('touches', value, 2, 0, DEFAULT_OPTIONS, []) is value
    assert fit_rows('touches', value, 2, 10**6, DEFAULT_OPTIONS, []) is value
    # A touches row cursor is no address either.
    assert touched('touches', {'addr': '0x140001000', 'offsets': [8], 'view': {'cursor': 5}}, MODULES) == MODULES[:1]


def test_no_module_named_defaults_to_the_main_one():
    assert touched('disp-scan', {'offsets': [16]}, MODULES) == MODULES[:1]


def test_vcalls_reads_the_main_module_and_the_vtable_module_and_pages_its_rows():
    assert touched('vcalls', {'slot': 128}, MODULES) == MODULES[:1]
    assert touched('vcalls', {'slot': 128, 'vtable': '0x7ff800001000'}, MODULES) == MODULES
    # A row cursor is no address.
    assert touched('vcalls', {'slot': 1, 'view': {'cursor': 64}}, MODULES) == MODULES[:1]
    rows = [{'address': hex(0x140001000 + i)} for i in range(70)]
    page = _page({'rows': rows, 'ranks': {'virtual': 70}}, *_view({'limit': 64}, 'vcalls'))
    assert len(page['rows']) == 64 and page['next_cursor'] == 64 and page['total_rows'] == 70
    with pytest.raises(CallFailed) as raised:
        _view({'start': 1}, 'vcalls')
    assert 'vcalls: view takes' in str(raised.value)


def test_a_note_leads_the_notices():
    notices = ['snapshot copied']
    value = {'note': 'most code in this range has no exception-table entry', 'rows': []}
    lift_note('disp-scan', value, notices)
    assert notices[0].startswith('disp_scan: most code') and 'note' not in value

SNAP = SimpleNamespace(base=0x140000000, size=0x1000000, unreadable=[(0x2000, 0x1000)])
NO_ACCESS = 'unreadable: page no-access in the target (e.g. packed code), when its snapshot was copied'


def test_an_address_in_no_module_names_the_main_range_and_an_rva_reading():
    note = outside_note(0x6c04, 0x6c04, MODULES)
    assert note.startswith('0x6c04 is in no loaded module (the main one, Game.exe, spans 0x140000000..0x141000000)')
    assert '"rva": "0x6c04"' in note
    # "0x" before decimal digits: the digits read as decimal are an RVA.
    note = outside_note(0x113263, '0x113263', MODULES)
    assert 'read as decimal (113263) are 0x1ba6f' in note
    assert 'an RVA of' not in outside_note(0x7ff900000000, '0x7ff900000000', MODULES)


def test_a_no_access_stop_says_the_page_stays_unreadable_and_what_to_read_instead():
    notices = []
    explain_stop({'stop': NO_ACCESS, 'end': {'address': '0x140002010'}, 'rows': [{}]}, [SNAP], None, notices,
                 MODULES)
    assert len(notices) == 1
    assert 'still was at the check this call made' in notices[0]
    assert 'stays so until the game itself runs code there' in notices[0]
    assert 'callers or callees on readable pages' in notices[0] and 'script' in notices[0]
    # The live read of it failed too: said plainly, with the same way around.
    notices = []
    explain_stop({'stop': 'unreadable', 'end': {'address': '0x140002010'}, 'rows': []}, [SNAP],
                 [['0x140002000', 0x1000]], notices, MODULES)
    assert 'the live read of that page failed too' in notices[0]


def test_an_undecodable_stop_outside_every_module_says_so_once():
    notices = []
    explain_stop({'stop': 'undecodable', 'end': {'address': '0x6c04'}, 'rows': []}, [SNAP], None, notices,
                 MODULES, 0x6c04)
    assert len(notices) == 1 and 'is in no loaded module' in notices[0]
    notices = [outside_note(0x6c04, 0x6c04, MODULES) + '; reading live bytes from the target']
    explain_stop({'stop': 'undecodable', 'end': {'address': '0x6c04'}, 'rows': []}, [SNAP], None, notices,
                 MODULES, 0x6c04)
    assert len(notices) == 1
    # Inside a module an undecodable stop is plain code: no notice.
    notices = []
    explain_stop({'stop': 'undecodable', 'end': {'address': '0x140001000'}, 'rows': [{}]}, [SNAP], None, notices,
                 MODULES)
    assert notices == []


def test_xrefs_with_near_starts_names_them():
    notices = []
    explain_near({'address': '0x140001098', 'rows': [],
                  'near_starts': [{'address': '0x1400010a0', 'distance': 8, 'calls': 1, 'jumps': 0}]}, notices)
    assert '0x1400010a0 (+8: 1 calls, 0 jumps)' in notices[0]
    notices = []
    explain_near({'address': '0x140001098', 'rows': []}, notices)
    assert notices == []


def test_operands_landing_just_before_point_at_the_start():
    notices = ['snapshot']
    explain_before({'address': '0x140009001', 'rows': [],
                    'starts_before': [{'address': '0x140009000', 'before': 1, 'hits': 3}]}, notices)
    assert notices[0].startswith('xrefs: lea or mov operands land just before 0x140009001, at 0x140009000 (3 hits, '
                                 '1 byte before)')
    assert 'loose' in notices[0] and notices[1] == 'snapshot'
    # With rows it comes after them.
    notices = ['snapshot']
    explain_before({'address': '0x140009001', 'rows': [{}],
                    'starts_before': [{'address': '0x140009000', 'before': 1, 'hits': 1}]}, notices)
    assert notices[0] == 'snapshot' and '(1 hit, 1 byte before)' in notices[1]


def test_a_hole_and_an_address_inside_are_said_first():
    notices = ['snapshot']
    explain_bounds({'bounds': 'analysis', 'address': '0x140001240', 'inside': '0x140001250',
                    'function': {'start': '0x140001240', 'end': '0x140001287', 'start_sure': 'called',
                                 'coverage': 'incomplete', 'coverage_why': 'a block runs into a snapshot hole'}},
                   {}, notices)
    assert notices[0].startswith('disasm whole at 0x140001240 (bounds analysis): the function touches a snapshot hole')
    assert notices[1].startswith('disasm whole: 0x140001250 lies inside the function at 0x140001240 (bounds '
                                 'analysis, start_sure called)')
    assert 'view {cursor: "0x140001250"}' in notices[1] and notices[2] == 'snapshot'
    # A start the analysis found, every byte readable, asked at the start: start_sure says it all, no notice.
    notices = []
    explain_bounds({'bounds': 'analysis', 'address': '0x140001240',
                    'function': {'start': '0x140001240', 'end': '0x140001287', 'start_sure': 'pointer'}}, {}, notices)
    assert notices == []
    # A page asked with view.cursor gets none.
    explain_bounds({'bounds': 'unplaced', 'address': '0x140001240'}, {'view': {'cursor': 1}}, notices)
    assert notices == []


def test_far_chunks_of_a_pdata_listing_are_named():
    notices = []
    explain_bounds({'bounds': 'pdata', 'address': '0x140001000', 'rows': [],
                    'chunks': [{'start': '0x140009000', 'end': '0x140009040'}]}, {}, notices)
    assert notices[0].startswith('disasm whole at 0x140001000: the function has far chunks')
    assert '0x140009000..0x140009040' in notices[0] and 'view {cursor: start}' in notices[0]
    # A save's chunks are the ones it wrote: no notice.
    notices = []
    explain_bounds({'bounds': 'pdata', 'address': '0x140001000', 'saved': 'f.txt',
                    'chunks': [{'start': '0x140009000', 'end': '0x140009040', 'rows': 3}]}, {}, notices)
    assert notices == []


def test_an_unplaced_listing_says_it_claims_no_function():
    notices = []
    explain_bounds({'bounds': 'unplaced', 'address': '0x140001139', 'stop': 'flow end'}, {}, notices)
    assert notices[0].startswith('disasm whole at 0x140001139 (bounds unplaced): no function could be placed')
    assert 'where the code analysed from it ends' in notices[0] and "not a function's" in notices[0]
    notices = []
    explain_bounds({'bounds': 'unplaced', 'address': '0x140001139', 'stop': 'walk end'}, {}, notices)
    assert 'the first end no forward branch passes' in notices[0]


def test_every_address_form_reads_the_same_and_a_refusal_shows_what_it_got():
    at = 0x140001230
    for given in (at, '0x140001230', ' 0x140001230 ', '0X140001230', float(at), str(at),
                  {'module': 'Game.exe', 'rva': '0x1230'}, {'module': 'base', 'rva': 0x1230},
                  {'base': '0x140000000', 'offset': '0x1230'}, {'base': {'module': 'Game.exe', 'rva': 0}, 'offset': 0x1230}):
        assert address_of(given, MODULES) == at, given
    for bad in ('0x14zz', 1.5, True, None, {'module': 'Game.exe'}, {'rva': 3}):
        with pytest.raises(CallFailed) as raised:
            address_of(bad, MODULES)
        assert 'got' in str(raised.value) or 'no loaded module' in str(raised.value)
    with pytest.raises(CallFailed, match='past the image of Game.exe'):
        address_of({'module': 'Game.exe', 'rva': 0x2000000}, MODULES)
    assert number('0x40000') == 0x40000 and number(' 64 ') == 64 and number(2.0) == 2 and number('x') is None
    assert number('"0x100000"') == 0x100000   # a client's union-typed text with its quotes


def test_live_ranges_take_every_address_form():
    assert parse_live([[{'module': 'Game.exe', 'rva': '0x2000'}, '0x1000'], {'address': '0x140003000', 'length': 16},
                       [{'base': 0x140000000, 'offset': 0x4000}, 8.0]], MODULES) == \
        [(0x140002000, 0x1000), (0x140003000, 16), (0x140004000, 8)]
    with pytest.raises(CallFailed, match='above 0'):
        parse_live([['0x140002000', 0]], MODULES)
    with pytest.raises(CallFailed, match='a list'):
        parse_live('0x140002000', MODULES)


def test_a_scan_over_snapshot_holes_says_so_and_points_on():
    notices = []
    explain_holes('xrefs', {'rows': [], 'holes': {'bytes': 3 << 20, 'ranges': 12,
                                                    'first': [{'address': '0x140010000', 'length': 4096}]}}, notices)
    assert len(notices) == 1 and '3.00 MiB' in notices[0] and '0x140010000' in notices[0]
    assert 'no rows is not proof of none' in notices[0] and 'rl.fetch' in notices[0]
    notices = []
    explain_holes('xrefs', {'rows': []}, notices)
    assert notices == []


def test_calls_through_stubs_are_named_and_unknown_stubs_point_to_ida():
    notices = []
    value = {'rows': [{'kind': 'call', 'via': '0x140000010'}, {'kind': 'lea'}],
             'thunks': {'stubs': 9, 'unresolved': 2, 'reaching': [{'address': '0x140000010'}], 'reads': ['0x10']}}
    explain_thunks(value, notices)
    assert 'reads' not in value['thunks']   # the client's live round, not the reader's
    assert len(notices) == 2
    assert '1 jump stubs lead to it (0x140000010); 1 rows are calls or jumps through one' in notices[0]
    assert '2 of the 9 jump stubs' in notices[1] and 'IDA' in notices[1]


def test_a_later_page_reads_the_kept_answer_only_while_its_query_and_snapshots_stand(tmp_path):
    import asyncio

    from reagentlive.code.verbs import CodeTools
    from reagentlive.log import CallLog

    sidecar = tmp_path / 'game.json'
    sidecar.write_text('{}', encoding='utf-8')
    snap = SimpleNamespace(meta_path=str(sidecar), module='Game.exe', path=str(tmp_path / 'game.img'))
    modules = [{'name': 'Game.exe', 'base': 0x140000000, 'size': 0x1000000, 'timestamp': 1}]
    tools = CodeTools(SimpleNamespace(view=None, pid=7, connection=None), CallLog(path=''), helper=object(),
                      cache=object())
    scans = []

    async def value(chunk, args=None):
        return [dict(m) for m in modules]

    async def request(verb, args, live, notices, timeout, pieces=None):
        scans.append(verb)
        tools.last_snapshots = [snap]
        return {'ok': True, 'value': {'rows': [{'address': f'0x{n:x}'} for n in range(6)]}}
    tools._value, tools._request = value, request

    def page(cursor=0, live=None):
        view = {'limit': 2, **({'cursor': cursor} if cursor else {})}
        asyncio.run(tools.call('touches', {'addr': '0x140001000', 'offsets': [8], 'view': view}, live=live))
        return len(scans)

    assert page() == 1 and page(2) == 1             # the second page reads the first one's answer
    sidecar.write_text('{"filled": 1}', encoding='utf-8')   # a refresh rewrote the snapshot's sidecar
    assert page(4) == 2 and page(2) == 2
    modules[0]['timestamp'] = 2                     # a new build under the same name, base and size
    assert page(2) == 3
    live = ['0x140002000:0x10']                     # live bytes may change between pages: never kept
    assert page(live=live) == 4 and page(2, live=live) == 5


def test_unread_jumps_are_named_with_their_reasons():
    notices = []
    explain_unread({'jumps_unread': [{'jump': '0x140001010', 'reason': 'no_table'},
                                     {'jump': '0x140001020', 'reason': 'table_in_hole'}]}, notices)
    assert notices[0].startswith('disasm: 0x140001010 (no_table), 0x140001020 (table_in_hole): indirect jumps')
    rows = [{'jump': f'0x14000{i:04x}', 'reason': 'no_table'} for i in range(16)]
    notices = []
    explain_unread({'jumps_unread': rows, 'jumps_unread_more': 3}, notices)
    assert '(+15 more)' in notices[0]
    notices = []
    explain_unread({'rows': []}, notices)
    assert notices == []
