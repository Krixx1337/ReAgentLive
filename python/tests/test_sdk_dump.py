"""Tests for the SDK dump (export.dump_sdk, the sdk_dump tool and sdk-dump verb): its rows against
export_layout's, the per-build file, the merge on a re-run, one file per state, the atomic publish, the
missing game-thread tick, the globals row, function rows and their merge, and the IDA layout reader opening
the file."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from fake_agent import Error
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.client.connection import CallFailed
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.ue import export
from reagentlive.verbs import Tools
from reagentlive.verbs.targets import Pool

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


def _globals(world=0x5a0008):
    """What the walker gives for the four globals: all found in the image, GWorld at `world`."""
    return {'module': 'Game.exe',
            'GObjects': {'status': 'found', 'rva': 0x5b1010, 'what': 'FChunkedFixedUObjectArray', 'how': 'table'},
            'GNames': {'status': 'found', 'rva': 0x5c0000, 'what': 'FNamePool', 'how': 'pool'},
            'GWorld': {'status': 'found', 'rva': world, 'what': 'UWorld*', 'how': 'search'},
            'GEngine': {'status': 'found', 'rva': 0x5a0010, 'what': 'UEngine*', 'how': 'search'},
            'ProcessEvent': {'status': 'found', 'rva': 0x1430e70, 'slot': 0x4c, 'check': True, 'vtables': 3550,
                             'agree': 3415, 'others': [{'rva': 0x2a1c0, 'vtables': 135}], 'what': 'pe',
                             'how': 'vtable'},
            'EngineVersion': {'status': 'found', 'version': '5.3.2-29314046+++UE5+Release-5.3', 'major': 5,
                              'minor': 3, 'patch': 2, 'changelist': 29314046, 'licensee': False,
                              'branch': '++UE5+Release-5.3', 'rva': 0x5a2000, 'count': 2, 'how': 'branch'}}


def _serve(fake, types, enums, *, per_page=2, unreadable=(), reverse=False, found_globals=None):
    """The fake agent answers the dump: the build key, a tick, pages of per_page owners, then the globals. A
    page asked for no functions gives none (types without a functions key never had any walked)."""
    owners = [('type', t) for t in types] + [('enum', e) for e in enums]
    if reverse:
        owners.reverse()
    pages = []

    async def key(request, conn):
        return KEY

    async def tick(request, conn):
        return 1000

    async def page(request, conn):
        after, max_rows, functions = request.args
        pages.append((after, max_rows))
        chunk = owners[after:after + per_page]
        listed = [o if functions else {k: v for k, v in o.items() if not k.startswith('functions')}
                  for k_, o in chunk if k_ == 'type']
        out = {'types': listed, 'enums': [o for k, o in chunk if k == 'enum'],
               'unreadable': list(unreadable) if after == 0 else []}
        if after + per_page < len(owners):
            out['after'] = after + per_page
        return out

    async def globals_(request, conn):
        return found_globals if found_globals is not None else _globals()

    fake.on(export.MODULE_KEY_CHUNK, key)
    fake.on(export.SDK_TICK_CHUNK, tick)
    fake.on(export.SDK_PAGE_CHUNK, page)
    fake.on(export.SDK_GLOBALS_CHUNK, globals_)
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
    # The globals row comes first: RVAs as hex text, keyed to the build as label rows are.
    assert rows[0] == {'kind': 'globals', 'path': '/globals', 'module': 'Game.exe', 'module_size': 0x10000,
                       'timestamp': 42,
                       'GObjects': {'status': 'found', 'rva': '0x5b1010', 'what': 'FChunkedFixedUObjectArray',
                                    'how': 'table'},
                       'GNames': {'status': 'found', 'rva': '0x5c0000', 'what': 'FNamePool', 'how': 'pool'},
                       'GWorld': {'status': 'found', 'rva': '0x5a0008', 'what': 'UWorld*', 'how': 'search'},
                       'GEngine': {'status': 'found', 'rva': '0x5a0010', 'what': 'UEngine*', 'how': 'search'},
                       'ProcessEvent': {'status': 'found', 'rva': '0x1430e70', 'slot': 0x4c, 'check': True,
                                        'vtables': 3550, 'agree': 3415,
                                        'others': [{'rva': '0x2a1c0', 'vtables': 135}], 'what': 'pe',
                                        'how': 'vtable'},
                       'EngineVersion': {'status': 'found', 'version': '5.3.2-29314046+++UE5+Release-5.3',
                                         'major': 5, 'minor': 3, 'patch': 2, 'changelist': 29314046,
                                         'licensee': False, 'branch': '++UE5+Release-5.3', 'rva': '0x5a2000',
                                         'count': 2, 'how': 'branch'}}
    assert summary['globals'] == {'GObjects': '0x5b1010', 'GNames': '0x5c0000', 'GWorld': '0x5a0008',
                                  'GEngine': '0x5a0010', 'ProcessEvent': '0x1430e70',
                                  'EngineVersion': '5.3.2-29314046+++UE5+Release-5.3'}
    assert 'globals_error' not in summary
    rows = rows[1:]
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
    assert report['globals'] == by_path['/globals']   # the globals row is no type and no skipped line
    named, skipped = rl_ida.global_names(report['globals'], {'module_size': 0x10000, 'timestamp': 42, 'base': 0x140000000})
    assert named == [(0x1405b1010, 'GObjects'), (0x1405c0000, 'GNames'), (0x1405a0008, 'GWorld'),
                     (0x1405a0010, 'GEngine'), (0x141430e70, 'ProcessEvent')] and skipped == []
    named, skipped = rl_ida.global_names(report['globals'], {'module_size': 0x10000, 'timestamp': 43, 'base': 0})
    assert named == [] and len(skipped) == 5                 # another build: names nothing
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
    assert second['replaced'] == len(before) - 1 - 3 - 1   # less the globals row, kept, removed
    assert set(after) == (set(before) - {'/Script/Game.Thing:Slots'}) | {'/Game/Mods/BP_Extra.BP_Extra_C',
                                                                         '/Game/Mods/BP_Extra.BP_Extra_C:Ammo'}
    assert after['/Script/Game.Thing:Speed']['offset'] == '0x3c'
    assert after['/Script/Game.Base'] == before['/Script/Game.Base']
    assert after['/Script/Game.EMode'] == before['/Script/Game.EMode']   # kept, its size still found
    assert (second['types'], second['fields'], second['enums']) == (5, 13, 2)


def test_a_caller_file_is_written_fresh_never_merged_and_the_builds_file_is_left_alone(fake, home, tmp_path):
    types, enums = _world()
    _serve(fake, types, enums)
    builds = _dump(fake)
    kept = Path(builds['path']).read_bytes()
    _serve(fake, [types[2]], [])   # one type loaded now
    target = tmp_path / 'mine' / 'sdk.jsonl'
    target.parent.mkdir()
    target.write_text('{"path": "/Script/Old.Stale", "kind": "class"}\n', encoding='utf-8')
    fresh = _dump(fake, file=str(target))
    assert fresh['path'] == str(target) and fresh['merged'] is False
    assert fresh['kept'] == 0 and fresh['types'] == 1 and fresh['enums'] == 0
    paths = {row.get('path') for row in _rows(target)}
    assert '/Script/Old.Stale' not in paths and types[2]['path'] in paths
    assert Path(builds['path']).read_bytes() == kept and builds['merged'] is True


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


def test_a_page_killed_by_the_hang_guard_is_read_again_a_bounded_number_of_times(fake, home):
    types, enums = _world()
    pages = _serve(fake, types, enums)
    serve_page = fake.handlers[export.SDK_PAGE_CHUNK]
    kills = {2: 2}   # page from slot 2: killed twice, then read

    async def stalls(request, conn):
        after = request.args[0]
        if kills.get(after):
            kills[after] -= 1
            pages.append((after, None))
            return Error('limit', 'hang guard: 500 ms of Lua on one tick without a yield')
        return await serve_page(request, conn)
    fake.on(export.SDK_PAGE_CHUNK, stalls)
    summary = _dump(fake)
    assert summary['pages'] == 3 and summary['retried'] == 2 and summary['types'] == 4
    assert [after for after, _ in pages] == [0, 2, 2, 2, 4]

    kills[2] = export.SDK_PAGE_RETRIES + 1   # one more than the retries: the error stands
    with pytest.raises(CallFailed, match=r'hang guard: 500 ms') as info:
        _dump(fake)
    assert info.value.kind == 'limit'

    async def too_big(request, conn):
        pages.append((request.args[0], 'big'))
        return Error('limit', 'result is 17000000 bytes, past max_bytes')
    fake.on(export.SDK_PAGE_CHUNK, too_big)
    del pages[:]
    with pytest.raises(CallFailed, match='max_bytes'):
        _dump(fake)
    assert pages == [(0, 'big')]   # only a hang guard kill is retried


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
    argv = ['tool', 'sdk_dump', '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '']
    assert cli_main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['types'] == 4 and out['path'].endswith('game.exe-0000002a-10000.jsonl')

    async def body(mcp):
        listed = {tool.name: tool for tool in (await mcp.list_tools()).tools}
        return listed, await mcp.call_tool('sdk_dump', {}), await mcp.call_tool('sdk_dump', {'out': 'x'})

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), read_only=True)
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


def test_the_globals_row_is_replaced_whole_by_a_rerun_and_kept_when_the_call_fails(fake, home):
    types, enums = _world()
    _serve(fake, types, enums)
    path = _dump(fake)['path']
    _serve(fake, types, enums, found_globals=_globals(world=0x5a0020))
    second = _dump(fake)
    rows = _rows(path)
    assert [row['kind'] for row in rows].count('globals') == 1
    assert rows[0]['GWorld']['rva'] == '0x5a0020' and second['globals']['GWorld'] == '0x5a0020'
    assert second['replaced'] == 19 and second['added'] == 0   # type rows only: the globals row is apart

    # A failed globals call keeps the pages' work and the old row; the result says why.
    async def broken(request, conn):
        return Error('runtime', 'mem.search: boom')
    fake.on(export.SDK_GLOBALS_CHUNK, broken)
    third = _dump(fake)
    assert third['types'] == 4 and third['globals']['GWorld'] == '0x5a0020'
    assert third['globals_error'] == 'runtime: mem.search: boom; the file keeps its old globals row'
    assert _rows(path)[0] == rows[0]

    # A hang guard kill is read again, as a page is.
    kills = [2]

    async def stalls(request, conn):
        if kills[0]:
            kills[0] -= 1
            return Error('limit', 'hang guard: 500 ms of Lua on one tick without a yield')
        return _globals(world=0x5a0030)
    fake.on(export.SDK_GLOBALS_CHUNK, stalls)
    fourth = _dump(fake)
    assert fourth['retried'] == 2 and fourth['globals']['GWorld'] == '0x5a0030'


def test_ambiguous_not_found_unavailable_and_another_module_shapes(fake, home):
    types, enums = _world()
    walker = {
        'GObjects': {'status': 'found', 'rva': 0x1010, 'module': 'Core.dll', 'what': 'w', 'how': 'h'},
        'GNames': {'status': 'outside', 'address': 0x7ff000001000, 'what': 'w', 'how': 'h; in no loaded module'},
        'GWorld': {'status': 'ambiguous', 'count': 9, 'more': True, 'candidates': [0x5a0008, 0x5a0010],
                   'what': 'w', 'how': 'h'},
        # GEngine missing: the walker gave nothing
    }
    _serve(fake, types, enums, found_globals=walker)
    summary = _dump(fake)
    row = _rows(summary['path'])[0]
    assert row['GObjects'] == {'status': 'found', 'rva': '0x1010', 'module': 'Core.dll', 'what': 'w', 'how': 'h'}
    assert row['GNames'] == {'status': 'outside', 'address': '0x7ff000001000', 'what': 'w', 'how': 'h; in no loaded module'}
    assert row['GWorld'] == {'status': 'ambiguous', 'count': 9, 'more': True, 'candidates': ['0x5a0008', '0x5a0010'],
                             'what': 'w', 'how': 'h'}
    assert row['GEngine'] == {'status': 'unavailable', 'how': 'the walker gave nothing'}
    assert row['EngineVersion'] == {'status': 'unavailable', 'how': 'the walker gave nothing'}
    assert summary['globals'] == {'GObjects': 'Core.dll+0x1010', 'GNames': 'outside', 'GWorld': 'ambiguous (9 slots)',
                                  'GEngine': 'unavailable', 'ProcessEvent': 'unavailable',
                                  'EngineVersion': 'unavailable'}

    _serve(fake, types, enums, found_globals=dict(walker, EngineVersion={'status': 'branch_only',
                                                                         'branch': '++UE5+Release-5.3', 'how': 'h'}))
    assert _dump(fake)['globals']['EngineVersion'] == 'branch_only: ++UE5+Release-5.3'

    _serve(fake, types, enums, found_globals=dict(walker, GWorld={'status': 'not_found', 'what': 'w', 'how': 'h'}))
    row = _rows(_dump(fake)['path'])[0]
    assert row['GWorld'] == {'status': 'not_found', 'what': 'w', 'how': 'h'}
    named, skipped = rl_ida.global_names(row, {'module_size': 0x10000, 'timestamp': 42, 'base': 0x140000000})
    assert named == [] and skipped == ['GObjects: in Core.dll, not this image', 'GNames: outside',
                                       'GWorld: not_found', 'GEngine: unavailable', 'ProcessEvent: unavailable']



def _fire(**more):
    """A function as a page gives it: Fire(Where, Times&) -> bool, its exec entry in the image."""
    return {'name': 'Fire', 'flags': 0x20401, 'parms_size': 24, 'return_offset': 16, 'exec': {'rva': 0x1234},
            'params': [_field('Where', 'StructProperty', 0, 8, struct='Pair', flags=0x82),
                       _field('Times', 'IntProperty', 12, 4, flags=0x8000180),
                       _field('ReturnValue', 'BoolProperty', 16, 1, mask=0xff, flags=0x580)], **more}


def _with_functions():
    """_world with Thing's functions (Fire, Reset with no parameters and its exec in another module, Spin with
    its exec in no module) and Base's (none)."""
    types, enums = _world()
    types[0] = dict(types[0], functions=[
        _fire(),
        {'name': 'Reset', 'flags': 0x400, 'parms_size': 0, 'exec': {'rva': 0x10, 'module': 'Core.dll'},
         'params': {}},
        {'name': 'Spin', 'flags': 0x400, 'parms_size': 0, 'exec': {'address': 0x7ff000002000}, 'params': {}}])
    types[1] = dict(types[1], functions={})
    return types, enums


def test_function_rows_follow_their_type_and_the_ida_reader_skips_them(fake, home):
    types, enums = _with_functions()
    _serve(fake, types, enums)
    summary = _dump(fake)
    assert summary['functions'] == 3 and summary['added'] == 22   # 19 rows before, 3 functions
    rows = _rows(summary['path'])
    kinds = [(row['kind'], row.get('name') or row.get('field')) for row in rows if row.get('owner') == 'Thing']
    assert kinds[-3:] == [('function', 'Fire'), ('function', 'Reset'), ('function', 'Spin')]   # after the fields
    at = [row['path'] for row in rows].index('/Script/Game.Thing')
    assert [row['kind'] for row in rows[at:at + 14]] == ['class'] + ['field'] * 10 + ['function'] * 3
    by_path = {row['path']: row for row in rows if row['kind'] == 'function'}
    assert by_path['/Script/Game.Thing:Fire'] == {
        'kind': 'function', 'owner': 'Thing', 'name': 'Fire', 'path': '/Script/Game.Thing:Fire', 'flags': 0x20401,
        'exec': '0x1234', 'parms_size': 24, 'return_offset': '0x10', 'params': [
            {'name': 'Where', 'offset': '0x0', 'size': 8, 'type': 'StructProperty', 'struct': 'Pair', 'flags': 0x82},
            {'name': 'Times', 'offset': '0xc', 'size': 4, 'type': 'IntProperty', 'flags': 0x8000180},
            {'name': 'ReturnValue', 'offset': '0x10', 'size': 1, 'type': 'BoolProperty', 'bool_mask': 0xff,
             'flags': 0x580}]}
    reset = by_path['/Script/Game.Thing:Reset']
    assert reset['exec'] == '0x10' and reset['exec_module'] == 'Core.dll' and reset['params'] == []
    assert 'return_offset' not in reset
    spin = by_path['/Script/Game.Thing:Spin']
    assert spin['exec_addr'] == '0x7ff000002000' and 'exec' not in spin

    classes, _, report = rl_ida.layouts(open(summary['path'], encoding='utf-8'))
    assert report['lines_skipped'] == [] and report['functions_skipped'] == 3
    assert [f['field'] for f in classes['Thing']['fields']][0] == 'Speed'   # no function became a field


def test_a_type_seen_again_replaces_its_functions_unless_they_were_not_read(fake, home):
    types, enums = _with_functions()
    _serve(fake, types, enums)
    path = _dump(fake)['path']

    # Fire lost a parameter, Reset and Spin are gone, Aim is new.
    thing = dict(types[0], functions=[_fire(params=[]), {'name': 'Aim', 'flags': 0x400, 'parms_size': 0,
                                                         'params': {}}])
    _serve(fake, [thing] + types[1:], enums)
    second = _dump(fake)
    fns = {row['name']: row for row in _rows(path) if row['kind'] == 'function'}
    assert set(fns) == {'Fire', 'Aim'} and fns['Fire']['params'] == [] and 'exec' not in fns['Aim']
    assert second['removed'] == 2 and second['added'] == 1 and second['functions'] == 2

    # Not walked (functions=False) or unreadable this time: the type's old function rows stay.
    before = open(path, 'rb').read()
    _dump(fake, functions=False)
    assert open(path, 'rb').read() == before
    lost = dict(types[0], functions_unreadable=True)
    lost.pop('functions')
    _serve(fake, [lost] + types[1:], enums)
    third = _dump(fake)
    assert third['functions_unreadable'] == 1 and third['functions'] == 2 and 'removed' not in third
    assert open(path, 'rb').read() == before

    # A field and a function sharing a path are two rows.
    clash = dict(thing, functions=[{'name': 'Speed', 'flags': 0, 'parms_size': 0, 'params': {}}])
    _serve(fake, [clash] + types[1:], enums)
    _dump(fake)
    speed = [row['kind'] for row in _rows(path) if row['path'] == '/Script/Game.Thing:Speed']
    assert speed == ['field', 'function']


def test_the_page_asks_for_functions_as_told(fake, home):
    types, enums = _with_functions()
    _serve(fake, types, enums)
    asked = []
    serve_page = fake.handlers[export.SDK_PAGE_CHUNK]

    async def record(request, conn):
        asked.append(request.args[2])
        return await serve_page(request, conn)
    fake.on(export.SDK_PAGE_CHUNK, record)
    assert _dump(fake)['functions'] == 3 and set(asked) == {True}
    del asked[:]
    os.remove(export.sdk_path('Game.exe', 42, 0x10000))
    assert _dump(fake, functions=False)['functions'] == 0 and set(asked) == {False}
