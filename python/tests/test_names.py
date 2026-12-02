"""A host's names (names.py): the config, the map, renaming results, the prelude a call carries, the native
members file, the SDK rows, the code tools' labels; and their path through the MCP server over the fake agent."""
import asyncio
import json
import os

import pytest

from mcp import Client as McpClient

from reagentlive import names
from reagentlive.budget import render
from reagentlive.client import Client
from reagentlive.code.verbs import labelled
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.verbs import GET_CHUNK, NATIVE_MEMBER_CHUNK, Tools
from reagentlive.verbs.project import ProjectError, load as load_project


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
    return path


MAP = {'names': {
    '_aaa': 'Health',
    '_bbb': {'name': 'Speed?', 'owner': 'Pawn', 'type': 'FloatProperty', 'size': 4},
    '_ccc': [{'name': 'Armor', 'owner': '_kkk'}, {'name': 'Shield', 'owner': 'Other'}],
    '_kkk': 'Tank',
}}


@pytest.fixture
def host(tmp_path):
    write(tmp_path / 'names.json', MAP)
    write(tmp_path / 'native.txt', '# members\nPawn 0x538 f64[3] Start 5f3a0000\nbad line\n')
    write(tmp_path / 'reagentlive.json', {'names': {'enabled': True, 'map': 'names.json', 'native': 'native.txt',
                                                    'labels': 'labels.jsonl'}})
    (tmp_path / 'project').mkdir()
    return names.load(str(tmp_path / 'project'))   # the nearest config above the project folder


def test_the_config_is_found_above_the_project_and_switched(tmp_path, host):
    assert host.config == str(tmp_path / 'reagentlive.json')
    assert host.map.path == str(tmp_path / 'names.json') and host.labels == [str(tmp_path / 'labels.jsonl')]
    write(tmp_path / 'reagentlive.json', {'names': {'enabled': False, 'map': 'names.json'}})
    assert names.load(str(tmp_path / 'project')) is None             # off: nothing at all
    write(tmp_path / 'reagentlive.json', {'names': {'map': 'names.json'}})
    with pytest.raises(names.NamesError, match='enabled'):          # the switch is explicit
        names.load(str(tmp_path))
    with pytest.raises(ProjectError, match='enabled'):
        load_project(str(tmp_path / 'project'))
    write(tmp_path / 'reagentlive.json', {'approval': 'auto'})
    assert names.load(str(tmp_path)) is None and load_project(str(tmp_path)).names is None


def test_the_map_names_rows_only_where_their_checks_hold(host):
    known = host.map
    known.fresh()
    assert known.for_row('_aaa') == 'Health'
    assert known.for_row('_bbb', 'Pawn', 'FloatProperty', 4) == 'Speed?'
    assert known.for_row('_bbb', 'Pawn', 'FloatProperty', 8) is None          # a size mismatch keeps the raw name
    assert known.for_row('_bbb') is None and known.plain('_bbb') is None       # nothing to check it against
    assert known.for_row('_ccc', '_kkk') == 'Armor' and known.for_row('_ccc', 'Other') == 'Shield'
    assert known.owners('Tank') == ['Tank', '_kkk']


def test_a_broken_or_missing_map_names_nothing(tmp_path, host):
    write(tmp_path / 'names.json', {'names': {'_x': 5}})
    assert host.rename({'_aaa': 1}) == ({'_aaa': 1}, {})
    assert 'a readable name' in host.status()['map']['error']
    os.remove(tmp_path / 'names.json')
    assert host.status()['map']['error'].endswith('missing')


def test_results_show_readable_names_with_the_raw_ones(host):
    value = [{'name': '_bbb', 'owner': 'Pawn', 'type': 'FloatProperty', 'size': 4, 'offset': 8},
             {'name': '_ccc', 'owner': '_kkk', 'size': 4},
             {'_aaa': 75, 'Other': 1, 'inner': {'_kkk': {'name': 'x'}}},
             {'ref': {'ref': [1, 0, 16], 'kind': 'ue', 'class': '_kkk'}, 'class': '_kkk'}]
    shown, renamed = host.rename(value)
    assert shown[0] == {'name': 'Speed?', 'raw': '_bbb', 'owner': 'Pawn', 'type': 'FloatProperty', 'size': 4,
                        'offset': 8}
    assert shown[1] == {'name': 'Armor', 'raw': '_ccc', 'owner': 'Tank', 'size': 4}
    assert shown[2] == {'Health': 75, 'Other': 1, 'inner': {'Tank': {'name': 'x'}}}
    assert shown[3]['ref']['class'] == '_kkk' and shown[3]['class'] == 'Tank'   # a ref passes untouched
    assert renamed == {'Health': '_aaa', 'Tank': '_kkk'}
    document = json.loads(render({'ok': True, 'value': shown[2]}, names=renamed).text)
    assert document['names'] == renamed and document['Health'] == 75


def test_a_call_carries_only_the_names_it_mentions_and_the_native_members(host):
    text = host.prelude(['return unreal.get(x, "Health.Tank")', 'local s = 1', ['Speed', {'k': 'Nothing'}]])
    assert 'P.names_add{' in text and '"_aaa"' in text and '"_bbb"' in text and '"_ccc"' not in text
    assert '{"Speed?","_bbb",{"Pawn"},"FloatProperty",4}' in text
    assert 'P.natives_set{{"Pawn",1336,"f64[3]","Start",1597636608,2}}' in text
    assert 'P.names_add{' not in host.prelude(['return 1'])   # natives still go: a get may show them
    assert names.lua_text('a"b\\c\né') == '"a\\034b\\092c\\010\\195\\169"'


def test_a_field_find_text_carries_the_readable_names_holding_it(host):
    # field_find's text matches part of a name: a call that runs it carries every readable name holding a
    # quoted word (or a plain text argument), so a part of a readable name finds the obfuscated field.
    text = host.prelude(["return unreal.field_find{text = 'peed'}"])
    assert '"_bbb"' in text and '"_aaa"' not in text
    assert '"_bbb"' in host.prelude(['local a = ...; return unreal.field_find{text = a}', 'spee'])
    # Without field_find only whole names go, and short words never widen.
    assert '"_bbb"' not in (host.prelude(["return unreal.get(x, 'peed')"]) or '')
    assert names.partial_words(["unreal.field_find{text = 'abc'}"]) == set()
    assert names.partial_words(['unreal.field_find{text = "FallDamage"}']) == {'falldamage'}


def test_the_native_members_file_reads_and_appends(tmp_path, host):
    native = host.native
    native.fresh()
    assert [(m.owner, m.offset, m.type, m.name) for m in native.members] == [('Pawn', 0x538, 'f64[3]', 'Start')]
    assert native.bad == ['line 3: expected <Owner> <offset> <type>[n] <Name> <timestamp>']
    line = native.append('Pawn', 0x540, 'f32', 'Fade?', 0x5f3a0000)
    assert line == 'Pawn 0x540 f32 Fade? 5f3a0000'
    native.fresh()
    assert [m.name for m in native.members] == ['Start', 'Fade?']
    assert host.status()['native'] == {'path': native.path, 'members': 2, 'bad_lines': native.bad}


def test_sdk_rows_carry_readable_names(host):
    field = {'kind': 'field', 'owner': 'Pawn', 'field': '_bbb', 'type': 'FloatProperty', 'size': 4, 'readable': 'x'}
    assert host.sdk_row(dict(field))['readable'] == 'Speed?'
    assert 'readable' not in host.sdk_row(dict(field, size=8))
    fn = {'kind': 'function', 'owner': 'Pawn', 'name': '_aaa', 'params': [{'name': '_aaa', 'type': 'IntProperty'}]}
    row = host.sdk_row(fn)
    assert row['readable'] == 'Health' and row['params'][0]['readable'] == 'Health'


def test_code_tools_name_known_addresses():
    value = {'address': '0x1000', 'rows': [{'address': '0x1004', 'target': '0x2000', 'text': 'call 0x2000'}]}
    shown = labelled(value, {0x1000: 'Fire', 0x2000: 'Reload'})
    assert shown == {'address': '0x1000', 'label': 'Fire',
                     'rows': [{'address': '0x1004', 'target': '0x2000', 'target_label': 'Reload',
                               'text': 'call 0x2000'}]}


def mcp_session(fake, host, body):
    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        tools = Tools(client, CallLog('', client='mcp'))
        tools.use_names(host)
        server = build(tools)
        try:
            async with McpClient(server) as mcp:
                return await body(mcp)
        finally:
            await client.close()
    return asyncio.run(go())


def test_the_server_sends_the_prelude_renames_results_and_appends_members(fake, host):
    seen = []

    async def get(request, conn):
        seen.append({f['name']: f['text'] for f in request.body.get('files', [])})
        return {'_aaa': 75, 'Plain': 1}

    async def place(request, conn):
        return {'owner': 'Pawn', 'offset': 0x548, 'type': 'u8', 'name': 'Phase', 'timestamp': 0x5f3a0000}
    fake.on(GET_CHUNK, get)
    fake.on(NATIVE_MEMBER_CHUNK, place)

    async def body(mcp):
        listed = {tool.name for tool in (await mcp.list_tools()).tools}
        return (listed, await mcp.call_tool('get', {'object': '0x10', 'paths': 'Health'}),
                await mcp.call_tool('native_member', {'object': '0x10', 'offset': '0x548', 'type': 'u8',
                                                      'name': 'Phase'}))
    listed, got, placed = mcp_session(fake, host, body)
    assert 'native_member' in listed
    files = list(seen[0])
    assert files[-1] == 'names' and all(name.startswith('lib/') for name in files[:-1])
    assert '"_aaa"' in seen[0]['names']
    assert json.loads(got.content[0].text) == {'names': {'Health': '_aaa'}, 'Health': 75, 'Plain': 1}
    assert not placed.is_error and json.loads(placed.content[0].text)['line'] == 'Pawn 0x548 u8 Phase 5f3a0000'
    host.native.fresh()
    assert [m.name for m in host.native.members] == ['Start', 'Phase']


def test_names_off_exposes_nothing(fake):
    async def get(request, conn):
        return {'_aaa': 75, 'files': [f['name'] for f in request.body.get('files', [])]}
    fake.on(GET_CHUNK, get)

    async def body(mcp):
        listed = {tool.name for tool in (await mcp.list_tools()).tools}
        return listed, await mcp.call_tool('get', {'object': '0x10'})
    listed, got = mcp_session(fake, None, body)
    value = json.loads(got.content[0].text)
    assert 'native_member' not in listed and 'names' not in value and '_aaa' in value
    assert 'names' not in value['files']
