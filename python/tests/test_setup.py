"""Workspace setup can be retried and an update changes only its managed files."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from reagentlive import setup


def bundle(root: Path, version: str):
    wheel = f'wheels/reagentlive-{version}-py3-none-any.whl'
    for name in (*setup.REQUIRED, wheel):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == wheel:
            with ZipFile(path, 'w') as archive:
                archive.writestr(f'reagentlive-{version}.dist-info/METADATA',
                                 f'Name: reagentlive\nVersion: {version}\n')
                archive.writestr('reagentlive/setup.py', version.encode())
        else:
            path.write_bytes(version.encode())
    manifest = {'schema': 1, 'version': version, 'public_revision': 'public', 'private_revision': 'private',
                'agent_protocol': 2, 'helper_protocol': 1,
                'artifacts': {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                              for name in (*setup.REQUIRED, wheel)}}
    (root / 'release.json').write_text(json.dumps(manifest), encoding='utf-8')
    return root


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    project = tmp_path / 'Workspace With Spaces'
    project.mkdir()
    monkeypatch.setenv('REAGENTLIVE_HOME', str(tmp_path / 'home'))   # console.json lands here, never in ~
    monkeypatch.setattr(setup, 'sysconfig', SimpleNamespace(get_platform=lambda: 'win-amd64'))

    def install(python, release):
        python.parent.mkdir(parents=True, exist_ok=True)
        python.touch()

    def check(python, release, **options):
        assert python.is_file()
        return {'version': release.version, **options}

    monkeypatch.setattr(setup, 'install_python', install)
    monkeypatch.setattr(setup, 'check_python', check)
    return project


def command(action: str, project: Path, release: Path | None = None, *extra: str):
    args = [action, '--project', str(project), *extra]
    if release is not None:
        args.extend(['--release-dir', str(release)])
    return setup.run(setup.parse_args(args))


def test_setup_rerun_keeps_other_servers_and_workspace_files(workspace, tmp_path):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    another = {'type': 'stdio', 'command': 'some-tool', 'args': ['serve']}
    mcp = workspace / '.mcp.json'
    mcp.write_text(json.dumps({'mcpServers': {'another': another}, 'extra': 42}), encoding='utf-8')
    script = workspace / 'lua' / 'my_script.lua'
    script.parent.mkdir()
    script.write_text('return 42\n', encoding='utf-8')
    user_agents = b'# Workspace\r\n\r\nExisting instructions.\r\n'
    (workspace / 'AGENTS.md').write_bytes(user_agents)
    custom_skill = workspace / setup.SKILL
    custom_skill.parent.mkdir(parents=True)
    custom_skill.write_text('Existing skill\n', encoding='utf-8')

    result = command('setup', workspace, release, '--client', 'claude-code')
    assert result['profile'] == 'core'
    assert result['prefix'] == 'reagentlive'
    assert result['dll'] == str(release / setup.PROFILES['core'].dll)
    assert '--read-only' not in result['mcp']['server']['args']
    assert json.loads((workspace / setup.RECORD).read_bytes())['approval'] == 'auto'
    assert result['mcp']['server']['env']['REAGENTLIVE_CODE'] == str(release / setup.HELPER)
    assert json.loads(mcp.read_bytes()) == {
        'mcpServers': {'another': another, 'reagentlive': result['mcp']['server']}, 'extra': 42}
    assert (workspace / 'AGENTS.md').read_bytes().startswith(user_agents)
    assert custom_skill.read_text(encoding='utf-8') == 'Existing skill\n'
    assert script.read_text(encoding='utf-8') == 'return 42\n'
    assert result['written']
    assert 'restart' not in result
    assert command('setup', workspace)['written'] == []

    result = command('check', workspace, None, '--live', '--pid', '42')
    assert result['checks'] == {'version': '0.8.0', 'prefix': 'reagentlive', 'live': True, 'pid': 42}


@pytest.mark.parametrize('damage', [
    'traversal', 'checksum', 'missing_core', 'missing_unreal', 'missing_helper', 'version', 'protocol',
])
def test_invalid_release_is_refused_before_workspace_changes(workspace, tmp_path, damage):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    manifest_path = release / 'release.json'
    manifest = json.loads(manifest_path.read_bytes())
    if damage == 'traversal':
        manifest['artifacts']['../escape.dll'] = '0' * 64
    elif damage == 'checksum':
        (release / setup.PROFILES['core'].dll).write_bytes(b'different contents')
    elif damage == 'missing_core':
        del manifest['artifacts'][setup.PROFILES['core'].dll]
    elif damage == 'missing_unreal':
        del manifest['artifacts'][setup.PROFILES['unreal'].dll]
    elif damage == 'missing_helper':
        del manifest['artifacts'][setup.HELPER]
    elif damage == 'version':
        manifest['version'] = '2.1.0'
    else:
        manifest['agent_protocol'] = 3
    manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(setup.SetupError):
        command('setup', workspace, release, '--client', 'cursor')
    assert list(workspace.iterdir()) == []


def test_failed_update_keeps_old_registration_and_data(workspace, tmp_path, monkeypatch):
    old = bundle(tmp_path / 'Release 1', '0.8.0')
    new = bundle(tmp_path / 'Release 2', '2.1.0')
    first = command('setup', workspace, old, '--client', 'copilot', '--approval', 'auto')
    record = workspace / setup.RECORD
    previous = record.read_bytes()

    def fail(*args, **kwargs):
        raise setup.SetupError('helper failed')

    with monkeypatch.context() as patch:
        patch.setattr(setup, 'check_python', fail)
        with pytest.raises(setup.SetupError, match='helper failed'):
            command('update', workspace, new)
    assert record.read_bytes() == previous
    assert json.loads((workspace / '.mcp.json').read_bytes())['mcpServers']['reagentlive'] == first['mcp']['server']

    result = command('update', workspace, new)
    current = json.loads(record.read_bytes())
    assert current['approval'] == 'auto'
    assert result['restart']
    assert current['runtime_dir'] == str(new)
    assert Path(first['mcp']['server']['command']).is_file()
    assert Path(first['dll']).read_bytes() == b'0.8.0'
    assert current['python'] != first['mcp']['server']['command']
    assert '--read-only' not in result['mcp']['server']['args']


def test_manual_config_and_mcp_name_collision(workspace, tmp_path):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    result = command('setup', workspace, release)
    assert result['client'] == 'manual'
    assert 'file' not in result['mcp']
    assert Path(result['mcp']['server']['command']).is_absolute()
    assert not (workspace / '.mcp.json').exists()

    mcp = workspace / '.mcp.json'
    config = b'{"mcpServers":{"reagentlive":{"command":"custom-server"}}}\n'
    mcp.write_bytes(config)
    with pytest.raises(setup.SetupError, match='already in use'):
        command('setup', workspace, release, '--client', 'claude-code')
    assert mcp.read_bytes() == config


def test_update_switches_mcp_file_and_keeps_unrelated_entries(workspace, tmp_path):
    old = bundle(tmp_path / 'Release 1', '0.8.0')
    new = bundle(tmp_path / 'Release 2', '2.1.0')
    mcp = workspace / '.mcp.json'
    other = {'command': 'user-server'}
    mcp.write_text(json.dumps({'mcpServers': {'other': other}}), encoding='utf-8')
    command('setup', workspace, old, '--client', 'claude-code', '--approval', 'auto')
    with pytest.raises(setup.SetupError, match='Use update'):
        command('setup', workspace, new)
    result = command('update', workspace, new, '--client', 'cursor', '--approval', 'read-only')
    assert json.loads(mcp.read_bytes()) == {'mcpServers': {'other': other}}
    cursor = workspace / '.cursor/mcp.json'
    assert json.loads(cursor.read_bytes()) == {'mcpServers': {'reagentlive': result['mcp']['server']}}
    assert result['mcp']['server']['args'][-1] == '--read-only'

    config = b'{"mcpServers":{"reagentlive":{"command":"user-server"}}}\n'
    cursor.write_bytes(config)
    command('setup', workspace, new, '--client', 'manual')
    assert cursor.read_bytes() == config

    result = command('setup', workspace, new, '--client', 'claude-code')
    assert 'manual_cleanup' in result
    result = command('setup', workspace, new, '--client', 'copilot')
    assert json.loads(mcp.read_bytes())['mcpServers']['reagentlive'] == result['mcp']['server']


def test_rerun_repairs_bad_environment_without_replacing_it(workspace, tmp_path, monkeypatch):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    original = command('setup', workspace, release)['mcp']['server']['command']
    good_check = setup.check_python

    def check(python, release, **options):
        if str(python) == original:
            raise setup.SetupError('corrupt runtime')
        return good_check(python, release, **options)

    monkeypatch.setattr(setup, 'check_python', check)
    repaired = command('setup', workspace, release)['mcp']['server']['command']
    assert repaired != original
    assert Path(original).is_file()
    assert command('check', workspace)['mcp']['server']['command'] == repaired


def test_first_setup_ignores_environment_without_workspace_record(workspace, tmp_path, monkeypatch):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    fingerprint = setup.Release.read(release).fingerprint[:24]
    preexisting = workspace / f'.reagentlive/venvs/{fingerprint}/Scripts/python.exe'
    preexisting.parent.mkdir(parents=True)
    preexisting.write_bytes(b'unknown interpreter')
    good_check = setup.check_python

    def check(python, release, **options):
        assert python != preexisting
        return good_check(python, release, **options)

    monkeypatch.setattr(setup, 'check_python', check)
    result = command('setup', workspace, release)
    assert result['mcp']['server']['command'] != str(preexisting)
    assert preexisting.read_bytes() == b'unknown interpreter'


def test_install_reloads_existing_mcp_entries_after_pip(workspace, tmp_path, monkeypatch):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    install = setup.install_python
    mcp = workspace / '.mcp.json'
    other = {'command': 'configured-during-install'}

    def install_with_edit(python, release):
        install(python, release)
        mcp.write_text(json.dumps({'mcpServers': {'other': other}}), encoding='utf-8')

    monkeypatch.setattr(setup, 'install_python', install_with_edit)
    command('setup', workspace, release, '--client', 'claude-code')
    assert json.loads(mcp.read_bytes())['mcpServers']['other'] == other


@pytest.mark.parametrize(('archive', 'matches'), [
    ({'hash': 'sha256=valid'}, True),
    ({'hashes': {'sha256': 'valid'}}, True),
    ({'hashes': {'sha256': 'different'}, 'hash': 'sha256=valid'}, False),
    ({'hash': 'sha512=valid'}, False),
])
def test_wheel_provenance_supports_python_311_bundled_pip(archive, matches):
    assert setup.installed_wheel_matches({'archive_info': archive}, 'valid') is matches


@pytest.mark.parametrize(('name', 'prefix', 'dll'), [
    ('core', 'reagentlive', 'bin/reagentlive-core.dll'),
    ('unreal', 'reagentlive-ue', 'bin/reagentlive-unreal.dll'),
])
def test_profiles_select_matching_dll_prefix_and_live_check(workspace, tmp_path, name, prefix, dll):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    result = command('setup', workspace, release, '--profile', name, '--client', 'claude-code')
    assert result['profile'] == name
    assert result['prefix'] == prefix
    assert result['dll'] == str(release / dll)
    assert result['mcp']['server']['args'][:6] == ['-I', '-m', 'reagentlive', 'mcp', '--project', str(workspace)]
    record = json.loads((workspace / setup.RECORD).read_bytes())
    assert (record['profile'], record['prefix']) == (name, prefix)

    checked = command('check', workspace, None, '--live', '--pid', '7')
    assert checked['profile'] == name
    assert checked['prefix'] == prefix
    assert checked['dll'] == str(release / dll)
    assert checked['checks'] == {'version': '0.8.0', 'prefix': prefix, 'live': True, 'pid': 7}


def test_profile_is_preserved_across_updates_and_can_switch(workspace, tmp_path):
    old = bundle(tmp_path / 'Release 1', '0.8.0')
    new = bundle(tmp_path / 'Release 2', '2.1.0')
    command('setup', workspace, old, '--profile', 'unreal', '--client', 'claude-code')

    kept = command('update', workspace, new)
    assert kept['profile'] == 'unreal'
    assert kept['prefix'] == 'reagentlive-ue'
    assert kept['dll'] == str(new / 'bin/reagentlive-unreal.dll')

    switched = command('setup', workspace, new, '--profile', 'core')
    assert switched['profile'] == 'core'
    assert switched['prefix'] == 'reagentlive'
    assert switched['dll'] == str(new / 'bin/reagentlive-core.dll')
    assert switched['restart']
    mcp = json.loads((workspace / '.mcp.json').read_bytes())
    assert '--prefix' not in mcp['mcpServers']['reagentlive']['args']   # one server for every agent

    moved = command('update', workspace, old, '--profile', 'unreal', '--client', 'cursor')
    assert moved['profile'] == 'unreal'
    assert json.loads((workspace / '.mcp.json').read_bytes()) == {'mcpServers': {}}
    cursor = json.loads((workspace / '.cursor/mcp.json').read_bytes())
    assert '--prefix' not in cursor['mcpServers']['reagentlive']['args']


def test_manual_profile_change_needs_no_cleanup_and_record_tampering_fails_check(workspace, tmp_path):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    command('setup', workspace, release, '--profile', 'core')
    changed = command('setup', workspace, release, '--profile', 'unreal')
    assert changed['restart']
    assert 'manual_cleanup' not in changed   # the server serves every agent: a profile picks only the DLL

    record_path = workspace / setup.RECORD
    record = json.loads(record_path.read_bytes())
    record['prefix'] = 'reagentlive'
    record_path.write_text(json.dumps(record), encoding='utf-8')
    with pytest.raises(setup.SetupError, match='does not match'):
        command('check', workspace)

    record['profile'] = 'unknown'
    record_path.write_text(json.dumps(record), encoding='utf-8')
    with pytest.raises(setup.SetupError, match='invalid profile'):
        command('check', workspace)

    assert not setup.managed_server({'command': str(workspace / '.reagentlive/venvs/x/Scripts/python.exe'),
                                     'args': ['-I', '-m', 'reagentlive', 'mcp', '--project',
                                              str(workspace / 'elsewhere')]}, workspace)


def test_setup_and_update_write_console_json_keeping_the_switch(workspace, tmp_path):
    release = bundle(tmp_path / 'Release 1', '0.8.0')
    result = command('setup', workspace, release)
    path = tmp_path / 'home' / 'console.json'
    first = json.loads(path.read_bytes())
    python = json.loads((workspace / setup.RECORD).read_bytes())['python']
    assert first == {'console': True, 'command': f'"{python}" -I -m reagentlive console'}
    assert result['console'] == {'file': str(path), 'console': True} and str(path) in result['written']
    # The user turned it off (a BOM from PowerShell, another key of theirs): an update keeps both and
    # rewrites the command for the new venv.
    path.write_bytes(b'\xef\xbb\xbf' + json.dumps({'console': False, 'command': 'old', 'mine': 1}).encode())
    newer = bundle(tmp_path / 'Release 2', '0.8.1')
    command('update', workspace, newer)
    second = json.loads(path.read_bytes())
    python = json.loads((workspace / setup.RECORD).read_bytes())['python']
    assert second == {'console': False, 'command': f'"{python}" -I -m reagentlive console', 'mine': 1}


def test_the_console_command_writes_console_json_for_a_checkout(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('REAGENTLIVE_HOME', str(tmp_path / 'home'))
    python = tmp_path / 'venv' / 'Scripts' / 'python.exe'
    assert setup.main(['console', '--python', str(python)]) == 0
    path = tmp_path / 'home' / 'console.json'
    assert json.loads(path.read_bytes()) == {'console': True, 'command': f'"{python}" -I -m reagentlive console'}
    assert json.loads(capsys.readouterr().out)['ok']
    assert setup.main(['console', '--python', str(python), '--console', 'off']) == 0
    assert json.loads(path.read_bytes())['console'] is False
    assert setup.main(['console', '--python', str(python)]) == 0   # kept off
    assert json.loads(path.read_bytes())['console'] is False
