"""The snapshot cache, copy_image, copy_range and copy_ranges against the fake agent's windowed copies."""
import asyncio
import json
import os
import time

import msgpack
import pytest

from reagentlive.client import Client
from reagentlive.client.snapshot import (CAPTURE_FORMAT, COPY_IMAGE, COPY_RANGE, IMAGE_KEY, CopyFailed, SnapshotCache, copy_image,
                                         copy_range, copy_ranges, evict, read_capture, snapshot_name)

BASE, SIZE, STAMP = 0x7FF6_0000_0000, 3 * (1 << 20) + 12345, 0x5F00_0001
IMAGE = bytes((i * 7) & 0xFF for i in range(SIZE))
HOLE = (0x101000, 0x2000)   # rva, length: unreadable, zero in the bytes
WINDOW = 1 << 20


def window(offset, n):
    data = bytearray(IMAGE[offset:offset + n])
    unreadable = []
    start, length = HOLE
    lo, hi = max(offset, start), min(offset + n, start + length)
    if lo < hi:
        data[lo - offset:hi - offset] = bytes(hi - lo)
        unreadable = [BASE + lo, hi - lo]
    return bytes(data), unreadable


def serve_image(fake, changes_at=None, stamp=STAMP, delay=0.0):
    calls = []

    async def key(request, conn):
        calls.append(('key',))
        return {'module': 'game.exe', 'base': BASE, 'size': SIZE, 'timestamp': stamp}

    async def copy(request, conn):
        module, offset, n = request.args
        calls.append((offset, n, module, request.body.get('deadline', 0)))
        assert n <= request.body['max_bytes'] - 4096
        if delay:
            await asyncio.sleep(delay)
        data, unreadable = window(offset, n)
        now = stamp + 1 if changes_at is not None and offset >= changes_at else stamp
        return {'module': 'game.exe', 'base': BASE, 'size': SIZE, 'timestamp': now, 'offset': offset,
                'a': BASE + offset, 'n': n, 'bytes': data, 'unreadable': unreadable}
    fake.on(IMAGE_KEY, key)
    fake.on(COPY_IMAGE, copy)
    return calls


def copy(fake, directory, **options):
    options.setdefault('window', WINDOW)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            return await copy_image(client, 'game.exe', str(directory), **options)
    return asyncio.run(go())


def test_a_snapshot_is_the_flat_image_with_its_key_and_holes(fake, tmp_path):
    calls = serve_image(fake)
    snap = copy(fake, tmp_path)
    with open(snap.path, 'rb') as handle:
        data = handle.read()
    assert len(data) == SIZE and data == window(0, SIZE)[0]
    meta = json.loads(open(snap.meta_path, encoding='utf-8').read())
    assert meta['base'] == BASE and meta['size'] == SIZE and meta['timestamp'] == STAMP
    assert meta['unreadable'] == [[0x101000, 0x2000]]
    assert os.path.basename(snap.path) == f'game.exe-{STAMP:08x}-{SIZE:x}-{BASE:x}.img'
    assert sorted(offset for offset, *_ in calls[1:]) == list(range(0, SIZE, WINDOW))
    assert {module for _, _, module, _ in calls[1:]} == {BASE}
    assert snap.calls == 1 + 4 and snap.key == f'game.exe-{STAMP:08x}-{SIZE:x}'
    assert not [name for name in os.listdir(tmp_path) if name.startswith('.part-')]


def test_a_cache_miss_uses_one_mib_windows_at_the_default_deadline(fake, tmp_path):
    calls = serve_image(fake)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            return await SnapshotCache(str(tmp_path)).get(client, 'game.exe')

    snap = asyncio.run(go())
    assert snap.calls == 5
    windows = sorted(calls[1:])
    assert [(offset, n) for offset, n, _, _ in windows] == [
        (0, 1 << 20), (1 << 20, 1 << 20), (2 << 20, 1 << 20), (3 << 20, 12345)]
    assert {(module, deadline) for _, _, module, deadline in windows} == {(BASE, 0)}


def test_windows_go_several_at_once_and_land_in_order_of_offset(fake, tmp_path):
    serve_image(fake, delay=0.05)
    started = time.monotonic()
    snap = copy(fake, tmp_path, in_flight=4)
    took = time.monotonic() - started
    assert open(snap.path, 'rb').read() == window(0, SIZE)[0]
    assert took < 4 * 0.05 + 0.15   # four windows of 50 ms each, at once


def test_an_existing_snapshot_for_the_same_key_is_reused_by_another_client(fake, tmp_path):
    calls = serve_image(fake)
    first = copy(fake, tmp_path)
    stamp = os.stat(first.path).st_mtime_ns
    calls.clear()
    again = copy(fake, tmp_path)   # a second client process, or a later injection: a new connection
    assert again.reused and again.path == first.path and os.stat(first.path).st_mtime_ns == stamp
    assert again.unreadable == [(0x101000, 0x2000)]
    assert calls == [('key',)]   # the key alone, no window


def test_a_module_that_changes_mid_copy_leaves_no_file(fake, tmp_path):
    serve_image(fake, changes_at=2 << 20)
    with pytest.raises(CopyFailed, match='changed while it was copied'):
        copy(fake, tmp_path)
    assert os.listdir(tmp_path) == []


def test_two_clients_streaming_at_once_leave_one_valid_snapshot(fake, tmp_path):
    calls = serve_image(fake, delay=0.02)

    async def go():
        async def one():
            async with Client(fake.prefix, fake.pid, stall=5) as client:
                return await copy_image(client, 'game.exe', str(tmp_path), window=WINDOW)
        return await asyncio.gather(one(), one())
    a, b = asyncio.run(go())
    assert sum(1 for call in calls if call != ('key',)) == 8   # both streamed: neither waited on the other
    assert a.path == b.path
    assert sorted(os.listdir(tmp_path)) == sorted([os.path.basename(a.path), os.path.basename(a.meta_path)])
    assert open(a.path, 'rb').read() == window(0, SIZE)[0]
    assert json.load(open(a.meta_path, encoding='utf-8'))['unreadable'] == [[0x101000, 0x2000]]


def test_an_image_left_without_its_sidecar_is_an_orphan_and_streamed_again(fake, tmp_path, monkeypatch):
    from reagentlive.client import snapshot
    serve_image(fake)
    stem = tmp_path / snapshot_name('game.exe', STAMP, SIZE, BASE)
    (stem.parent / (stem.name + '.img')).write_bytes(b'cut')
    monkeypatch.setattr(snapshot, 'COMMIT_WAIT', 0.2)
    snap = copy(fake, tmp_path)
    assert not snap.reused and open(snap.path, 'rb').read() == window(0, SIZE)[0]


def test_a_third_snapshot_evicts_the_oldest_and_a_fixtures_snapshot_is_pinned(fake, tmp_path):
    cache_dir = tmp_path / 'snapshots'
    fixtures = tmp_path / 'fixtures'
    fixtures.mkdir()
    made = []

    async def go():
        cache = SnapshotCache(str(cache_dir), window=WINDOW)
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            for stamp in (STAMP, STAMP + 1, STAMP + 2):
                serve_image(fake, stamp=stamp)
                made.append(await cache.get(client, 'game.exe'))
                os.utime(made[-1].meta_path, (time.time() - 100 + len(made), time.time() - 100 + len(made)))
            assert not os.path.exists(made[0].path) and not os.path.exists(made[0].meta_path)
            assert all(os.path.exists(snap.path) for snap in made[1:])
            # The oldest kept one, used again, is now the newest: the next eviction takes the other.
            serve_image(fake, stamp=STAMP + 1)
            assert (await cache.get(client, 'game.exe')).reused
            write_fixture(fixtures, 'game.exe', STAMP + 3, SIZE, BASE)
            serve_image(fake, stamp=STAMP + 3)
            await cache.get(client, 'game.exe')
            serve_image(fake, stamp=STAMP + 4)
            await cache.get(client, 'game.exe')
    asyncio.run(go())
    kept = sorted(name for name in os.listdir(cache_dir) if name.endswith('.json'))
    assert kept == sorted(f'{snapshot_name("game.exe", stamp, SIZE, BASE)}.json' for stamp in
                          (STAMP + 1, STAMP + 3, STAMP + 4))   # STAMP + 3 pinned beside the newest two


def write_fixture(folder, module, stamp, size, base):
    meta = {'module': module, 'base': base, 'size': size, 'timestamp': stamp}
    (folder / f'{module}-{stamp:08x}-{size:x}.capture').write_bytes(
        msgpack.packb({'format': CAPTURE_FORMAT, 'meta': meta, 'ranges': [{'a': base, 'bytes': b'x' * 64}]}))


def test_a_fixture_pins_only_the_snapshot_at_its_base(tmp_path):
    # Each launch loads the image at a new base: same build, a new snapshot. Only the one the fixture was
    # captured at is pinned; the others count against keep like any.
    cache, fixtures = tmp_path / 'snapshots', tmp_path / 'fixtures'
    cache.mkdir()
    fixtures.mkdir()
    bases = [0x7FF6_0000_0000 + n * 0x1000_0000 for n in range(5)]
    for age, base in enumerate(bases):
        stem = cache / snapshot_name('game.exe', STAMP, SIZE, base)
        (stem.parent / (stem.name + '.img')).write_bytes(b'')
        (stem.parent / (stem.name + '.json')).write_text('{}')
        os.utime(stem.parent / (stem.name + '.json'), (age + 1, age + 1))
    write_fixture(fixtures, 'game.exe', STAMP, SIZE, bases[0])
    removed = evict(str(cache), 'game.exe', fixtures=str(fixtures))
    assert sorted(removed) == sorted(snapshot_name('game.exe', STAMP, SIZE, base) for base in bases[1:3])
    kept = sorted(name for name in os.listdir(cache) if name.endswith('.json'))
    assert kept == sorted(f'{snapshot_name("game.exe", STAMP, SIZE, base)}.json' for base in (bases[0], *bases[3:]))


def test_evict_leaves_other_modules_alone(tmp_path):
    for module, stamp in (('a.dll', 1), ('a.dll', 2), ('a.dll', 3), ('ab.dll', 1)):
        stem = tmp_path / snapshot_name(module, stamp, 0x1000, 0x10000)
        (stem.parent / (stem.name + '.img')).write_bytes(b'')
        (stem.parent / (stem.name + '.json')).write_text('{}')
        os.utime(stem.parent / (stem.name + '.json'), (stamp, stamp))
    assert evict(str(tmp_path), 'a.dll') == [snapshot_name('a.dll', 1, 0x1000, 0x10000)]
    assert len(os.listdir(tmp_path)) == 6


def test_copy_range_pipelines_windows_and_reports_unreadable(fake, tmp_path):
    async def copy_one(request, conn):
        a, n = request.args
        return {'a': a, 'n': n, 'bytes': bytes([a >> 20 & 0xFF]) * n, 'unreadable': [a, 16] if a == 0x200000 else []}
    fake.on(COPY_RANGE, copy_one)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            return await copy_range(client, 0x100000, 3 << 20, window=WINDOW)
    data, unreadable = asyncio.run(go())
    assert data == b'\x01' * WINDOW + b'\x02' * WINDOW + b'\x03' * WINDOW and unreadable == [(0x200000, 16)]


def test_copy_ranges_writes_one_capture(fake, tmp_path):
    async def copy_range_(request, conn):
        a, n = request.args
        return {'a': a, 'n': n, 'bytes': bytes([a & 0xFF]) * n, 'unreadable': [a, 16] if n > 100 else []}
    fake.on(COPY_RANGE, copy_range_)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            return await copy_ranges(client, [(0x1000, 64), (0x2000, (1 << 20) + 5)], str(tmp_path / 'cap.bin'),
                                     meta={'what': 'test'})
    summary = asyncio.run(go())
    assert summary['ranges'] == 3 and summary['bytes'] == 64 + (1 << 20) + 5 and summary['calls'] == 3
    capture = read_capture(summary['path'])
    assert capture['meta'] == {'what': 'test'}
    assert [r['a'] for r in capture['ranges']] == [0x1000, 0x2000, 0x2000 + (1 << 20)]
    assert capture['ranges'][1]['unreadable'] == [[0x2000, 16]]


def test_copy_ranges_leaves_out_what_the_target_cannot_read(fake, tmp_path):
    async def copy_range_(request, conn):
        a, n = request.args
        return {'a': a, 'n': n, 'bytes': b'\0' * n, 'unreadable': [a, n] if a == 0x20000 else []}
    fake.on(COPY_RANGE, copy_range_)

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5) as client:
            return await copy_ranges(client, [(0x20000, 0x2000, 'typed'), (0x7f0000001000, 64, 'object')],
                                     str(tmp_path / 'cap.bin'))
    summary = asyncio.run(go())
    assert summary['ranges'] == 1 and summary['empty'] == 1
    capture = read_capture(summary['path'])
    assert [(r['a'], r['what']) for r in capture['ranges']] == [(0x7f0000001000, 'object')]
