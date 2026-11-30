"""The scripts' index (reagentlive.scripts): every shipped script carries a whole header, and `describe` lists the
scripts matching its filter, the host's folders too."""
import asyncio
import os

from reagentlive import scripts

FIELDS = ('args:', 'returns:', 'example:', 'needs:')


def test_every_shipped_script_has_a_whole_header():
    paths = []
    for folder, dirs, files in os.walk(scripts.SHIPPED):
        paths += [os.path.join(folder, name) for name in files if name.endswith('.lua')]
    assert len(paths) >= 12  # the library's files and the starter scripts
    for path in paths:
        with open(path, encoding='utf-8') as handle:
            head = []
            for line in handle:
                if not line.startswith('--'):
                    break
                head.append(line[2:].strip())
        assert head and head[0].startswith(os.path.basename(path) + ':'), path
        if os.sep + 'lib' + os.sep in path:  # library parts say what they define and need
            assert any(line.startswith('needs:') for line in head), path
            continue
        for field in FIELDS:
            assert any(line.startswith(field) for line in head), (path, field)
        # The example names the script where it sits: lua/ under the checkout's root.
        example = next(line for line in head if line.startswith('example:'))
        shown = 'lua/' + os.path.relpath(path, scripts.SHIPPED).replace(os.sep, '/')
        assert f"file = '{shown}'" in example, (path, example)


def test_index_lists_starters_not_the_library_and_filters(tmp_path, monkeypatch):
    rows = scripts.index()
    files = [row['file'] for row in rows]
    assert any(f.endswith('lua/pointer_chain.lua') for f in files)
    assert any(f.endswith('lua/ue/actors.lua') for f in files)
    assert not any('/lib/' in f for f in files)
    chain = [row for row in rows if row['file'].endswith('pointer_chain.lua')][0]
    assert chain['purpose'].startswith('follows a pointer chain') and chain['needs'] == '(none)'
    assert [row['file'] for row in scripts.index('VTABLE')] == [f for f in files if 'vtable' in f.lower()]
    own = tmp_path / 'host'
    own.mkdir()
    (own / 'players.lua').write_text('-- players.lua: the players and their teams\n-- needs: ue\nreturn 1\n')
    monkeypatch.setenv(scripts.FOLDERS_ENV, str(own))
    found = scripts.index('players')
    assert len(found) == 1 and found[0]['purpose'] == 'the players and their teams' and found[0]['needs'] == 'ue'


def test_describe_adds_the_matching_scripts(monkeypatch):
    from reagentlive.client.client import Outcome
    from reagentlive.verbs import Tools

    class Client:
        view, pid = None, 1

        async def run(self, **keys):
            return Outcome({'ok': True, 'value': {'ops': [], 'modules': []}}, 0, None)
    answer = asyncio.run(Tools(Client()).describe('chain'))
    assert 'pointer_chain.lua' in answer.text and 'follows a pointer chain' in answer.text
    answer = asyncio.run(Tools(Client()).describe('no such text anywhere'))
    assert 'scripts' not in answer.text


def test_the_library_lists_its_functions_from_the_headers(tmp_path):
    rows = scripts.library('unreal')
    by = {row['fn'].split('(')[0].split('{')[0]: row for row in rows}
    assert by['unreal.each']['fn'] == 'unreal.each{class, fields, outer, live, max, where}'
    assert by['unreal.each']['doc'].startswith("one row per object with the chosen fields' values")
    assert {'unreal.ref', 'unreal.describe', 'unreal.type', 'unreal.get', 'unreal.call_pure'} <= set(by)
    assert all(name.startswith('unreal.') and 'file' not in row for name, row in by.items())
    assert {row['fn'] for row in scripts.library('shape.')} >= {'shape.nonzero(x)', 'shape.limit(list, n)'}
    host = tmp_path / 'host'
    (host / 'lib').mkdir(parents=True)
    (host / 'lib' / 'mine.lua').write_text(
        '-- mine.lua: a host library.\n-- M.one(x [, {n}]): the first one,\n--   or nil; M.two(): the second.\n'
        '-- x: not an entry.\n-- needs: ue\nM = {}\n', encoding='utf-8')
    found = scripts.library('m.', roots=[str(host)])
    assert [(row['fn'], row['doc']) for row in found] == [('M.one(x [, {n}])', 'the first one, or nil'),
                                                         ('M.two()', 'the second')]
    assert found[0]['file'].endswith('lib/mine.lua')


def test_describe_adds_the_matching_library_functions():
    from reagentlive.client.client import Outcome
    from reagentlive.verbs import Tools

    class Client:
        view, pid = None, 1

        async def run(self, **keys):
            return Outcome({'ok': True, 'value': {'ops': [], 'modules': []}}, 0, None)
    answer = asyncio.run(Tools(Client()).describe('unreal'))
    assert 'unreal.each{class, fields, outer, live, max, where}' in answer.text
