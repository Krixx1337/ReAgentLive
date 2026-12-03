"""A host project (--project): its scripts folder joins describe's list, lua_read runs its files (a project
library first), the CLI's `tool` reaches them, and a broken names config stops it at start."""
import asyncio
import json
import os

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from reagentlive import scripts
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.verbs import Tools
from reagentlive.verbs.project import ProjectError, load
from reagentlive.verbs.targets import Pool


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(scripts, '_ADDED', [])
    (tmp_path / 'lua').mkdir()
    (tmp_path / 'lua' / 'where.lua').write_text('-- where.lua: the local things.\n-- needs: ue\nreturn ...\n',
                                                encoding='utf-8')
    (tmp_path / 'lua' / 'lib').mkdir()
    (tmp_path / 'lua' / 'lib' / 'help.lua').write_text('-- help.lua: shared.\nfunction helped() end\n',
                                                       encoding='utf-8')
    return tmp_path


def test_load_adds_the_script_folder_and_checks_the_names(project):
    loaded = load(str(project))
    assert loaded.names is None and loaded.serves(None)
    rows = scripts.index('where')
    assert [row['purpose'] for row in rows] == ['the local things.'] and rows[0]['needs'] == 'ue'
    (project / 'reagentlive.json').write_text(json.dumps({'names': {'enabled': 'yes'}}), encoding='utf-8')
    with pytest.raises(ProjectError, match='names is'):
        load(str(project))
    with pytest.raises(ProjectError, match='no such folder'):
        load(str(project / 'gone'))


def test_lua_read_runs_a_project_library_then_its_script(fake, project):
    loaded = load(str(project))
    files = [str(project / 'lua' / 'lib' / 'help.lua'), str(project / 'lua' / 'where.lua')]

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), project=loaded)
        try:
            async with McpClient(server) as mcp:
                return await mcp.call_tool('lua_read', {'file': files, 'args': [3]})
        finally:
            await client.close()
    ran = asyncio.run(go())
    assert not ran.is_error and result_of(ran.content[0].text) == [3]
    names = [os.path.basename(f['name']) for f in fake.requests[0].body['files'][-2:]]
    assert names == ['help.lua', 'where.lua'] and fake.requests[0].body.get('mutating') is None


def test_the_cli_tool_runs_a_project_script(fake, project, capsys):
    common = ['--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', '--project', str(project)]
    assert cli_main(['tool', 'lua_read', f'file={project / "lua" / "where.lua"}', 'args=[4]'] + common) == 0
    assert result_of(capsys.readouterr().out) == [4]
    assert cli_main(['tool', 'nothing'] + common) == 2
    assert error_of(capsys.readouterr().out)['kind'] == 'usage'
    (project / 'reagentlive.json').write_text('{"names": 1}', encoding='utf-8')
    with pytest.raises(SystemExit) as stopped:
        cli_main(['tool', 'lua_read', 'chunk=return 1'] + common)
    assert stopped.value.code == 2


def test_the_server_starts_with_a_project_and_no_agent(project):
    loaded = load(str(project))

    async def go():
        client = Client('nobody-here', None, stall=1.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), project=loaded)
        try:
            async with McpClient(server) as mcp:
                tools = (await mcp.list_tools()).tools
                return tools, await mcp.call_tool('lua_read', {'file': str(project / 'lua' / 'where.lua')})
        finally:
            await client.close()
    tools, answer = asyncio.run(go())
    for tool in tools:
        json.dumps(tool.input_schema)
        assert tool.input_schema['type'] == 'object'
    assert answer.is_error and error_of(answer.content[0].text)['kind'] == 'agent'
