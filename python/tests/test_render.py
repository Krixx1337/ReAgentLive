import math

import msgpack

from conftest import wire
from reagentlive.budget import Options, Profile, display, render_value

I64_MIN, I64_MAX, U64_MAX = -(1 << 63), (1 << 63) - 1, (1 << 64) - 1


def test_negative_address_is_masked_to_unsigned():
    assert display(wire({'a': -1})) == {'a': '0xffffffffffffffff'}
    assert display(wire({'addr': I64_MIN})) == {'addr': '0x8000000000000000'}


def test_int64_extremes():
    value = wire({'addr': I64_MAX, 'ptr': U64_MAX, 'count': I64_MAX, 'low': I64_MIN, 'neg': -1})
    assert display(value) == {'addr': '0x7fffffffffffffff', 'count': I64_MAX, 'low': I64_MIN, 'neg': -1,
                              'ptr': '0xffffffffffffffff'}


def test_address_keys():
    value = wire({'base': 0x140000000, 'vtable_addr': 16, 'object_ptr': 255, 'vtables': [1, -2],
                  'addresses': [[0x10]], 'class': 3, 'as': 4, 'hp': 5})
    assert display(value) == {'addresses': [['0x10']], 'as': 4, 'base': '0x140000000', 'class': 3, 'hp': 5,
                              'object_ptr': '0xff', 'vtable_addr': '0x10', 'vtables': ['0x1', '0xfffffffffffffffe']}


def test_rva_and_base_keys_print_as_hex():
    value = wire({'rva': 0x190ca50, 'pe_rva': 26266192, 'module_base': 0x140000000, 'rvas': [16], 'size': 16})
    assert display(value) == {'module_base': '0x140000000', 'pe_rva': '0x190ca50', 'rva': '0x190ca50',
                              'rvas': ['0x10'], 'size': 16}


def test_a_hits_list_prints_as_hex_and_a_hits_count_stays_a_number():
    assert display(wire({'hits': [0x7ff600001000, 16], 'done': True})) == {'done': True,
                                                                            'hits': ['0x7ff600001000', '0x10']}
    assert display(wire({'hits': 3})) == {'hits': 3}
    plain = Options(address_keys=frozenset(), address_suffixes=(), address_list_keys=frozenset())
    assert display(wire({'hits': [16]}), plain) == {'hits': [16]}


def test_address_flag_stops_at_a_nested_map():
    assert display(wire({'addr': {'x': 1, 'ptr': 2}})) == {'addr': {'ptr': '0x2', 'x': 1}}


def test_address_keys_are_options():
    options = Options(address_keys=frozenset({'start'}), address_suffixes=())
    assert display(wire({'start': 16, 'addr': 16}), options) == {'addr': 16, 'start': '0x10'}


def test_top_level_integer_is_decimal():
    assert render_value(wire(-1)) == '-1'


def test_bin_short_and_empty():
    assert display(wire({'b': b'MZ\x90\x00\x03'})) == {'b': 'bin[5] 4d5a9000 03'}
    assert render_value(wire(b'')) == '"bin[0]"'


def test_bin_capped_then_length():
    text = display(wire(bytes(range(256)) * 2))
    assert text.startswith('bin[512] 00010203 04050607 ')
    assert text.endswith('fcfdfeff ...')
    assert len(text.split(' ')) == 1 + 64 + 1
    assert display(wire(b'\x01\x02\x03'), Options(bin_cap=2)) == 'bin[3] 0102 ...'


def test_bytes_that_are_valid_text_stay_bin():
    assert display(wire({'b': b'abc'})) == {'b': 'bin[3] 616263'}


def test_map_keys_sorted_ints_numerically_then_strings():
    value = wire({10: 'x', 2: 'y', 'y': 1, 'x': 2, -1: 'z'})
    assert render_value(value) == '{"-1":"z","2":"y","10":"x","x":2,"y":1}'


def test_string_key_colliding_with_an_int_key_is_quoted():
    assert render_value(wire({1: 'int', '1': 'str'})) == '{"1":"int","\\"1\\"":"str"}'


def test_absent_values_omitted():
    assert render_value({'x': None, 'y': 1}) == '{"y":1}'


def test_names_as_utf8():
    assert render_value(wire({'name': 'Größe_日本'})) == '{"name":"Größe_日本"}'


def test_ext_and_nan():
    assert display(wire(msgpack.ExtType(5, b'\xff'))) == 'ext5[1] ff'
    assert render_value(wire({'f': math.nan, 'g': -math.inf})) == '{"f":NaN,"g":-Infinity}'


def test_profile_chars_match_rendering():
    value = wire({'rows': [{'a': -i, 'name': 'ü' * i, 'b': bytes(i)} for i in range(40)],
                  'sparse': {i * 3: [i, {'ptr': i}] for i in range(50)}, 'n': None, 'f': 1.5, 't': True,
                  'wide': {f'k{i}': i for i in range(40)}, 'e': [], 'm': {}})
    assert Profile(value).chars == len(render_value(value))
