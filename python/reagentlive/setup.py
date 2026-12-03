"""Install and check a local ReAgentLive release for a workspace.

This file also runs directly from the bundle with only the Python standard
library. The installed wheel performs runtime checks after verification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import ntpath
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path, PureWindowsPath
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

@dataclass(frozen=True)
class Profile:
    name: str
    prefix: str
    dll: str


AGENT_PROTOCOL = HELPER_PROTOCOL = 1
PROFILES = {
    'core': Profile('core', 'reagentlive', 'bin/reagentlive-core.dll'),
    'unreal': Profile('unreal', 'reagentlive-ue', 'bin/reagentlive-unreal.dll'),
}
DEFAULT_PROFILE = 'core'
PREFIXES = frozenset(profile.prefix for profile in PROFILES.values())
HELPER = 'bin/reagentlive-code.exe'
SKILL = '.claude/skills/reagentlive/SKILL.md'
RECORD = 'reagentlive.json'
REQUIRED = (*(profile.dll for profile in PROFILES.values()), HELPER, SKILL, 'setup.ps1', 'python/reagentlive/setup.py')
SKILL_PATHS = (SKILL, '.agents/skills/reagentlive/SKILL.md')
POINTER = '<!-- reagentlive setup pointer -->'
AGENTS_BEGIN = '<!-- reagentlive setup -->'
AGENTS_END = '<!-- /reagentlive setup -->'
MCP_FILES = {
    'claude-code': ('.mcp.json', 'mcpServers'),
    'cursor': ('.cursor/mcp.json', 'mcpServers'),
    'copilot': ('.mcp.json', 'mcpServers'),
}
CLIENTS = (*MCP_FILES, 'manual')
APPROVALS = ('read-only', 'auto', 'bypass')
DEFAULT_APPROVAL = 'auto'
CONSOLE_FILE = 'console.json'


class SetupError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SetupError(message)


def json_object(raw: bytes, path: Path) -> dict:
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'duplicate key {key!r}')
            result[key] = value
        return result

    try:
        result = json.loads(raw, object_pairs_hook=object_pairs)
    except ValueError as error:
        raise SetupError(f'{path}: {error}') from error
    if not isinstance(result, dict):
        raise SetupError(f'{path}: expected a JSON object')
    return result


def read_object(path: Path) -> dict:
    return json_object(path.read_bytes(), path) if path.exists() else {}


def artifact_path(root: Path, name: str) -> Path:
    is_reserved = getattr(ntpath, 'isreserved', None)
    parts = name.split('/')
    if any(not re.fullmatch(r'[A-Za-z0-9_.-]+', part) or part.endswith('.')
           or (is_reserved(part) if is_reserved else PureWindowsPath(part).is_reserved())
           for part in parts):
        raise SetupError(f'Invalid relative artifact path {name!r}')
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise SetupError(f'Artifact {name!r} is missing or outside {root}')
    return path


def wheel_version(wheel: Path, bootstrap_hash: str) -> str:
    try:
        with ZipFile(wheel) as archive:
            metadata = [item for item in archive.infolist() if item.filename.endswith('.dist-info/METADATA')]
            if len(metadata) != 1 or metadata[0].file_size > 64 * 1024:
                raise SetupError(f'{wheel.name} has invalid distribution metadata')
            package = BytesParser().parsebytes(archive.read(metadata[0]))
            bootstrap = [item for item in archive.infolist() if item.filename == 'reagentlive/setup.py']
            if len(bootstrap) != 1 or bootstrap[0].file_size > 128 * 1024:
                raise SetupError(f'{wheel.name} is missing a valid setup module')
            if hashlib.sha256(archive.read(bootstrap[0])).hexdigest() != bootstrap_hash:
                raise SetupError('Wheel setup module does not match the bundled bootstrap')
    except BadZipFile as error:
        raise SetupError(f'{wheel.name} is not a readable wheel: {error}') from error
    version = package.get('Version')
    if package.get('Name') != 'reagentlive' or not version:
        raise SetupError(f'{wheel.name} is missing ReAgentLive distribution metadata')
    return version


@dataclass(frozen=True)
class Release:
    root: Path
    version: str
    fingerprint: str
    wheel: Path
    wheel_hash: str

    @classmethod
    def read(cls, root: Path) -> Release:
        root = root.resolve()
        path = root / 'release.json'
        raw = path.read_bytes()
        manifest = json_object(raw, path)
        for key, expected in (('schema', 1), ('agent_protocol', AGENT_PROTOCOL),
                              ('helper_protocol', HELPER_PROTOCOL)):
            if type(manifest.get(key)) is not int or manifest[key] != expected:
                raise SetupError(f'{path} needs {key} {expected}')
        for key in ('version', 'public_revision', 'private_revision'):
            if not isinstance(manifest.get(key), str) or not manifest[key].strip():
                raise SetupError(f'{path} needs {key}')
        artifacts = manifest.get('artifacts')
        if not isinstance(artifacts, dict):
            raise SetupError(f'{path} needs an artifacts object')
        missing = [name for name in REQUIRED if name not in artifacts]
        wheels = [name for name in artifacts if re.fullmatch(r'wheels/reagentlive-[^/]+\.whl', name)]
        if missing:
            raise SetupError(f'{path} is missing required artifacts: {", ".join(missing)}')
        if len(wheels) != 1:
            raise SetupError(f'{path} needs one ReAgentLive wheel under wheels/')
        if len(set(name.casefold() for name in artifacts)) != len(artifacts):
            raise SetupError(f'{path} contains case-insensitive duplicate artifact paths')
        for name, expected in artifacts.items():
            artifact = artifact_path(root, name)
            if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', expected):
                raise SetupError(f'Invalid SHA-256 for {name!r}')
            with artifact.open('rb') as handle:
                checksum = hashlib.file_digest(handle, 'sha256').hexdigest()
            if checksum != expected.lower():
                raise SetupError(f'SHA-256 mismatch for {name!r}')
        wheel = root / wheels[0]
        version = manifest['version']
        if wheel_version(wheel, artifacts['python/reagentlive/setup.py'].lower()) != version:
            raise SetupError(f'Wheel distribution version does not match release version {version!r}')
        return cls(root, version, hashlib.sha256(raw).hexdigest(), wheel, artifacts[wheels[0]].lower())

    def python(self, project: Path, previous: str | None = None) -> Path:
        group = self.fingerprint[:24]
        if isinstance(previous, str):
            saved = Path(previous)
            if (saved.parent.parent.parent == project / '.reagentlive/venvs'
                    and saved.parent.name == 'Scripts' and saved.name == 'python.exe'
                    and re.fullmatch(group + r'(?:-[0-9a-f]{12})?', saved.parent.parent.name)):
                return managed_path(project, saved.relative_to(project).as_posix())
        return managed_path(project, f'.reagentlive/venvs/{group}-{uuid4().hex[:12]}/Scripts/python.exe')


def managed_path(project: Path, relative: str) -> Path:
    path = project / relative
    if path.is_symlink() or not path.resolve().is_relative_to(project):
        raise SetupError(f'{path} links outside the workspace or is a symlink')
    return path


@contextmanager
def workspace_lock(project: Path):
    if sys.platform != 'win32':
        yield
        return
    import msvcrt

    path = managed_path(project, '.reagentlive/setup.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise SetupError(f'Another setup or update is using {project}. Retry after it finishes.') from error
        yield


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode('utf-8')


def emit_changes(changes: dict[Path, bytes]):
    previous = {path: path.read_bytes() if path.exists() else None for path in changes}
    written = []
    try:
        for path, content in changes.items():
            if content != previous[path]:
                atomic_write(path, content)
                written.append(path)
    except OSError:
        for path in reversed(written):
            if previous[path] is None:
                path.unlink()
            else:
                atomic_write(path, previous[path])
        raise
    return [str(path) for path in written]


def home_folder() -> Path:
    """ReAgentLive's per-user folder: REAGENTLIVE_HOME, else ~/.reagentlive (as reagentlive.paths says)."""
    return Path(os.environ.get('REAGENTLIVE_HOME') or Path(os.path.expanduser('~')) / '.reagentlive')


def console_settings(python: Path, on: bool | None = None) -> tuple[Path, dict]:
    """console.json, which a host reads on inject to open the status window: the command runs this python's
    `reagentlive console` (the host appends --prefix, --pid and --close-with-game). `console` keeps its value
    (true when there is none) unless on is given; other keys are kept."""
    path = home_folder() / CONSOLE_FILE
    try:
        current = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        current = {}
    if not isinstance(current, dict):
        current = {}
    kept = current.get('console')
    value = on if on is not None else kept if isinstance(kept, bool) else True
    return path, {**current, 'console': value, 'command': f'"{python}" -I -m reagentlive console'}


def server_for(project: Path, release: Release, python: Path, profile: Profile, approval: str) -> dict:
    args = ['-I', '-m', 'reagentlive', 'mcp', '--prefix', profile.prefix, '--project', str(project)]
    if approval == 'read-only':
        args.append('--read-only')
    return {'type': 'stdio', 'command': str(python), 'args': args,
            'env': {'REAGENTLIVE_CODE': str(release.root / HELPER)}}


def managed_server(entry: dict, project: Path) -> bool:
    # Match our launcher and workspace before replacing a same-named entry.
    args = entry.get('args')
    command = entry.get('command')
    return (isinstance(args, list) and len(args) >= 8
            and args[:5] == ['-I', '-m', 'reagentlive', 'mcp', '--prefix']
            and isinstance(args[5], str) and args[5] in PREFIXES
            and args[6:8] == ['--project', str(project)]
            and isinstance(command, str)
            and Path(command).is_absolute()
            and Path(command).is_relative_to(project / '.reagentlive/venvs'))


def mcp_config(path: Path, key: str, project: Path, server: dict) -> dict:
    config = read_object(path)
    servers = config.setdefault(key, {})
    if not isinstance(servers, dict):
        raise SetupError(f'{path}: {key} must be a JSON object')
    existing = servers.get('reagentlive', {})
    if 'reagentlive' in servers and (not isinstance(existing, dict) or not managed_server(existing, project)):
        raise SetupError(f'{path}: the reagentlive MCP name is already in use')
    env = existing.get('env', {})
    if not isinstance(env, dict):
        raise SetupError(f'{path}: the reagentlive MCP env must be a JSON object')
    servers['reagentlive'] = {**existing, **server, 'env': {**env, **server['env']}}
    return config


def text_block(path: Path, start: str, end: str, body: str) -> bytes:
    raw = path.read_bytes() if path.exists() else b''
    old = raw.decode('utf-8')
    ending = '\r\n' if '\r\n' in old else '\n'
    block = (start + '\n' + body + '\n' + end).replace('\n', ending)
    if start in old or end in old:
        if old.count(start) != 1 or old.count(end) != 1 or old.index(start) > old.index(end):
            raise SetupError(f'{path}: incomplete or repeated ReAgentLive block')
        first, after = old.index(start), old.index(end) + len(end)
        return (old[:first] + block + old[after:]).encode('utf-8')
    separator = '' if not old else ending if old.endswith('\n') else ending * 2
    return (old + separator + block + ending).encode('utf-8')


def workspace_changes(project: Path, release: Release, current: dict, record: dict,
                      server: dict) -> dict[Path, bytes]:
    changes = {}
    client = record['client']
    previous = current.get('client')
    if isinstance(previous, str) and previous in MCP_FILES and MCP_FILES[previous] != MCP_FILES.get(client):
        relative, key = MCP_FILES[previous]
        path = managed_path(project, relative)
        config = read_object(path)
        servers = config.get(key, {})
        if not isinstance(servers, dict):
            raise SetupError(f'{path}: {key} must be a JSON object')
        entry = servers.get('reagentlive')
        if isinstance(entry, dict) and managed_server(entry, project):
            del servers['reagentlive']
            changes[path] = json_bytes(config)
    if client in MCP_FILES:
        relative, key = MCP_FILES[client]
        path = managed_path(project, relative)
        changes[path] = json_bytes(mcp_config(path, key, project, server))
    skill = (release.root / SKILL).as_posix()
    agents = ('## ReAgentLive\n\n'
              '- Read the ReAgentLive skill before using the MCP tools. The installed copy is at '
              f'`{skill}`.\n'
              '- The workspace settings and approval mode are in `reagentlive.json`.\n'
              f'- To check this installation, run `setup.ps1 -Action Check` from `{release.root.as_posix()}` '
              'with this workspace as `-Project`.')
    agents_path = managed_path(project, 'AGENTS.md')
    changes[agents_path] = text_block(agents_path, AGENTS_BEGIN, AGENTS_END, agents)
    for relative in SKILL_PATHS:
        path = managed_path(project, relative)
        if path.exists() and POINTER not in path.read_text(encoding='utf-8'):
            continue
        if path == release.root / SKILL:
            continue
        changes[path] = ('---\nname: reagentlive\n'
                         'description: Use ReAgentLive to inspect a running Windows x64 application.\n'
                         f'---\n\n{POINTER}\n\nRead and follow the installed skill at `{skill}`.\n').encode('utf-8')
    ignore = managed_path(project, '.reagentlive/.gitignore')
    old_ignore = ignore.read_bytes() if ignore.exists() else b''
    missing = [line for line in (b'/venvs/', b'/setup.lock') if line not in old_ignore.splitlines()]
    if missing:
        ending = b'' if not old_ignore or old_ignore.endswith(b'\n') else b'\n'
        changes[ignore] = old_ignore + ending + b'\n'.join(missing) + b'\n'
    changes[managed_path(project, RECORD)] = json_bytes(record)
    return changes


def command_output(args: list[str | Path], label: str, *, timeout: int | None = None) -> str:
    child = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8',
                           errors='replace', timeout=timeout)
    if child.returncode:
        raise SetupError(f'{label} failed (exit {child.returncode}): {child.stdout.strip()[-4000:]}')
    return child.stdout


def install_python(python: Path, release: Release):
    command_output([sys.executable, '-I', '-m', 'venv', python.parent.parent], 'Creating the workspace venv')
    requirement = f'reagentlive[mcp] @ {release.wheel.as_uri()}#sha256={release.wheel_hash}'
    command_output([python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', '--no-input',
                    'install', requirement], 'Installing the release wheel')


def check_python(python: Path, release: Release, *, prefix: str = PROFILES[DEFAULT_PROFILE].prefix,
                 live: bool = False, pid: int | None = None) -> dict:
    if not python.is_file():
        raise SetupError(f'Workspace Python is missing: {python}. Run setup again.')
    command = [python, '-IB', '-m', 'reagentlive.setup', '_verify', release.root, release.version,
               '--wheel-sha256', release.wheel_hash, '--prefix', prefix]
    if live:
        command.append('--live')
    if pid is not None:
        command.extend(['--pid', str(pid)])
    report = json_object(command_output(command, 'Runtime check', timeout=45).encode('utf-8'), python)
    expected = {'ok': True, 'version': release.version, 'mcp': True, 'lua': True,
                'helper_protocol': HELPER_PROTOCOL}
    if (any(report.get(key) != value for key, value in expected.items())
            or not isinstance(report.get('python'), str) or Path(report['python']).resolve() != python.resolve()
            or (live and (not isinstance(report.get('live'), dict) or report['live'].get('prefix') != prefix))):
        raise SetupError(f'Runtime check returned an unexpected report from {python}')
    return report


def prepare_python(project: Path, python: Path, release: Release) -> tuple[Path, dict]:
    if python.is_file():
        try:
            return python, check_python(python, release)
        except (SetupError, OSError, subprocess.SubprocessError):
            pass
    if python.parent.parent.exists():
        python = release.python(project)
    install_python(python, release)
    return python, check_python(python, release)


def installed_wheel_matches(provenance: dict, wheel_hash: str) -> bool:
    archive = provenance.get('archive_info')
    if not isinstance(archive, dict):
        return False
    hashes = archive.get('hashes')
    if hashes is None:
        return archive.get('hash') == f'sha256={wheel_hash}'
    return isinstance(hashes, dict) and hashes.get('sha256') == wheel_hash


def verify_runtime(root: Path, expected_version: str, wheel_hash: str | None, prefix: str, live: bool,
                   pid: int | None) -> dict:
    import asyncio
    from importlib.metadata import distribution

    from reagentlive.client import CallFailed, status
    from reagentlive.client.client import library_sources
    from reagentlive.code import PROTOCOL, Helper
    from reagentlive.mcp.server import tool_list
    from reagentlive.scripts import SHIPPED, index

    installed = distribution('reagentlive')
    if installed.version != expected_version:
        raise SetupError(f'Installed wheel version differs from {expected_version!r}')
    if wheel_hash is not None:
        provenance = json.loads(installed.read_text('direct_url.json') or '{}')
        if not isinstance(provenance, dict) or not installed_wheel_matches(provenance, wheel_hash):
            raise SetupError('Installed wheel does not match the release SHA-256')
    if status.PROTOCOL_MAJOR != AGENT_PROTOCOL or PROTOCOL != HELPER_PROTOCOL:
        raise SetupError('Installed client protocols differ from the release manifest')
    if not {'lua_read', 'status'} <= {tool.name for tool in tool_list(read_only=True)}:
        raise SetupError('Installed MCP package is missing runtime tools')
    if not library_sources() or not index(roots=[SHIPPED]):
        raise SetupError('Installed wheel is missing the shipped Lua library or scripts')

    async def hello(folder: str):
        helper = Helper(str(root / HELPER), folder=folder)
        try:
            answer = await helper.call('hello', {}, [], timeout=10)
            if not answer.get('ok') or (answer.get('value') or {}).get('protocol') != HELPER_PROTOCOL:
                raise SetupError(f'Code helper hello failed: {answer}')
        finally:
            await helper.close()

    with tempfile.TemporaryDirectory(prefix='reagentlive-check-') as folder:
        try:
            asyncio.run(hello(folder))
        except CallFailed as error:
            raise SetupError(error.message) from error
    result = {'python': sys.executable, 'version': expected_version, 'mcp': True,
              'lua': True, 'helper_protocol': PROTOCOL}
    if live:
        if prefix not in PREFIXES:
            raise SetupError(f'Unknown agent prefix {prefix!r}')
        try:
            view = status.find(prefix, pid)
            try:
                header = view.header()
                if not view.process_alive() or header is None:
                    raise SetupError(f'No active ReAgentLive status header in process {view.pid}')
                status.check(header, view.pid)
                ticks = view.ticks()
                result['live'] = {'prefix': prefix, 'pid': view.pid, 'build': header.build,
                                  'ticks': ticks.tick, 'kind': ticks.kind}
            finally:
                view.close()
        except status.StatusError as error:
            raise SetupError(str(error)) from error
    return result


def run(args: argparse.Namespace) -> dict:
    if sys.version_info < (3, 11) or sysconfig.get_platform() != 'win-amd64':
        raise SetupError('Windows x64 Python 3.11 or newer is required')
    project = args.project.resolve()
    if not project.is_dir():
        raise SetupError(f'Workspace directory does not exist: {project}')
    path = managed_path(project, RECORD)
    current = read_object(path)
    if args.command != 'setup' and not current.get('runtime_dir'):
        raise SetupError(f'No ReAgentLive workspace setup at {path}')
    root = getattr(args, 'release_dir', None)
    if root is None:
        saved = current.get('runtime_dir')
        if not isinstance(saved, str) or not Path(saved).is_absolute():
            raise SetupError('Provide --release-dir with a local release bundle')
        root = Path(saved)
    release = Release.read(root)
    if args.command == 'setup' and current.get('runtime_dir') and str(release.root) != current['runtime_dir']:
        raise SetupError('Use update with --release-dir to select a different release')
    profile_name = getattr(args, 'profile', None)
    if profile_name is None:
        profile_name = current.get('profile') if 'profile' in current else DEFAULT_PROFILE
    if not isinstance(profile_name, str) or profile_name not in PROFILES:
        raise SetupError(f'{path}: invalid profile')
    profile = PROFILES[profile_name]
    approval = getattr(args, 'approval', None) or current.get('approval', DEFAULT_APPROVAL)
    client = getattr(args, 'client', None) or current.get('client', 'manual')
    if approval not in APPROVALS or client not in CLIENTS:
        raise SetupError(f'{path}: invalid approval or MCP client')
    loader = getattr(args, 'loader', None) or current.get('loader')
    if loader is not None:
        if not isinstance(loader, (Path, str)) or not Path(loader).is_file():
            raise SetupError(f'Loader is missing: {loader}')
        loader = str(Path(loader).resolve())
    same_release = current.get('runtime_dir') == str(release.root) and current.get('release_version') == release.version
    python = release.python(project, current.get('python') if same_release else None)
    record = {**current, 'runtime_dir': str(release.root), 'release_version': release.version,
              'profile': profile.name, 'prefix': profile.prefix, 'python': str(python),
              'loader': loader, 'approval': approval, 'client': client}
    server = server_for(project, release, python, profile, approval)
    result = {'project': str(project), 'record': str(path), 'release': release.version,
              'profile': profile.name, 'prefix': profile.prefix,
              'dll': str(release.root / profile.dll), 'loader': loader, 'client': client,
              'mcp': {'name': 'reagentlive', 'server': server}}
    if client in MCP_FILES:
        relative, _ = MCP_FILES[client]
        result['mcp']['file'] = str(project / relative)
    if args.command == 'check':
        if record != current:
            raise SetupError(f'{path} does not match the verified release. Run setup again.')
        if client in MCP_FILES:
            relative, key = MCP_FILES[client]
            config_path = managed_path(project, relative)
            if mcp_config(config_path, key, project, server) != read_object(config_path):
                raise SetupError(f'{config_path} does not match the workspace setup. Run setup again.')
        result['checks'] = check_python(python, release, prefix=profile.prefix, live=args.live, pid=args.pid)
    else:
        with workspace_lock(project):
            if read_object(path) != current:
                raise SetupError(f'{path} changed during setup. Run the command again.')
            workspace_changes(project, release, current, record, server)
            ready, result['checks'] = prepare_python(project, python, release)
            if read_object(path) != current:
                raise SetupError(f'{path} changed during setup. Run the command again.')
            record['python'] = server['command'] = str(ready)
            changes = workspace_changes(project, release, current, record, server)
            console_path, console = console_settings(ready)
            changes[console_path] = json_bytes(console)
            result['written'] = emit_changes(changes)
            result['console'] = {'file': str(console_path), 'console': console['console']}
        if args.command == 'update' or (current.get('profile') and current.get('profile') != profile.name):
            result['restart'] = 'Restart the MCP client and any target using the old DLL before loading this DLL.'
        if current.get('client') == 'manual' and any(record[key] != current.get(key)
                                                     for key in ('client', 'python', 'runtime_dir', 'approval',
                                                                 'profile', 'prefix')):
            result['manual_cleanup'] = ('Remove the previous manual registration when switching clients. '
                                        'If continuing to use it, replace its configuration with mcp.server.')
    return result


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = Parser(description='Set up, check, or update a workspace from a local ReAgentLive release')
    commands = parser.add_subparsers(dest='command', required=True, metavar='{setup,check,update,console}')
    console = commands.add_parser('console')   # console.json for a checkout install (docs/agents/setup.md)
    console.add_argument('--python', type=Path, default=Path(sys.executable))
    console.add_argument('--console', choices=('on', 'off'))
    for name in ('setup', 'check', 'update'):
        command = commands.add_parser(name)
        command.add_argument('--project', type=Path, default=Path.cwd())
        if name == 'check':
            command.add_argument('--live', action='store_true')
            command.add_argument('--pid', type=int, metavar='PID')
        else:
            command.add_argument('--release-dir', type=Path, required=name == 'update')
            command.add_argument('--profile', choices=tuple(PROFILES))
            command.add_argument('--client', choices=CLIENTS)
            command.add_argument('--approval', choices=APPROVALS)
            command.add_argument('--loader', type=Path)
    args = parser.parse_args(argv)
    if args.command == 'check' and args.pid is not None:
        if not args.live:
            parser.error('--pid requires --live')
        if not 0 < args.pid < 2**31:
            parser.error('--pid must be between 1 and 2147483647')
    return args


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ['_verify']:
            parser = Parser()
            parser.add_argument('release_dir', type=Path)
            parser.add_argument('version')
            parser.add_argument('--wheel-sha256')
            parser.add_argument('--prefix', default=PROFILES[DEFAULT_PROFILE].prefix)
            parser.add_argument('--live', action='store_true')
            parser.add_argument('--pid', type=int)
            args = parser.parse_args(argv[1:])
            result = verify_runtime(args.release_dir, args.version, args.wheel_sha256, args.prefix, args.live, args.pid)
        else:
            args = parse_args(argv)
            if args.command == 'console':
                path, console = console_settings(args.python.absolute(), None if args.console is None else args.console == 'on')
                atomic_write(path, json_bytes(console))
                result = {'file': str(path), **console}
            else:
                result = run(args)
    except (SetupError, OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}))
        return 1
    print(json.dumps({'ok': True, **result}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
