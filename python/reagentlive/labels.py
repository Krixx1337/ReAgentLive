"""Labels file rows, as every reader takes them: the exports (ue/export.py), the code tools (code/verbs.py), the IDA
store (ida_store.py) and IDA's side (reagentlive_ida.labels). Plain Python, standard library only.

A labels file is JSON lines `{module, module_size, timestamp, rva ("0x..."), name, kind, ...}`; one file holds
several builds. Where two rows name one address the kind ranks them: `user`, `global`, `exec`, `interface`, then
the rest (`vtable` and any other).
"""
from __future__ import annotations

import json

RANK = {'user': 0, 'global': 1, 'exec': 2, 'interface': 3}


def rank(kind) -> int:
    """A kind's rank: lower wins an address."""
    return RANK.get(kind, len(RANK))


def parse(line: str) -> dict | None:
    """One line as its row (a JSON object), or None (blank, malformed or not an object)."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def rva(value) -> int | None:
    """A row's rva as a number: an integer, or "0x..." (or decimal) text; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return None


def of_build(row: dict, module: str | None, module_size: int, timestamp: int) -> bool:
    """Whether a row belongs to one build: its image size and timestamp, and its module (any case) unless
    `module` is None."""
    if row.get('module_size') != module_size or row.get('timestamp') != timestamp:
        return False
    return module is None or (isinstance(row.get('module'), str) and row['module'].lower() == module.lower())


def best(rows: list[dict]) -> list[dict]:
    """One row per address (each row's `rva` a number), the best-ranked kind's (the first of equals), sorted by
    address."""
    out: dict[int, dict] = {}
    for row in rows:
        kept = out.get(row['rva'])
        if kept is None or rank(row['kind']) < rank(kept['kind']):
            out[row['rva']] = row
    return [out[at] for at in sorted(out)]


__all__ = ['RANK', 'best', 'of_build', 'parse', 'rank', 'rva']
