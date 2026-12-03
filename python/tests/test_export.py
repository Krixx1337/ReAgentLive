"""Tests for export_labels and export_layout (ue/export.py, CLI, MCP, and IDA round-trip)."""
import asyncio
import json
import os
import sys

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.ue import export
from reagentlive.verbs import Tools
from reagentlive.verbs.targets import Pool

IDA_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'ida'))
if IDA_ROOT not in sys.path:
    sys.path.insert(0, IDA_ROOT)
import reagentlive_ida as rl_ida  # noqa: E402


def _run_mcp(fake, body, read_only=False):
    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), read_only=read_only)
        try:
            async with McpClient(server) as mcp:
                return await body(mcp)
        finally:
            await client.close()
    return asyncio.run(go())


def _cli(fake, *argv):
    return cli_main([argv[0], '--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', *argv[1:]])


def test_export_labels_merges_preserves_and_roundtrips_into_ida(fake, tmp_path):
    async def mod_key(request, conn):
        return {'module': 'Game.exe', 'base': 0x140000000, 'size': 0x10000, 'timestamp': 42}

    async def execs(request, conn):
        return [[0x100, 'Actor::execTick'], [0x200, 'Actor::execJump'], [0x300, 'Pawn::execMove']]

    async def vtables(request, conn):
        return [[0x200, 'vtbl_Actor'], [0x400, 'vtbl_Pawn']]

    fake.on(export.MODULE_KEY_CHUNK, mod_key)
    fake.on(export.EXEC_LABELS_CHUNK, execs)
    fake.on(export.VTABLE_LABELS_CHUNK, vtables)

    dest = tmp_path / 'sub' / 'labels.jsonl'
    dest.parent.mkdir(parents=True)
    # Seed: a user row with a sig colliding with exec at 0x100, a global at 0x500, an interface at 0x600,
    # a stale exec at 0x900 (should be dropped when regenerating exec), another build's line (kept verbatim),
    # and a malformed line (dropped).
    other_build = '{"kind":"user","module":"Game.exe","module_size":65536,"name":"OldBuild","rva":"0x50","timestamp":41}'
    existing = [
        other_build,
        '{"kind":"user","module":"Game.exe","module_size":65536,"name":"MyTick","rva":"0x100","timestamp":42,"sig":{"pattern":"48 89"}}',
        '{"kind":"global","module":"Game.exe","module_size":65536,"name":"GWorld","rva":"0x500","timestamp":42}',
        '{"kind":"interface","module":"Game.exe","module_size":65536,"name":"Actor::IFoo_Bar","rva":"0x600","timestamp":42}',
        '{"kind":"exec","module":"Game.exe","module_size":65536,"name":"Stale::execOld","rva":"0x900","timestamp":42}',
        'not json at all',
    ]
    dest.write_text('\n'.join(existing) + '\n', encoding='utf-8')

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.export_labels(client, str(dest))

    summary = asyncio.run(go())
    assert summary['module'] == 'Game.exe'
    assert summary['module_size'] == 0x10000
    assert summary['timestamp'] == 42
    assert summary['user'] == 1
    assert summary['globals'] == 1
    assert summary['exec'] == 3
    assert summary['vtables'] == 2
    assert summary['other_builds'] == 1
    assert summary['total'] == 6  # 0x100(user), 0x200(exec over vtable), 0x300(exec), 0x400(vtable), 0x500(global), 0x600(interface)

    raw_lines = dest.read_text(encoding='utf-8').splitlines()
    assert raw_lines[0] == other_build
    # Round-trip directly into reagentlive_ida.labels
    loaded = rl_ida.load(raw_lines)
    mine = rl_ida.of_build(loaded, 0x10000, 42)
    by_rva = {row['rva']: row for row in rl_ida.best(mine)}
    assert set(by_rva) == {0x100, 0x200, 0x300, 0x400, 0x500, 0x600}
    assert by_rva[0x100]['name'] == 'MyTick' and by_rva[0x100]['sig'] == {'pattern': '48 89'}
    assert by_rva[0x200]['name'] == 'Actor::execJump' and by_rva[0x200]['kind'] == 'exec'
    assert by_rva[0x400]['name'] == 'vtbl_Pawn' and by_rva[0x400]['kind'] == 'vtable'
    assert by_rva[0x600]['name'] == 'Actor::IFoo_Bar' and by_rva[0x600]['kind'] == 'interface'
    assert 0x900 not in by_rva

    # Re-exporting only 'exec' keeps existing vtables untouched.
    async def go_exec_only():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.export_labels(client, str(dest), kinds=['exec'])

    only_exec = asyncio.run(go_exec_only())
    assert only_exec['vtables'] == 0 and only_exec['total'] == 6
    reloaded = {row['rva']: row for row in rl_ida.of_build(rl_ida.load(dest.read_text(encoding='utf-8').splitlines()), 0x10000, 42)}
    assert reloaded[0x400]['name'] == 'vtbl_Pawn'


def test_export_layout_closure_and_roundtrips_into_ida(fake, tmp_path):
    types_db = {
        'Thing': {
            'found': 'type', 'kind': 'class', 'name': 'Thing', 'size': 0x70, 'super': 'Base',
            'fields': [
                # Deliberately unsorted to verify offset sorting.
                {'name': 'Where', 'type': 'StructProperty', 'offset': 0x38, 'size': 8, 'struct': 'Pair'},
                {'name': 'Speed', 'type': 'FloatProperty', 'offset': 0x30, 'size': 4},
                {'name': 'bArmed', 'type': 'BoolProperty', 'offset': 0x34, 'size': 1, 'mask': 1},
                {'name': 'bLive', 'type': 'BoolProperty', 'offset': 0x34, 'size': 1, 'mask': 2},
                {'name': 'Mode', 'type': 'ByteProperty', 'offset': 0x35, 'size': 1, 'enum': 'EMode'},
                {'name': 'Items', 'type': 'ArrayProperty', 'offset': 0x40, 'size': 16,
                 'inner': {'type': 'ObjectProperty', 'size': 8, 'class': 'Item'}},
                {'name': 'Roles', 'type': 'MapProperty', 'offset': 0x50, 'size': 0x20,
                 'inner': {'type': 'NameProperty', 'size': 8},
                 'value': {'type': 'EnumProperty', 'size': 4, 'enum': 'ERole'},
                 'stride': 24, 'value_offset': 8},
            ],
        },
        'Base': {
            'found': 'type', 'kind': 'class', 'name': 'Base', 'size': 0x28,
            'fields': [{'name': 'Owner', 'type': 'ObjectProperty', 'offset': 0x20, 'size': 8, 'class': 'Base'}],
        },
        'Pair': {
            'found': 'type', 'kind': 'struct', 'name': 'Pair', 'size': 8,
            'fields': [
                {'name': 'A', 'type': 'IntProperty', 'offset': 0, 'size': 4},
                {'name': 'B', 'type': 'FloatProperty', 'offset': 4, 'size': 4},
            ],
        },
        'Item': {
            'found': 'type', 'kind': 'class', 'name': 'Item', 'size': 0x30, 'super': 'Base',
            'fields': [{'name': 'Nested', 'type': 'StructProperty', 'offset': 0x28, 'size': 8, 'struct': 'Deep'}],
        },
        'Deep': {
            'found': 'type', 'kind': 'struct', 'name': 'Deep', 'size': 4,
            'fields': [{'name': 'X', 'type': 'IntProperty', 'offset': 0, 'size': 4}],
        },
    }
    enums_db = {
        'EMode': [{'name': 'EMode::Off', 'value': 0}, {'name': 'EMode::On', 'value': 2}],
        'ERole': [{'name': 'ERole::None', 'value': 0}, {'name': 'ERole::Admin', 'value': 1}],
        'EStandalone': [{'name': 'EStandalone::A', 'value': 5}],
    }

    async def query_types(request, conn):
        names, check_enum = request.args
        out = []
        for n in names:
            if n in types_db:
                out.append(types_db[n])
            elif check_enum and n in enums_db:
                out.append({'found': 'enum', 'name': n, 'entries': enums_db[n]})
            else:
                out.append({'found': False, 'name': n})
        return out

    async def query_enums(request, conn):
        names, = request.args
        return [{'found': True, 'name': n, 'entries': enums_db[n]} if n in enums_db else {'found': False, 'name': n}
                for n in names]

    fake.on(export.LAYOUT_TYPES_CHUNK, query_types)
    fake.on(export.LAYOUT_ENUMS_CHUNK, query_enums)

    # closure=1: Thing + super Base + 1-hop Pair, Item (and Item's super Base) + enums EMode, ERole, EStandalone;
    # Deep is 2 hops from Thing so NOT included; Ghost is missing.
    dest = tmp_path / 'layout.jsonl'

    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.export_layout(client, str(dest), ['Thing', 'EStandalone', 'Ghost'], closure=1)

    summary = asyncio.run(go())
    assert summary['classes'] == 3   # Thing, Base, Item
    assert summary['structs'] == 1   # Pair (not Deep)
    assert summary['enums'] == 3     # EStandalone, EMode, ERole
    assert summary['fields'] == 11   # 7 + 1 + 2 + 1
    assert summary['missing'] == ['Ghost']
    assert summary['capped'] is False

    # Round-trip directly into reagentlive_ida.layout_types!
    raw = dest.read_text(encoding='utf-8').splitlines()
    classes, enums, read_report = rl_ida.layouts(raw)
    assert read_report['lines_skipped'] == []
    assert set(classes) == {'Thing', 'Base', 'Pair', 'Item'}
    assert 'Deep' not in classes
    assert set(enums) == {'EMode', 'ERole', 'EStandalone'}
    assert enums['EMode']['size'] == 1 and enums['ERole']['size'] == 4
    text, decl_report = rl_ida.declarations(classes, enums)
    assert 'struct Thing : Base {' in text
    assert 'enum EMode Mode;' in text
    assert 'struct Pair Where;' in text
    assert 'struct TArray_Item_ptr Items;' in text
    assert 'enum ERole : unsigned __int32 { ERole__None = 0x0, ERole__Admin = 0x1 };' in text
    assert decl_report['skipped'] == []

    # closure=0: super chain still followed (Base), referenced structs/classes NOT followed, enums still exported.
    dest0 = tmp_path / 'layout0.jsonl'

    async def go0():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            return await export.export_layout(client, str(dest0), ['Thing'], closure=0)

    s0 = asyncio.run(go0())
    assert s0['classes'] == 2 and s0['structs'] == 0 and s0['enums'] == 2


def test_export_cli_and_mcp_work_in_read_only_mode(fake, tmp_path, capsys):
    async def mod_key(request, conn):
        return {'module': 'Game.exe', 'base': 0x140000000, 'size': 0x10000, 'timestamp': 7}

    async def execs(request, conn):
        return [[0x10, 'A::execB']]

    async def vtables(request, conn):
        return [[0x20, 'vtbl_A']]

    async def query_types(request, conn):
        return [{'found': 'type', 'kind': 'struct', 'name': 'S', 'size': 4,
                 'fields': [{'name': 'X', 'type': 'IntProperty', 'offset': 0, 'size': 4}]}]

    fake.on(export.MODULE_KEY_CHUNK, mod_key)
    fake.on(export.EXEC_LABELS_CHUNK, execs)
    fake.on(export.VTABLE_LABELS_CHUNK, vtables)
    fake.on(export.LAYOUT_TYPES_CHUNK, query_types)

    labels_path = tmp_path / 'cli_labels.jsonl'
    layout_path = tmp_path / 'cli_layout.jsonl'
    assert _cli(fake, 'tool', 'export_labels', f'file={labels_path}', 'kinds=["exec"]') == 0
    out_labels = json.loads(capsys.readouterr().out)
    assert out_labels['exec'] == 1 and out_labels['vtables'] == 0

    assert _cli(fake, 'tool', 'export_layout', f'file={layout_path}', 'types=["S"]') == 0
    out_layout = json.loads(capsys.readouterr().out)
    assert out_layout['structs'] == 1 and out_layout['fields'] == 1

    # Invalid kind fails cleanly with exit 1
    assert _cli(fake, 'tool', 'export_labels', f'file={labels_path}', 'kinds=["bogus"]') == 1
    assert error_of(capsys.readouterr().out)['kind'] == 'runtime'

    # MCP in --read-only mode serves both export_labels and export_layout.
    mcp_labels = tmp_path / 'mcp_labels.jsonl'
    mcp_layout = tmp_path / 'mcp_layout.jsonl'

    async def body(mcp):
        return (
            await mcp.call_tool('export_labels', {'file': str(mcp_labels), 'kinds': ['exec', 'vtable']}),
            await mcp.call_tool('export_layout', {'file': str(mcp_layout), 'types': ['S'], 'closure': 0}),
            await mcp.call_tool('export_layout', {'file': str(mcp_layout), 'types': [123]}),
        )

    r_labels, r_layout, r_bad = _run_mcp(fake, body, read_only=True)
    assert not r_labels.is_error and result_of(r_labels.content[0].text)['total'] == 2
    assert not r_layout.is_error and result_of(r_layout.content[0].text)['structs'] == 1
    assert r_bad.is_error and 'types must be array' in r_bad.content[0].text


def test_a_cut_local_result_names_no_session_to_rerun_with(fake):
    async def go():
        async with Client(fake.prefix, fake.pid, stall=5.0) as client:
            tools = Tools(client, CallLog('', client='test'))
            return tools.local_answer('export_labels', {'ok': True, 'value': {'rows': list(range(400))}}, 0.0,
                                      max_chars=200)
    more = ' '.join(json.loads(asyncio.run(go()).text)['digest']['more'])
    assert more.startswith('This tool keeps no session') and 'Rerun it with a session name' not in more
