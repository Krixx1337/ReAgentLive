"""A host project's verbs and scripts (--project): loading, the MCP tools, the CLI command, describe."""
import asyncio
import json
import os
import textwrap

import pytest
from mcp import Client as McpClient

from conftest import error_of, result_of
from reagentlive import scripts
from reagentlive.cli import main as cli_main
from reagentlive.client import Client
from reagentlive.log import CallLog
from reagentlive.mcp import build
from reagentlive.mcp.server import tool_list
from reagentlive.verbs import Tools
from reagentlive.verbs.project import ProjectError, load
from reagentlive.verbs.targets import Pool

VERBS = '''
from reagentlive.verbs.project import HostVerb

VERBS = [
    HostVerb('where', 'The local things.', 'lua/where.lua',
             properties={'depth': {'type': 'integer', 'minimum': 1}},
             args=lambda a: [a.get('depth', 2)]),
    HostVerb('poke', 'Changes the target.', ('lua/lib/help.lua', 'lua/where.lua'), mutating=True),
]
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(scripts, '_ADDED', [])
    (tmp_path / 'lua').mkdir()
    (tmp_path / 'lua' / 'where.lua').write_text('-- where.lua: the local things.\n-- needs: ue\nreturn ...\n',
                                                encoding='utf-8')
    (tmp_path / 'lua' / 'lib').mkdir()
    (tmp_path / 'lua' / 'lib' / 'help.lua').write_text('-- help.lua: shared.\nfunction helped() end\n',
                                                       encoding='utf-8')
    (tmp_path / 'verbs.py').write_text(VERBS, encoding='utf-8')
    return tmp_path


def reserved():
    return frozenset(tool.name for tool in tool_list(False))


def test_load_checks_the_verbs_and_adds_the_script_folder(project):
    loaded = load(str(project), reserved())
    assert set(loaded.verbs) == {'where', 'poke'}
    assert loaded.verbs['where'].schema()['properties']['depth'] == {'type': 'integer', 'minimum': 1}
    assert {'session', 'timeout', 'max_chars'} <= set(loaded.verbs['where'].schema()['properties'])
    rows = scripts.index('where')
    assert [row['purpose'] for row in rows] == ['the local things.'] and rows[0]['needs'] == 'ue'
    (project.parent / 'outside.lua').write_text('return 1', encoding='utf-8')
    for broken, why in ((VERBS.replace("'where'", "'find'"), 'taken'),
                        (VERBS.replace("'lua/lib/help.lua'", "'lua/gone.lua'"), 'missing'),
                        (VERBS.replace("'lua/lib/help.lua'", "'../outside.lua'"), 'outside'),
                        (VERBS.replace("{'type': 'integer', 'minimum': 1}", "{'minimum': 1}"), 'needs a type'),
                        (VERBS.replace("'poke'", "'Poke'"), 'lower case')):
        (project / 'verbs.py').write_text(broken, encoding='utf-8')
        with pytest.raises(ProjectError, match=why):
            load(str(project), reserved())


def test_host_verbs_are_tools_that_run_their_file(fake, project):
    loaded = load(str(project), reserved())

    async def go(read_only):
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), read_only=read_only, project=loaded)
        try:
            async with McpClient(server) as mcp:
                listed = {tool.name: tool for tool in (await mcp.list_tools()).tools}
                if read_only:
                    return listed, None, None
                ran = await mcp.call_tool('where', {'depth': 3, 'session': 's'})
                wrong = await mcp.call_tool('where', {'depth': 0})
                poked = await mcp.call_tool('poke', {})
                return listed, (ran, wrong, poked), None
        finally:
            await client.close()
    listed, (ran, wrong, poked), _ = asyncio.run(go(False))
    assert listed['where'].annotations.read_only_hint and listed['poke'].annotations.destructive_hint
    assert not ran.is_error and result_of(ran.content[0].text) == [3]
    request = fake.requests[0]
    assert request.args == [3] and request.body['files'][-1]['name'].endswith('where.lua')
    assert request.body.get('mutating') is None and fake.requests[1].body['mutating'] is True
    assert wrong.is_error and 'depth must be at least 1' in wrong.content[0].text
    assert not poked.is_error and len(fake.requests) == 2
    names = [os.path.basename(f['name']) for f in fake.requests[1].body['files'][-2:]]
    assert names == ['help.lua', 'where.lua']
    only, _, _ = asyncio.run(go(True))
    assert 'where' in only and 'poke' not in only


def test_the_cli_runs_a_host_verb(fake, project, capsys):
    common = ['--prefix', fake.prefix, '--pid', str(fake.pid), '--log', '', '--project', str(project)]
    assert cli_main(['verb', 'where', 'depth=4'] + common) == 0
    assert result_of(capsys.readouterr().out) == [4]
    assert cli_main(['verb', 'nothing'] + common) == 2
    assert error_of(capsys.readouterr().out) == {'kind': 'usage', 'message': "no host verb 'nothing'; verbs: where, poke"}
    (project / 'verbs.py').write_text(textwrap.dedent('VERBS = [1]'), encoding='utf-8')
    with pytest.raises(SystemExit) as stopped:
        cli_main(['verb', 'where'] + common)
    assert stopped.value.code == 2


def test_the_server_starts_with_a_project_and_no_agent(project):
    loaded = load(str(project), reserved())

    async def go():
        client = Client('nobody-here', None, stall=1.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), project=loaded)
        try:
            async with McpClient(server) as mcp:
                tools = (await mcp.list_tools()).tools
                return tools, await mcp.call_tool('where', {})
        finally:
            await client.close()
    tools, answer = asyncio.run(go())
    for tool in tools:
        json.dumps(tool.input_schema)
        assert tool.input_schema['type'] == 'object'
    assert answer.is_error and error_of(answer.content[0].text)['kind'] == 'agent'


def test_a_host_verb_runs_under_its_deadline_unless_the_call_gives_one(fake, project):
    from reagentlive.verbs.project import HOST_DEADLINE_US
    loaded = load(str(project), reserved())

    async def go():
        client = Client(fake.prefix, fake.pid, stall=5.0)
        server = build(Pool.of(Tools(client, CallLog('', client='mcp'))), project=loaded)
        try:
            async with McpClient(server) as mcp:
                await mcp.call_tool('where', {})
                await mcp.call_tool('where', {'deadline_us': 12000})
                return await mcp.call_tool('where', {'deadline_us': 0})
        finally:
            await client.close()
    refused = asyncio.run(go())
    assert [request.body.get('deadline') for request in fake.requests] == [HOST_DEADLINE_US, 12000]
    assert refused.is_error and 'deadline_us must be at least 1' in refused.content[0].text
