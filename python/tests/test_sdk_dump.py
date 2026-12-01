"""Tests for the SDK dump (export.dump_sdk, the sdk_dump tool and sdk-dump verb): its rows against
export_layout's, the per-build file, the merge on a re-run, one file per state, the atomic publish, the
missing game-thread tick, and the IDA layout reader opening the file."""
import asyncio
import json
import os
import sys

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from fake_agent import Error
from reagentlive import export
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.client.connection import CallFailed
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.verbs import Tools

IDA_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'ida'))
if IDA_ROOT not in sys.path:
    sys.path.insert(0, IDA_ROOT)
import reagentlive_ida as rl_ida  # noqa: E402

KEY = {'module': 'Game.exe', 'base': 0x140000000, 'size': 0x10000, 'timestamp': 42}
EXTRA_TYPE_KEYS = {'path', 'package', 'flags'}
EXTRA_FIELD_KEYS = {'path', 'array_dim', 'flags', 'meta_class', 'underlying'}


def _field(name, type_, offset, size, **more):
    return {'name': name, 'type': type_, 'offset': offset, 'size': size, 'dim': 1, 'flags': 0x4, **more}


def _thing_fields():
    # Unsorted on purpose: the file sorts by offset.
    return [
        _field('Where', 'StructProperty', 0x38, 8, struct='Pair'),
        _field('Speed', 'FloatProperty', 0x30, 4),
        _field('bLive', 'BoolProperty', 0x34, 1, mask=2),
        _field('bArmed', 'BoolProperty', 0x34, 1, mask=1),
        _field('Mode', 'ByteProperty', 0x35, 1, enum='EMode'),
        _field('Role', 'EnumProperty', 0x36, 2, enum='ERole', underlying='UInt16Property'),
        _field('Kind', 'ClassProperty', 0x60, 8, **{'class': 'Item', 'meta_class': 'Item'}),
        _field('Slots', 'IntProperty', 0x68, 8, dim=2),
        _field('Items', 'ArrayProperty', 0x40, 16, inner={'type': 'ObjectProperty', 'size': 8, 'class': 'Item'}),
        _field('Roles', 'MapProperty', 0x50, 0x10, inner={'type': 'NameProperty', 'size': 8},
               value={'type': 'EnumProperty', 'size': 2, 'enum': 'ERole'}, stride=24, value_offset=8),
    ]


def _world():
    """The descriptors a page gives, by type path: classes, structs and enums."""
    types = [
        {'path': '/Script/Game.Thing', 'name': 'Thing', 'package': '/Script/Game', 'kind': 'class', 'super': 'Base',
         'size': 0x70, 'flags': 0x1, 'fields': _thing_fields()},
        {'path': '/Script/Game.Base', 'name': 'Base', 'package': '/Script/Game', 'kind': 'class', 'size': 0x28,
         'flags': 0x1, 'fields': [_field('Owner', 'ObjectProperty', 0x20, 8, **{'class': 'Base'})]},
        {'path': '/Script/Game.Pair', 'name': 'Pair', 'package': '/Script/Game', 'kind': 'struct', 'size': 8,
         'flags': 0x1, 'fields': [_field('A', 'IntProperty', 0, 4), _field('B', 'FloatProperty', 4, 4)]},
        {'path': '/Script/Game.Item', 'name': 'Item', 'package': '/Script/Game', 'kind': 'class', 'super': 'Base',
         'size': 0x30, 'flags': 0x1, 'fields': []},
    ]
    enums = [
        {'path': '/Script/Game.EMode', 'name': 'EMode', 'package': '/Script/Game', 'flags': 0x1,
         'entries': [{'name': 'EMode::Off', 'value': 0}, {'name': 'EMode::On', 'value': 2}]},
        {'path': '/Script/Game.ERole', 'name': 'ERole', 'package': '/Script/Game', 'flags': 0x1,
         'entries': [{'name': 'ERole::None', 'value': 0}, {'name': 'ERole::Admin', 'value': 1}]},
    ]
    return types, enums


def _serve(fake, types, enums, *, per_page=2, unreadable=(), reverse=False):
    """The fake agent answers the dump: the build key, a tick, then pages of per_page owners."""
    owners = [('type', t) for t in types] + [('enum', e) for e in enums]
    if reverse:
        owners.reverse()
    pages = []

    async def key(request, conn):
        return KEY

    async def tick(request, conn):
        return 1000

    async def page(request, conn):
        after, max_rows = request.args
        pages.append((after, max_rows))
        chunk = owners[after:after + per_page]
        out = {'types': [o for k, o in chunk if k == 'type'], 'enums': [o for k, o in chunk if k == 'enum'],
               'unreadable': list(unreadable) if after == 0 else []}
        if after + per_page < len(owners):
            out['after'] = after + per_page
        return out

    fake.on(export.MODULE_KEY_CHUNK, key)
    fake.on(export.SDK_TICK_CHUNK, tick)
    fake.on(export.SDK_PAGE_CHUNK, page)
    return pages


def _dump(fake, **options):
    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.dump_sdk(client, **options)
    return asyncio.run(go())


def _rows(path):
    with open(path, encoding='utf-8') as handle:
        return [json.loads(line) for line in handle.read().splitlines()]


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv('REAGENTLIVE_HOME', str(tmp_path / 'home'))
    return tmp_path / 'home'


def test_the_dump_is_export_layouts_rows_plus_path_in_the_builds_file(fake, home, tmp_path):
    types, enums = _world()
    pages = _serve(fake, types, enums, unreadable=['/Script/Game.Broken'])
    summary = _dump(fake)
    path = str(home / 'sdk' / 'game.exe-0000002a-10000.jsonl')
    assert summary['path'] == path == export.sdk_path('Game.exe', 42, 0x10000)
    assert (summary['types'], summary['fields'], summary['enums']) == (4, 13, 2)
    assert (summary['added'], summary['replaced'], summary['kept']) == (19, 0, 0)
    assert summary['unreadable'] == 1 and summary['unreadable_owners'] == ['/Script/Game.Broken']
    assert summary['pages'] == 3 and [after for after, _ in pages] == [0, 2, 4]
    assert all(rows == export.SDK_PAGE_ROWS for _, rows in pages)
    assert isinstance(summary['elapsed_s'], float)
    assert not [name for name in os.listdir(home / 'sdk') if name.startswith('.part-')]

    rows = _rows(path)
    assert all(isinstance(row.get('path'), str) for row in rows)
    by_path = {row['path']: row for row in rows}
    assert by_path['/Script/Game.Thing'] == {'kind': 'class', 'name': 'Thing', 'size': '0x70', 'super': 'Base',
                                             'path': '/Script/Game.Thing', 'package': '/Script/Game', 'flags': 1}
    kind = by_path['/Script/Game.Thing:Kind']
    assert kind['class'] == 'Item' and kind['meta_class'] == 'Item'
    assert by_path['/Script/Game.Thing:Slots']['array_dim'] == 2
    assert by_path['/Script/Game.Thing:Role']['underlying'] == 'UInt16Property'
    assert by_path['/Script/Game.Thing:bLive']['bool_mask'] == 2
    # Fields follow their type, by offset (bools of one byte by mask).
    thing = [row['field'] for row in rows if row.get('owner') == 'Thing']
    assert thing == ['Speed', 'bArmed', 'bLive', 'Mode', 'Role', 'Where', 'Items', 'Roles', 'Kind', 'Slots']
    # Enums: size and underlying type from the fields holding them.
    assert by_path['/Script/Game.EMode']['size'] == 1 and by_path['/Script/Game.EMode']['underlying'] == 'ByteProperty'
    assert by_path['/Script/Game.ERole']['size'] == 2 and by_path['/Script/Game.ERole']['underlying'] == 'UInt16Property'
    assert by_path['/Script/Game.ERole']['values'] == [['ERole::None', 0], ['ERole::Admin', 1]]

    # export_layout of the same types writes the same rows, less the dump's extra keys.
    layout_db = {t['name']: {'found': 'type', 'kind': t['kind'], 'name': t['name'], 'size': t['size'],
                             'super': t.get('super'), 'fields': t['fields']} for t in types}
    enum_db = {e['name']: e['entries'] for e in enums}

    async def layout_types(request, conn):
        names, _ = request.args
        return [layout_db.get(n) or {'found': False, 'name': n} for n in names]

    async def layout_enums(request, conn):
        names, = request.args
        return [{'found': True, 'name': n, 'entries': enum_db[n]} for n in names]

    fake.on(export.LAYOUT_TYPES_CHUNK, layout_types)
    fake.on(export.LAYOUT_ENUMS_CHUNK, layout_enums)
    layout_path = tmp_path / 'layout.jsonl'

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.export_layout(client, str(layout_path), sorted(layout_db), closure=0)
    asyncio.run(go())
    layout = _rows(layout_path)

    def plain(row):
        extra = EXTRA_FIELD_KEYS if row['kind'] == 'field' else EXTRA_TYPE_KEYS | {'underlying'}
        return {k: v for k, v in row.items() if k not in extra}

    def key(row):
        return json.dumps(row, sort_keys=True)
    assert sorted(map(key, map(plain, rows))) == sorted(map(key, layout))

    # The IDA layout reader opens the dump as it opens an export_layout file.
    classes, ida_enums, report = rl_ida.layouts(open(path, encoding='utf-8'))
    assert report['lines_skipped'] == []
    assert set(classes) == {'Thing', 'Base', 'Pair', 'Item'} and set(ida_enums) == {'EMode', 'ERole'}
    assert classes['Thing']['fields'][0]['path'] == '/Script/Game.Thing:Speed'   # extra keys pass through
    text, decl = rl_ida.declarations(classes, ida_enums)
    assert 'struct Thing : Base {' in text and 'enum EMode Mode;' in text
    assert 'enum ERole : unsigned __int16' in text
    assert decl['skipped'] == []


def test_a_rerun_merges_keeping_unseen_replacing_seen_and_adding_new(fake, home):
    types, enums = _world()
    _serve(fake, types, enums)
    first = _dump(fake)
    before = {row['path']: row for row in _rows(first['path'])}

    # The second dump: Thing lost Slots and Speed moved; Base and EMode are not loaded now; Extra is new.
    thing = dict(types[0], fields=[f for f in _thing_fields() if f['name'] != 'Slots'])
    thing['fields'] = [dict(f, offset=0x3c) if f['name'] == 'Speed' else f for f in thing['fields']]
    extra = {'path': '/Game/Mods/BP_Extra.BP_Extra_C', 'name': 'BP_Extra_C', 'package': '/Game/Mods/BP_Extra',
             'kind': 'class', 'super': 'Thing', 'size': 0x80, 'flags': 0, 'fields': [_field('Ammo', 'IntProperty', 0x70, 4)]}
    _serve(fake, [thing, types[2], types[3], extra], [enums[1]])
    second = _dump(fake)
    after = {row['path']: row for row in _rows(second['path'])}

    assert second['path'] == first['path']
    assert second['added'] == 2                   # BP_Extra_C and its field
    assert second['kept'] == 3                    # Base, its field, EMode
    assert second['removed'] == 1                 # Thing:Slots, gone from a type seen again
    assert second['replaced'] == len(before) - 3 - 1
    assert set(after) == (set(before) - {'/Script/Game.Thing:Slots'}) | {'/Game/Mods/BP_Extra.BP_Extra_C',
                                                                         '/Game/Mods/BP_Extra.BP_Extra_C:Ammo'}
    assert after['/Script/Game.Thing:Speed']['offset'] == '0x3c'
    assert after['/Script/Game.Base'] == before['/Script/Game.Base']
    assert after['/Script/Game.EMode'] == before['/Script/Game.EMode']   # kept, its size still found
    assert (second['types'], second['fields'], second['enums']) == (5, 13, 2)


def test_one_state_dumps_to_one_file_and_a_failed_write_leaves_the_old_one(fake, home, monkeypatch):
    types, enums = _world()
    _serve(fake, types, enums, per_page=1)
    path = _dump(fake)['path']
    with open(path, 'rb') as handle:
        first = handle.read()
    os.remove(path)
    _serve(fake, types, enums, per_page=3, reverse=True)   # another table order and paging
    _dump(fake)
    with open(path, 'rb') as handle:
        assert handle.read() == first
    _dump(fake)                                            # a re-run over its own file
    with open(path, 'rb') as handle:
        assert handle.read() == first

    def broken(src, dst):
        raise OSError('disk full')
    monkeypatch.setattr(export.os, 'replace', broken)
    _serve(fake, types[:1], [], per_page=1)
    with pytest.raises(CallFailed, match='cannot write'):
        _dump(fake)
    with open(path, 'rb') as handle:
        assert handle.read() == first
    assert sorted(os.listdir(home / 'sdk')) == [os.path.basename(path)]   # the temp file is gone


def test_a_page_killed_at_its_deadline_is_read_again_a_bounded_number_of_times(fake, home):
    types, enums = _world()
    pages = _serve(fake, types, enums)
    serve_page = fake.handlers[export.SDK_PAGE_CHUNK]
    kills = {2: 2}   # page from slot 2: killed twice, then read

    async def stalls(request, conn):
        after = request.args[0]
        if kills.get(after):
            kills[after] -= 1
            pages.append((after, None))
            return Error('limit', 'deadline (4000 us)')
        return await serve_page(request, conn)
    fake.on(export.SDK_PAGE_CHUNK, stalls)
    summary = _dump(fake)
    assert summary['pages'] == 3 and summary['retried'] == 2 and summary['types'] == 4
    assert [after for after, _ in pages] == [0, 2, 2, 2, 4]

    kills[2] = export.SDK_PAGE_RETRIES + 1   # one more than the retries: the error stands
    with pytest.raises(CallFailed, match=r'deadline \(4000 us\)') as info:
        _dump(fake)
    assert info.value.kind == 'limit'

    async def too_big(request, conn):
        pages.append((request.args[0], 'big'))
        return Error('limit', 'result is 17000000 bytes, past max_bytes')
    fake.on(export.SDK_PAGE_CHUNK, too_big)
    del pages[:]
    with pytest.raises(CallFailed, match='max_bytes'):
        _dump(fake)
    assert pages == [(0, 'big')]   # only a deadline kill is retried


def test_no_game_thread_tick_is_a_clear_error(fake, home):
    async def key(request, conn):
        return KEY

    async def none_yet(request, conn):
        return Error('unavailable', 'ue.count: no engine tick has run yet (the game thread has not ticked)')

    async def stalled(request, conn):
        await asyncio.sleep(30)

    fake.on(export.MODULE_KEY_CHUNK, key)
    fake.on(export.SDK_TICK_CHUNK, none_yet)
    with pytest.raises(CallFailed, match='no game-thread tick') as info:
        _dump(fake)
    assert info.value.kind == 'unavailable' and 'none has run yet' in info.value.message
    fake.on(export.SDK_TICK_CHUNK, stalled)
    with pytest.raises(CallFailed, match='no game-thread tick') as info:
        _dump(fake, timeout=0.5)
    assert 'none within 0.5 s' in info.value.message
    assert not os.path.exists(home / 'sdk')


def test_the_cli_verb_and_the_mcp_tool(fake, home, capsys):
    types, enums = _world()
    _serve(fake, types, enums)
    argv = ['sdk-dump', '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '']
    assert cli_main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['types'] == 4 and out['path'].endswith('game.exe-0000002a-10000.jsonl')

    async def body(mcp):
        listed = {tool.name: tool for tool in (await mcp.list_tools()).tools}
        return listed, await mcp.call_tool('sdk_dump', {}), await mcp.call_tool('sdk_dump', {'file': 'x'})

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Tools(client, CallLog('', client='mcp')), read_only=True)
        try:
            async with McpClient(server) as mcp:
                return await body(mcp)
        finally:
            await client.close()
    listed, done, bad = asyncio.run(go())
    assert 'sdk_dump' in listed and not listed['sdk_dump'].annotations.read_only_hint
    assert not listed['sdk_dump'].annotations.destructive_hint
    assert not done.is_error
    value = result_of(done.content[0].text)
    assert value['replaced'] == 19 and value['added'] == 0 and value['kept'] == 0
    assert bad.is_error and 'unknown argument' in error_of(bad.content[0].text)['message']
