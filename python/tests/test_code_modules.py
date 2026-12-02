from types import SimpleNamespace

import pytest

from reagentlive.client.connection import CallFailed
from reagentlive.code.verbs import _page, _view, explain_near, explain_stop, explain_walk, lift_note, outside_note, touched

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
    assert 'stays unreadable until the game itself runs code there' in notices[0]
    assert 'live read fails the same way' in notices[0]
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


def test_a_guessed_walk_names_the_likeliest_start():
    notices = []
    explain_walk({'bounds': 'walk', 'address': '0x140001250', 'start_sure': 'guess',
                  'piece': {'start': '0x1400010a0', 'end': '0x140001287'}}, {}, notices)
    assert 'The likeliest start walking back is 0x1400010a0' in notices[0]
    # Right after a return, off the 16-byte grid: no piece, but the aligned start is named as likelier.
    notices = []
    explain_walk({'bounds': 'walk', 'address': '0x14000109d', 'start_sure': 'guess'}, {}, notices)
    assert 'aligned prologue a few bytes on is likelier' in notices[0]


def test_a_kept_start_says_why():
    for sure, why in (('called', 'a call targets it'), ('given', 'start says so')):
        notices = []
        explain_walk({'bounds': 'walk', 'address': '0x140001139', 'start_sure': sure}, {}, notices)
        assert why in notices[0] and 'never walked back' in notices[0]
