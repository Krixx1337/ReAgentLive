"""A test fixture for the `ue` tests: the captured image (the internal design notes).

`capture_fixture` runs `scripts/ue/capture.lua` on a live agent whose `ue` module is ready (an engine
tick), copies the ranges it names into one capture file (`copy_ranges`) and the main image into a
snapshot beside it (`copy_image`):

    <root>/fixtures/<module>-<timestamp>-<size>.capture
    <root>/snapshots/<module>-<timestamp>-<size>-<base>.img (+ .json)

`<root>` defaults to the data folder (`reagentlive/paths.py`: `REAGENTLIVE_HOME`, else
`%USERPROFILE%\\.reagentlive`), where the image child looks too. `python -m reagentlive capture` runs it.
"""
from __future__ import annotations

import datetime as dt
import os

from ..paths import home
from .snapshot import CopyFailed, _value, copy_image, copy_ranges

SCRIPT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'ue',
                                       'capture.lua'))
MAIN_MODULE = 'local m = mem.modules()[1]\nreturn {name = m.name, base = m.base, size = m.size}'


def default_root() -> str:
    return home()


def merge(ranges):
    """Overlapping or touching (a, n, what) ranges as one, their whats joined."""
    out = []
    for a, n, what in sorted(ranges):
        if out and a <= out[-1][0] + out[-1][1]:
            end = max(out[-1][0] + out[-1][1], a + n)
            out[-1] = (out[-1][0], end - out[-1][0], out[-1][2] if what in out[-1][2] else out[-1][2] + '+' + what)
        else:
            out.append((a, n, what))
    return out


async def capture_fixture(client, root: str | None = None, *, sample: int = 2000, timeout: float = 600.0) -> dict:
    """Captures the fixture; returns {capture, snapshot, ranges, bytes, unreadable_bytes, empty}. Raises
    CopyFailed."""
    root = root or default_root()
    main = _value(await client.run(chunk=MAIN_MODULE, timeout=10))
    found = _value(await client.run(file=SCRIPT, args=[sample], timeout=timeout, max_bytes=64 << 20))
    ranges = merge([(a & 0xFFFFFFFFFFFFFFFF, n, what) for a, n, what in found['ranges']])
    snapshot = await copy_image(client, main['base'], os.path.join(root, 'snapshots'), timeout=timeout)
    name = f"{main['name']}-{snapshot.timestamp:08x}-{main['size']:x}.capture"
    path = os.path.join(root, 'fixtures', name)
    summary = await copy_ranges(client, ranges, path, window=1 << 20,
                                meta={'module': main['name'], 'base': main['base'], 'size': main['size'],
                                      'timestamp': snapshot.timestamp, 'layout': found['layout'],
                                      'objects': found['count'],
                                      'taken': dt.datetime.now().astimezone().isoformat()})
    return {'capture': os.path.realpath(path), 'snapshot': os.path.realpath(snapshot.path), 'ranges': summary['ranges'],
            'bytes': summary['bytes'], 'unreadable_bytes': summary['unreadable_bytes'], 'empty': summary['empty']}


__all__ = ['CopyFailed', 'SCRIPT', 'capture_fixture', 'default_root', 'merge']
