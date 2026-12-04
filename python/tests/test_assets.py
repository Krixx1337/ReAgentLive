"""Tests for assets_export (ue/assets.py, the tool and the CLI verb) and peek (the tool over the fake agent): one
file per object under this build's folder, the index, nested refs left out, DataTable rows paged, failures and
unknown classes reported, a class asked again replacing its folder, the cap, the names map; peek's rows
renamed and labelled only when the host's labels hold a signed row."""
import asyncio
import json
import os

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from fake_agent import Error
from reagentlive import names
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.ue import assets, export
from reagentlive.verbs import Tools
from reagentlive.verbs.targets import Pool


def _script(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()

KEY = {'module': 'Game.exe', 'base': 0x140000000, 'size': 0x10000, 'timestamp': 42}


def ref(index, cls, address=0x2000):
    return {'ref': [index, 0, address + index * 0x100], 'kind': 'ue', 'class': cls}


CURVE = [
    {'ref': ref(1, 'CurveFloat'), 'name': 'C_Speed', 'class': 'CurveFloat', 'path': '/Game/Data/C_Speed.C_Speed'},
    {'ref': ref(2, 'CurveFloat'), 'name': 'C_Broken', 'class': 'CurveFloat', 'path': '/Game/Data/C_Broken.C_Broken'},
]
TABLES = [{'ref': ref(3, 'DataTable'), 'name': 'DT_Items', 'class': 'DataTable', 'path': '/Game/Data/DT_Items.DT_Items'}]
CURVE_TABLES = [{'ref': ref(4, 'CurveTable'), 'name': 'CT_Spread', 'class': 'CurveTable',
                 'path': '/Game/Data/CT_Spread.CT_Spread'}]


def serve(fake, classes, *, rows=3):
    """The fake agent: the build key, a tick, each class's objects, their values and a table's rows (2 a page)."""
    asked = {'list': [], 'pages': [], 'rows': [], 'curves': []}

    async def key(request, conn):
        return KEY

    async def tick(request, conn):
        return 1000

    async def listing(request, conn):
        cls, match, max_ = request.args
        asked['list'].append((cls, match, max_))
        if cls not in classes:
            return Error('runtime', f"unreal.find: no class {cls}; did you mean CurveFloat?")
        found = [o for o in classes[cls] if not match or match.lower() in o['name'].lower()]
        return {'rows': found[:max_], 'more': len(found) > max_}

    async def page(request, conn):
        refs, elements = request.args
        asked['pages'].append(len(refs))
        out = []
        for r in refs:
            index = r['ref'][0]
            if index == 2:
                out.append({'error': 'fault: unreadable'})
            elif index == 3:
                out.append({'values': {'RowStruct': {'ref': ref(9, 'ScriptStruct'), 'name': 'ItemRow',
                                                     'class': 'ScriptStruct'}}, 'table': 'DataTable'})
            elif index == 4:
                out.append({'values': {}, 'table': 'CurveTable'})
            else:
                out.append({'values': {'_aaa': 2.5, 'Owner': {'ref': ref(7, 'Thing'), 'name': 'Bob', 'class': 'Thing'},
                                       'Keys': {'count': 1, 'rows': [{'Time': 1.0}]}}})
        return out

    async def table_rows(request, conn):
        _, first, n, elements = request.args
        asked['rows'].append(first)
        page_rows = [{'name': f'Row{i}', 'row': {'Cost': i}} for i in range(first, min(first + 2, rows))]
        out = {'table': ref(3, 'DataTable'), 'row_struct': 'ItemRow', 'count': rows, 'rows': page_rows}
        if first + 2 < rows:
            out['next'] = first + 2
        return out

    async def curve_rows(request, conn):
        table, first, n = request.args
        asked['curves'].append((table['ref'][0], first, n))
        return {'table': ref(4, 'CurveTable'), 'curve': 'RichCurve', 'count': 1,
                'rows': [{'name': 'Hip', 'row': {'curve': 'RichCurve', 'keys': [{'time': 0.0, 'value': 1.5}]}}]}

    fake.on(export.IMAGE_KEY, key)
    fake.on(export.SDK_TICK_CHUNK, tick)
    fake.on(_script(assets.LIST_SCRIPT), listing)
    fake.on(_script(assets.PAGE_SCRIPT), page)
    fake.on(_script(assets.ROWS_SCRIPT), table_rows)
    fake.on(_script(assets.CURVES_SCRIPT), curve_rows)
    return asked


def run(fake, classes, host=None, **options):
    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await assets.export_assets(client, classes, names=host, **options)
    return asyncio.run(go())


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv('REAGENTLIVE_HOME', str(tmp_path / 'home'))
    return tmp_path / 'home'


def read(path):
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def test_each_object_is_a_file_with_an_index_and_a_summary(fake, home):
    asked = serve(fake, {'CurveFloat': CURVE, 'DataTable': TABLES})
    summary = run(fake, ['CurveFloat', 'DataTable', 'Nope'])
    root = home / 'assets' / 'game.exe-0000002a-10000'
    assert summary['dir'] == str(root) and summary['index'] == str(root / 'index.json')
    assert summary['classes'] == {'CurveFloat': {'objects': 2, 'written': 1, 'failed': 1},
                                  'DataTable': {'objects': 1, 'written': 1}}
    assert (summary['objects'], summary['written'], summary['failed'], summary['tables'], summary['rows']) == \
        (3, 2, 1, 1, 3)
    assert summary['skipped'][0]['class'] == 'Nope' and 'did you mean' in summary['skipped'][0]['why']
    assert summary['failures'] == [{'class': 'CurveFloat', 'path': '/Game/Data/C_Broken.C_Broken',
                                    'why': 'fault: unreadable'}]
    assert asked['rows'] == [0, 2]
    # One file per object; nested object refs left out (their name and class stay), the top ref as text.
    curve = read(root / 'CurveFloat' / 'Game_Data_C_Speed.C_Speed.json')
    assert curve['ref'].startswith('ue:CurveFloat@0x') and curve['class'] == 'CurveFloat'
    assert curve['values'] == {'_aaa': 2.5, 'Owner': {'name': 'Bob', 'class': 'Thing'},
                               'Keys': {'count': 1, 'rows': [{'Time': 1.0}]}}
    assert 'names' not in curve
    table = read(root / 'DataTable' / 'Game_Data_DT_Items.DT_Items.json')
    assert table['table'] == {'row_struct': 'ItemRow', 'count': 3,
                              'rows': [{'name': f'Row{i}', 'row': {'Cost': i}} for i in range(3)]}
    assert sorted(os.listdir(root)) == ['CurveFloat', 'DataTable', 'index.json']
    index = read(root / 'index.json')
    assert (index['module'], index['timestamp'], index['size']) == ('Game.exe', '0000002a', '0x10000')
    assert [(o['query'], o['name'], o.get('file'), o.get('error')) for o in index['objects']] == [
        ('CurveFloat', 'C_Broken', None, 'fault: unreadable'),
        ('CurveFloat', 'C_Speed', 'CurveFloat/Game_Data_C_Speed.C_Speed.json', None),
        ('DataTable', 'DT_Items', 'DataTable/Game_Data_DT_Items.DT_Items.json', None)]
    assert index['classes']['CurveFloat']['written'] == 1


def test_a_curve_table_reads_its_rows_through_curve_table_lua(fake, home):
    asked = serve(fake, {'CurveTable': CURVE_TABLES})
    summary = run(fake, ['CurveTable'])
    assert (summary['written'], summary['tables'], summary['rows']) == (1, 1, 1)
    assert asked['curves'] == [(4, 0, assets.ROW_PAGE)] and asked['rows'] == []
    table = read(home / 'assets' / 'game.exe-0000002a-10000' / 'CurveTable' / 'Game_Data_CT_Spread.CT_Spread.json')
    assert table['table'] == {'curve': 'RichCurve', 'count': 1,
                              'rows': [{'name': 'Hip', 'row': {'curve': 'RichCurve', 'keys': [{'time': 0.0, 'value': 1.5}]}}]}


def test_a_class_asked_again_replaces_its_folder_and_keeps_the_others(fake, home):
    serve(fake, {'CurveFloat': CURVE, 'DataTable': TABLES})
    run(fake, ['CurveFloat', 'DataTable'])
    root = home / 'assets' / 'game.exe-0000002a-10000'
    (root / 'CurveFloat' / 'stale.json').write_text('{}', encoding='utf-8')
    summary = run(fake, ['CurveFloat'], match='speed')
    assert summary['classes'] == {'CurveFloat': {'objects': 1, 'written': 1}}
    assert os.listdir(root / 'CurveFloat') == ['Game_Data_C_Speed.C_Speed.json']
    assert not [name for name in os.listdir(root) if name.endswith(('.part', '.old'))]
    index = read(root / 'index.json')
    assert [(o['query'], o['name']) for o in index['objects']] == [('CurveFloat', 'C_Speed'),
                                                                   ('DataTable', 'DT_Items')]
    assert index['classes']['CurveFloat']['match'] == 'speed'


def test_the_cap_stops_listing_and_says_so(fake, home):
    asked = serve(fake, {'CurveFloat': CURVE, 'DataTable': TABLES})
    summary = run(fake, ['CurveFloat', 'DataTable'], max=1)
    assert summary['classes'] == {'CurveFloat': {'objects': 1, 'written': 1, 'capped': True}}
    assert summary['skipped'][0]['class'] == 'DataTable' and 'cap' in summary['skipped'][0]['why']
    assert 'capped at 1' in summary['note'] and asked['list'] == [('CurveFloat', None, 1)]


def test_files_carry_the_hosts_names_beside_raw_values(fake, home, tmp_path):
    (tmp_path / 'names.json').write_text(json.dumps({'names': {'_aaa': 'Health'}}), encoding='utf-8')
    (tmp_path / 'reagentlive.json').write_text(json.dumps({'names': {'enabled': True, 'map': 'names.json'}}),
                                               encoding='utf-8')
    serve(fake, {'CurveFloat': CURVE})
    run(fake, ['CurveFloat'], host=names.load(str(tmp_path)))
    curve = read(home / 'assets' / 'game.exe-0000002a-10000' / 'CurveFloat' / 'Game_Data_C_Speed.C_Speed.json')
    assert curve['values']['_aaa'] == 2.5 and curve['names'] == {'_aaa': 'Health'}


def test_no_game_thread_tick_refuses_before_writing(fake, home):
    async def key(request, conn):
        return KEY

    async def tick(request, conn):
        return Error('unavailable', 'ue.count: no engine tick has run yet')
    fake.on(export.IMAGE_KEY, key)
    fake.on(export.SDK_TICK_CHUNK, tick)
    with pytest.raises(Exception, match='no game-thread tick'):
        run(fake, ['CurveFloat'])
    assert not (home / 'assets').exists()


def session(fake, body, host=None):
    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        tools = Tools(client, CallLog('', client='mcp'))
        tools.use_names(host)
        try:
            async with McpClient(build(Pool.of(tools))) as mcp:
                return await body(mcp)
        finally:
            await client.close()
    return asyncio.run(go())


PEEK = 'local a, n = ...\nreturn unreal.peek(a, {n = n})'


def test_the_tool_answers_a_summary_and_peeked_rows_show_display_names(fake, home, tmp_path):
    serve(fake, {'CurveFloat': CURVE})
    peeked = []

    async def peek(request, conn):
        peeked.append(request.args)
        return {'address': 0x1000, 'rows': [
            {'address': 0x1000, 'offset': 0, 'kind': 'object', 'ptr': 0x2100,
             'object': {'ref': ref(1, '_kkk'), 'name': '_aaa', 'class': '_kkk'}},
            {'address': 0x1008, 'offset': 8, 'kind': 'module', 'ptr': 0x140001000, 'module': 'Game.exe', 'rva': 0x1000,
             'code': True},
            {'address': 0x1010, 'offset': 16, 'kind': 'value', 'hex': '0x2a', 'i32': [42, 0], 'name_hint': '_aaa'}]}
    fake.on(PEEK, peek)
    (tmp_path / 'names.json').write_text(json.dumps({'names': {'_aaa': 'Health', '_kkk': 'Tank'}}), encoding='utf-8')
    (tmp_path / 'labels.jsonl').write_text(json.dumps({'module': 'Other.dll', 'rva': '0x10', 'sig': '48',
                                                       'name': 'x', 'kind': 'user'}) + '\n', encoding='utf-8')
    (tmp_path / 'reagentlive.json').write_text(json.dumps({'names': {'enabled': True, 'map': 'names.json',
                                                                     'labels': 'labels.jsonl'}}), encoding='utf-8')

    async def modules(request, conn):
        return [{'name': 'Game.exe', 'base': 0x140000000, 'size': 0x10000}]
    from reagentlive.code.verbs import MODULES_CHUNK
    fake.on(MODULES_CHUNK, modules)

    async def body(mcp):
        listed = {tool.name: tool for tool in (await mcp.list_tools()).tools}
        return (listed, await mcp.call_tool('assets_export', {'classes': ['CurveFloat']}),
                await mcp.call_tool('lua_read', {'chunk': PEEK, 'args': ['0x1000', 3]}))
    listed, exported, got = session(fake, body, names.load(str(tmp_path)))
    assert not listed['assets_export'].annotations.read_only_hint
    assert not listed['assets_export'].annotations.destructive_hint
    assert result_of(exported.content[0].text)['classes'] == {'CurveFloat': {'objects': 2, 'written': 1, 'failed': 1}}
    rows = result_of(got.content[0].text)['rows']
    assert peeked == [[0x1000, 3]]
    assert rows[0]['object']['name'] == 'Health' and rows[0]['object']['raw'] == '_aaa'
    assert rows[0]['ptr'] == '0x2100' and rows[1]['rva'] == '0x1000' and 'label' not in rows[1]
    assert rows[2]['name_hint'] == 'Health'
