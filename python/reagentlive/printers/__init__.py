"""Per-module renderers: how a module's ref kind reads in a result, and how that text reads back as an arg.

A ref is `{ref: [...], kind, ...}` on the wire. A printer turns it into short text the LLM can pass back,
and `parse_ref` turns that text into the ref value the module's `ue.ref`-style op takes again.
"""
from __future__ import annotations

from ..ue import printer as ue

PRINTERS = {'ue': ue.ref_text}
PARSERS = (ue.parse_ref,)


def ref_text(value) -> str | None:
    """A ref value as text, or None when it is no ref a printer knows."""
    if not isinstance(value, dict) or 'ref' not in value:
        return None
    printer = PRINTERS.get(value.get('kind'))
    return printer(value) if printer else None


def parse_ref(text: str):
    """A ref's text back as its ref value, or None."""
    for parse in PARSERS:
        value = parse(text)
        if value is not None:
            return value
    return None


__all__ = ['PRINTERS', 'parse_ref', 'ref_text']
