"""A host's names (names.py): the config, the map, renaming results and error text, the prelude a call carries
and the map it loads once, the native members file, the SDK rows, the code tools' labels; and their path through the MCP server over the fake agent."""
import asyncio
import json
import os
import pathlib

import pytest

from mcp import Client as McpClient

from reagentlive import names
from reagentlive.budget import render
from reagentlive.client import Client
from reagentlive.code.verbs import labelled
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.ue.export import readable_row
from reagentlive.ue.verbs import GET_CHUNK, NATIVE_MEMBER_CHUNK
from reagentlive.verbs import Tools
from reagentlive.verbs.project import ProjectError, load as load_project
from reagentlive.verbs.targets import Pool

from conftest import result_of
from fake_agent import Error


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
    assert 'a display name' in host.status()['map']['error']
    os.remove(tmp_path / 'names.json')
    assert host.status()['map']['error'].endswith('missing')


def test_results_show_display_names_with_the_raw_ones(host):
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
    assert readable_row(host, dict(field))['readable'] == 'Speed?'
    assert 'readable' not in readable_row(host, dict(field, size=8))
    fn = {'kind': 'function', 'owner': 'Pawn', 'name': '_aaa', 'params': [{'name': '_aaa', 'type': 'IntProperty'}]}
    row = readable_row(host, fn)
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
        server = build(Pool.of(tools))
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
    assert 'P.names_use("names:' in seen[0]['names'] and '_aaa' not in seen[0]['names']   # the map stays out
    assert result_of(got.content[0].text) == {'names': {'Health': '_aaa'}, 'Health': 75, 'Plain': 1}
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


def test_the_prelude_names_the_map_and_its_loader_carries_all_of_it(tmp_path, host):
    prelude = host.prelude()
    ident = host.map.loader()[0]
    assert ident.startswith('names:') and f'P.names_use("{ident}")' in prelude.text
    assert 'P.natives_set{{"Pawn",1336,"f64[3]","Start",1597636608,2}}' in prelude.text
    assert host.prelude() is prelude                                   # built once while nothing changes
    assert prelude.ident == ident and prelude.loader_args[0] == ident
    loader = ''.join(prelude.parts)
    assert loader.startswith('_aaa\tHealth\n')
    assert '_bbb\tSpeed?\t\tFloatProperty\t4\n' not in loader
    assert '_bbb\tSpeed?\tPawn\tFloatProperty\t4\n' in loader
    assert '_ccc\tArmor\t_kkk\t\t\n' in loader                         # an owner and the raw names it stands for
    assert '_ccc\tShield\tOther\t\t\n' in loader
    assert prelude.missing({'ok': False, 'error': {'kind': 'runtime', 'message': f'names map not held: {ident}'}})
    assert not prelude.missing({'ok': False, 'error': {'kind': 'runtime', 'message': 'other'}})
    # A changed map is another table; a big one goes in parts of whole lines, each at most LOADER_PART.
    write(pathlib.Path(host.map.path), {'names': {f'_r{i:06d}': f'Name{i}' for i in range(30000)}})
    changed = host.prelude()
    assert changed.text != prelude.text and changed.ident != ident and len(changed.parts) >= 2
    assert all(len(part) <= names.LOADER_PART and part.endswith('\n') for part in changed.parts)
    assert ''.join(changed.parts).count('\n') == 30000
    assert names.lua_text('a"b\\c\né') == '"a\\034b\\092c\\010\\195\\169"'


def test_a_map_with_tabs_or_spaced_owners_is_refused(host):
    write(pathlib.Path(host.map.path), {'names': {'_a': 'Tab\there'}})
    assert 'control characters' in host.status()['map']['error']
    assert 'P.names_use(nil)' in host.prelude().text                  # a broken map names nothing
    write(pathlib.Path(host.map.path), {'names': {'_a': {'name': 'X', 'owner': 'Two words'}}})
    assert 'no spaces' in host.status()['map']['error']


def test_errors_show_display_names(host):
    text, shown = host.rename_text('no field _bbbx on _kkk; did you mean _aaa?')
    assert text == 'no field _bbbx on Tank; did you mean Health?' and shown == {'Tank': '_kkk', 'Health': '_aaa'}


def test_a_call_loads_the_map_once_when_the_agent_lacks_it(fake, host):
    """The prelude names the map; an agent without it fails the call before its chunk, and the client loads the
    map with a call of its own, then sends the call again. Later calls carry the prelude alone."""
    seen, held = [], set()

    async def get(request, conn):
        seen.append(list({f['name'] for f in request.body.get('files', [])}))
        ident = host.map.loader()[0]
        if ident not in held:
            return Error('runtime', f'names map not held: {ident}')
        return {'_aaa': 1}
    fake.on(GET_CHUNK, get)

    async def load(request, conn):
        seen.append(['loader'])
        assert not request.body.get('files') and request.args[0] == host.map.loader()[0]
        assert ''.join(request.args[1:]).startswith('_aaa\tHealth\n')
        held.add(request.args[0])
        return [1, 1]
    fake.on(names.LOADER_CHUNK, load)

    async def body(mcp):
        return (await mcp.call_tool('get', {'object': '0x10'}), await mcp.call_tool('get', {'object': '0x10'}))
    first, second = mcp_session(fake, host, body)
    assert not first.is_error and json.loads(first.content[0].text)['Health'] == 1
    assert not second.is_error
    assert [files == ['loader'] for files in seen] == [False, True, False, False]
    assert 'loaded the host' in first.content[0].text


def test_an_error_message_shows_display_names(fake, host):
    async def get(request, conn):
        return Error('runtime', 'unreal.get: _kkk has no field _zzz; did you mean _aaa?')
    fake.on(GET_CHUNK, get)

    async def body(mcp):
        return await mcp.call_tool('get', {'object': '0x10'})
    got = mcp_session(fake, host, body)
    assert got.is_error and 'Tank has no field _zzz; did you mean Health?' in got.content[0].text
