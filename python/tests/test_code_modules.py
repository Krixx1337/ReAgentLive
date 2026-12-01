import pytest

from reagentlive.client.connection import CallFailed
from reagentlive.code.verbs import touched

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
