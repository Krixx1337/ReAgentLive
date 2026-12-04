"""A host's names (names.py): the config, the map, renaming results and error text, the names file the agent
loads (written from the map), the natives prelude a chunk call carries, the native members file, the SDK rows, the
code tools' labels; and their path through the MCP server over the fake agent."""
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


def test_the_native_members_file_reads(tmp_path, host):
    native = host.native
    native.fresh()
    assert [(m.owner, m.offset, m.type, m.name) for m in native.members] == [('Pawn', 0x538, 'f64[3]', 'Start')]
    assert native.bad == ['line 3: expected <Owner> <offset> <type>[n] <Name> <timestamp>']
    with open(native.path, 'a', encoding='utf-8') as handle:   # a line unreal.native_line gives, appended by hand
        handle.write('Pawn 0x540 f32 Fade? 5f3a0000\n')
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


GET = 'return unreal.get(...)'


def test_the_server_sends_the_natives_and_renames_results(fake, host):
    seen = []

    async def get(request, conn):
        seen.append({f['name']: f['text'] for f in request.body.get('files', [])})
        return {'_aaa': 75, 'Plain': 1}
    fake.on(GET, get)

    async def body(mcp):
        return await mcp.call_tool('lua_read', {'chunk': GET, 'args': ['0x10', 'Health']})
    got = mcp_session(fake, host, body)
    files = list(seen[0])
    assert files[-1] == 'prelude' and all(name.startswith('lib/') for name in files[:-1])
    assert 'P.natives_set' in seen[0]['prelude'] and '_aaa' not in seen[0]['prelude']   # the map stays out
    assert result_of(got.content[0].text) == {'names': {'Health': '_aaa'}, 'Health': 75, 'Plain': 1}


def test_names_off_exposes_nothing(fake, agent_names_file):
    seen = []

    async def get(request, conn):
        seen.append({f['name']: f['text'] for f in request.body.get('files', [])})
        return {'_aaa': 75}
    fake.on(GET, get)

    async def body(mcp):
        return await mcp.call_tool('lua_read', {'chunk': GET, 'args': ['0x10']})
    got = mcp_session(fake, None, body)
    value = json.loads(got.content[0].text)
    assert 'names' not in value and '_aaa' in value
    # A names file the agent loaded anyway (an earlier run wrote it) is turned off in the call's session.
    assert seen[0]['prelude'] == names.NAMES_OFF and 'P.names_use(nil)' in names.NAMES_OFF


def test_names_off_goes_only_to_an_agent_that_may_hold_names(fake, names_files):
    """No names file for the agent's exe and no count from it: nothing to turn off, so no prelude; a targets
    call that counts rows in the agent's dict sends it again, one counting none stops it."""
    seen, count = [], [0]

    async def get(request, conn):
        seen.append('prelude' in {f['name'] for f in request.body.get('files', [])})
        return 1
    fake.on(GET, get)

    async def modules(request, conn):
        return {'modules': [], 'mods': 0, 'names': count[0]}
    from reagentlive.verbs import MODULES_CHUNK
    fake.on(MODULES_CHUNK, modules)

    async def body(mcp):
        await mcp.call_tool('lua_read', {'chunk': GET})
        count[0] = 3
        await mcp.call_tool('targets', {})
        await mcp.call_tool('lua_read', {'chunk': GET})
        count[0] = 0
        await mcp.call_tool('targets', {})
        await mcp.call_tool('lua_read', {'chunk': GET})
    mcp_session(fake, None, body)
    assert seen == [False, True, False]


def test_the_names_file_holds_the_map_as_dict_rows(host):
    text = host.map.text()
    assert text.startswith('_aaa\tHealth\n') and text.count('\n') == 5
    assert '_bbb\tSpeed?\tPawn\tFloatProperty\t4\n' in text
    assert '_ccc\tArmor\t_kkk\t\t\n' in text                           # an owner and the raw names it stands for
    assert '_ccc\tShield\tOther\t\t\n' in text
    path = host.publish('Game')
    assert path == names.names_file('Game') and pathlib.Path(path).read_text(encoding='utf-8') == text
    assert names.file_rows('Game') == 5 and names.file_rows('Nobody') is None
    assert host.publish('Game') is None                                # once per map version
    write(pathlib.Path(host.map.path), {'names': {'_r1': 'One'}})
    assert host.publish('game').lower() == path.lower() and names.file_rows('Game') == 1   # a changed map: written again
    assert host.publish(None) is None
    assert sorted(path.name for path in pathlib.Path(path).parent.iterdir()) == ['names.txt']   # no temporary left


def test_the_natives_prelude(host):
    prelude = host.prelude()
    assert 'P.natives_set{{"Pawn",1336,"f64[3]","Start",1597636608,2}}' in prelude and 'names' not in prelude
    assert host.prelude() is prelude                                   # built once while nothing changes
    assert names.lua_text('a"b\\c\né') == '"a\\034b\\092c\\010\\195\\169"'


def test_a_listed_target_gets_its_names_file_at_load(tmp_path):
    write(tmp_path / 'names.json', MAP)
    write(tmp_path / 'reagentlive.json', {'names': {'enabled': True, 'map': 'names.json', 'targets': ['Game.exe']}})
    names.load(str(tmp_path))
    assert names.file_rows('Game') == 5
    write(tmp_path / 'reagentlive.json', {'names': {'enabled': True, 'targets': ['Other']}})
    names.load(str(tmp_path))
    assert names.file_rows('Other') is None                            # no map: no file


def test_a_map_with_tabs_or_spaced_owners_is_refused(host):
    write(pathlib.Path(host.map.path), {'names': {'_a': 'Tab\there'}})
    assert 'control characters' in host.status()['map']['error']
    assert host.map.text() == '' and host.publish('Game') is None     # a broken map names nothing
    write(pathlib.Path(host.map.path), {'names': {'_a': {'name': 'X', 'owner': 'Two words'}}})
    assert 'no spaces' in host.status()['map']['error']


def test_errors_show_display_names(host):
    text, shown = host.rename_text('no field _bbbx on _kkk; did you mean _aaa?')
    assert text == 'no field _bbbx on Tank; did you mean Health?' and shown == {'Tank': '_kkk', 'Health': '_aaa'}


def test_an_error_message_shows_display_names(fake, host):
    async def get(request, conn):
        return Error('runtime', 'unreal.get: _kkk has no field _zzz; did you mean _aaa?')
    fake.on(GET, get)

    async def body(mcp):
        return await mcp.call_tool('lua_read', {'chunk': GET})
    got = mcp_session(fake, host, body)
    assert got.is_error and 'Tank has no field _zzz; did you mean Health?' in got.content[0].text
