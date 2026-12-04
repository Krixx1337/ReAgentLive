"""Values as results show them and as arguments take them back, for every frontend (the budget, the client, the
names, the code tools):

- `ref_text` / `parse_ref`: a ref value `{ref: [index, serial, address], kind: "ue", class}` reads as
  `ue:<class>@0x<address>#<index>` (`:<serial>` after the index when it is not 0), and that text passed back in
  `args` becomes the ref value again, which the agent's ref ops take. The class is a hint for the reader; the
  slot, serial and address are what the agent checks.
- `number`: the one reader of every address, size and count an argument gives.
"""
from __future__ import annotations

import re

U64 = (1 << 64) - 1
_TEXT = re.compile(r'ue:([^@\s]*)@0x([0-9a-fA-F]{1,16})#(\d{1,10})(?::(-?\d{1,10}))?')


def ref_text(value) -> str | None:
    """A `ue` ref value as its short text, which the LLM can pass back; None for anything else."""
    if not isinstance(value, dict) or value.get('kind') != 'ue':
        return None
    ref = value.get('ref')
    if not (isinstance(ref, (list, tuple)) and len(ref) == 3 and all(isinstance(v, int) and not isinstance(v, bool)
                                                                       for v in ref)):
        return None
    index, serial, address = ref
    cls = value.get('class')
    cls = cls if isinstance(cls, str) and cls and not any(c in cls for c in '@ \t\n') else '?'
    return f'ue:{cls}@0x{address & U64:x}#{index}' + (f':{serial}' if serial else '')


def parse_ref(text: str) -> dict | None:
    match = _TEXT.fullmatch(text)
    if not match:
        return None
    cls, address, index, serial = match.groups()
    return {'ref': [int(index), int(serial or 0), int(address, 16)], 'kind': 'ue', 'class': cls}


def number(value) -> int | None:
    """An integer, a float that is a whole number (some JSON writers send integers so), or decimal or "0x..."
    text (spaces around it ignored, and one pair of double quotes: some MCP clients pass a union-typed argument's
    text with the quotes it was written with); None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        try:
            return int(text, 16) if text[:2].lower() == '0x' else int(text, 10)
        except ValueError:
            return None
    return None


__all__ = ['number', 'parse_ref', 'ref_text']
