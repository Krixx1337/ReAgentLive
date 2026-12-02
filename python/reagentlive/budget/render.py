"""A decoded result value as the LLM reads it: compact JSON with addresses as hex
strings, bytes as a capped hex dump, a module's refs as their printer's text
(engines.py), map keys sorted and absent values left out.

The input is what `msgpack.unpackb(data, raw=False, strict_map_key=False)` returns:
None, bool, int, float, str, bytes, list, dict (any hashable keys) and
`msgpack.ExtType`. Nothing here imports msgpack; an ext value is read by its
`code` and `data` attributes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from ..engines import ref_text

U64 = (1 << 64) - 1
DEFAULT_BIN_CAP = 256
DEFAULT_TICK_BUDGET_US = 4000

# An integer is an address (or an RVA) when its key names one: it prints as hex text.
ADDRESS_KEYS = frozenset({'a', 'addr', 'address', 'ptr', 'pointer', 'base', 'vtable', 'vt', 'rva'})
ADDRESS_SUFFIXES = ('_addr', '_address', '_ptr', '_pointer', '_vtable', '_rva', '_base')
# A list under one of these keys holds addresses (mem.search's hits); a single integer there is a count.
ADDRESS_LIST_KEYS = frozenset({'hits'})


@dataclass(frozen=True)
class Options:
    """How values render; one per host. `tick_budget_us` comes from the host's status."""
    bin_cap: int = DEFAULT_BIN_CAP
    address_keys: frozenset[str] = ADDRESS_KEYS
    address_suffixes: tuple[str, ...] = ADDRESS_SUFFIXES
    address_list_keys: frozenset[str] = ADDRESS_LIST_KEYS
    tick_budget_us: int = DEFAULT_TICK_BUDGET_US

    def is_address_key(self, key, value=None) -> bool:
        """A string key naming an address, or a list of them (`addrs`, `vtables`, `addresses`; `hits` when
        `value` is a list)."""
        if not isinstance(key, str):
            return False
        key = key.lower()
        if key in self.address_list_keys:
            return isinstance(value, (list, tuple))
        for name in (key, key[:-1] if key.endswith('s') else '', key[:-2] if key.endswith('es') else ''):
            if (name == key or len(name) > 1) and (name in self.address_keys or name.endswith(self.address_suffixes)):
                return True
        return False


DEFAULT_OPTIONS = Options()


def hex_address(value: int) -> str:
    """An address as the LLM reads it: masked to unsigned 64-bit, lower-case hex."""
    return f'0x{value & U64:x}'


def hex_bytes(data: bytes, cap: int, prefix: str = 'bin') -> str:
    """`bin[N] 4d5a9000 03000000 ...`: groups of four bytes, at most `cap` bytes, then ` ...`."""
    shown = bytes(data[:cap]).hex()
    groups = ' '.join(shown[i:i + 8] for i in range(0, len(shown), 8))
    text = f'{prefix}[{len(data)}]' + (f' {groups}' if groups else '')
    return text + (' ...' if len(data) > cap else '')


def is_ext(value) -> bool:
    return hasattr(value, 'code') and hasattr(value, 'data') and isinstance(getattr(value, 'data'), bytes)


def kind(value, address: bool = False) -> str:
    """The value's type as the digest names it."""
    if value is None:
        return 'nil'
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, int):
        return 'addr' if address else 'int'
    if isinstance(value, float):
        return 'float'
    if isinstance(value, str):
        return 'str'
    if isinstance(value, (bytes, bytearray, memoryview)):
        return 'bin'
    if is_ext(value):
        return 'ext'
    if isinstance(value, (list, tuple)):
        return 'array'
    if isinstance(value, dict):
        return 'ref' if ref_text(value) is not None else 'map'
    return type(value).__name__


def _key_rank(key):
    """Display order: numbers, then booleans, then strings, then bytes, then anything else."""
    if isinstance(key, bool):
        return (1, int(key), '')
    if isinstance(key, (int, float)):
        return (0, key, '')
    if isinstance(key, str):
        return (2, 0, key)
    if isinstance(key, (bytes, bytearray)):
        return (3, 0, bytes(key).hex())
    return (4, 0, repr(key))


def _key_text(key, options: Options) -> str:
    if isinstance(key, bool):
        return 'true' if key else 'false'
    if isinstance(key, (int, float)):
        return repr(key)
    if isinstance(key, str):
        return key
    if isinstance(key, (bytes, bytearray)):
        return hex_bytes(bytes(key), options.bin_cap)
    return repr(key)


def entries(value: dict, options: Options = DEFAULT_OPTIONS):
    """A map's entries in display order, absent (None) values left out:
    (original key, display key, value). A string key that reads like another
    key's display text (the string "1" beside the integer 1) is shown quoted."""
    items = sorted(((k, v) for k, v in value.items() if v is not None), key=lambda kv: _key_rank(kv[0]))
    texts = [_key_text(k, options) for k, _ in items]
    taken = {t for (k, _), t in zip(items, texts) if not isinstance(k, str)}
    return [(k, json.dumps(t, ensure_ascii=False) if isinstance(k, str) and t in taken else t, v)
            for (k, v), t in zip(items, texts)]


def display(value, options: Options = DEFAULT_OPTIONS, address: bool = False):
    """The value as plain JSON data. `address`: integers here are addresses."""
    if value is None or isinstance(value, (bool, float, str)):
        return value
    if isinstance(value, int):
        return hex_address(value) if address else value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return hex_bytes(bytes(value), options.bin_cap)
    if is_ext(value):
        return hex_bytes(value.data, options.bin_cap, f'ext{value.code}')
    if isinstance(value, (list, tuple)):
        return [display(v, options, address) for v in value]
    if isinstance(value, dict):
        text = ref_text(value)   # a module's ref: its engine printer's short text (engines.py)
        if text is not None:
            return text
        return {shown: display(v, options, options.is_address_key(k, v)) for k, shown, v in entries(value, options)}
    return str(value)


def dumps(data) -> str:
    """Display data as compact JSON text."""
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def render_value(value, options: Options = DEFAULT_OPTIONS, address: bool = False) -> str:
    """A decoded value as the LLM reads it, uncut."""
    return dumps(display(value, options, address))
