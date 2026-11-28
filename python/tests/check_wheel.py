"""Smoke-test a wheel or source archive against this checkout's Lua sources."""
import argparse
import asyncio
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import venv
from zipfile import ZipFile

PUBLIC = Path(__file__).resolve().parents[2]
NATIVE_SUFFIXES = {'.c', '.cc', '.cpp', '.h', '.hpp', '.asm', '.dll', '.exe', '.lib', '.pdb'}


def inspect_files(names, prefix, read):
    native = [name for name in names if Path(name).suffix.lower() in NATIVE_SUFFIXES]
    assert not native, f'Native files in the Python distribution: {native}'
    expected = {prefix + path.relative_to(PUBLIC).as_posix(): path for path in (PUBLIC / 'lua').rglob('*.lua')}
    found = Counter(name for name in names if name.endswith('.lua'))
    wanted = Counter(expected.keys())
    assert found == wanted, f'Lua files missing: {wanted - found}. Unexpected or repeated: {found - wanted}'
    for name, source in expected.items():
        assert read(name) == source.read_bytes(), f'{name} differs from {source}'


def inspect_wheel(wheel: Path):
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        inspect_files(names, 'reagentlive/', archive.read)
        assert names.count('reagentlive/setup.py') == 1, 'The wheel must include the setup entry point once'


def inspect_sdist(sdist: Path):
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
        prefix = names[0].split('/')[0] + '/'
        inspect_files(names, prefix, lambda name: archive.extractfile(name).read())


async def check_installed():
    from mcp import Client, StdioServerParameters

    import reagentlive
    from reagentlive._resources import source_checkout
    from reagentlive.client.capture import SCRIPT
    from reagentlive.client.client import library_sources, read_sources
    from reagentlive.scripts import SHIPPED, index, library

    assert sys.prefix != sys.base_prefix, 'Expected a fresh virtual environment'
    package = Path(reagentlive.__file__).resolve().parent
    assert package.is_relative_to(Path(sys.prefix).resolve()), f'Imported from outside the venv: {package}'
    assert source_checkout() is None and Path(SHIPPED) == package / 'lua', 'Lua did not load from the wheel'
    assert Path(SCRIPT).is_relative_to(package) and read_sources(SCRIPT)[0].text, 'Capture script is missing'
    assert any(item.name == 'lib/ue/types.lua' and item.text for item in library_sources()), 'Lua library is missing'
    assert library('unreal.each'), 'Lua library discovery failed'
    script = next((row['file'] for row in index('pointer_chain')), None)
    assert script is not None, 'Shipped script discovery failed'
    assert Path(script).resolve().is_relative_to(package) and read_sources(script)[0].text, 'Discovered script is unreadable'

    args = ['-I', '-m', 'reagentlive', 'mcp', '--read-only']
    async with Client(StdioServerParameters(command=sys.executable, args=args), read_timeout_seconds=15) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert {'describe', 'script', 'status'} <= names and 'lua_write' not in names, 'MCP tool discovery failed'


def smoke(artifact: Path):
    with TemporaryDirectory(prefix='reagentlive-wheel-') as directory:
        scratch = Path(directory)
        wheel = artifact
        if artifact.name.endswith('.tar.gz'):
            inspect_sdist(artifact)
            wheels = scratch / 'wheels'
            subprocess.run([sys.executable, '-I', '-m', 'pip', 'wheel', '--quiet', '--no-deps',
                            '--wheel-dir', str(wheels), str(artifact)], cwd=scratch, check=True)
            (wheel,) = wheels.glob('reagentlive-*.whl')
        inspect_wheel(wheel)

        environment = scratch / 'venv'
        workspace = scratch / 'workspace'
        workspace.mkdir()
        venv.EnvBuilder(with_pip=True).create(environment)
        python = str(environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
        env = os.environ.copy()
        for key in ('REAGENTLIVE_CODE', 'REAGENTLIVE_SCRIPTS'):
            env.pop(key, None)
        env.update(REAGENTLIVE_HOME=str(scratch / 'data'), REAGENTLIVE_LOG='')
        subprocess.run([python, '-I', '-m', 'pip', 'install', '--quiet', f'{wheel}[mcp]'],
                       cwd=workspace, env=env, check=True)
        for module in ('reagentlive', 'reagentlive.setup'):
            subprocess.run([python, '-I', '-m', module, '--help'], cwd=workspace, env=env, check=True,
                           stdout=subprocess.DEVNULL)
        subprocess.run([python, '-I', str(Path(__file__).resolve()), '--installed'], cwd=workspace, env=env, check=True)
    print(f'{artifact.name} passed installed CLI, setup, Lua and MCP smoke checks')


def main():
    if sys.argv[1:] == ['--installed']:
        asyncio.run(check_installed())
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('artifact', type=Path, help='ReAgentLive .whl or .tar.gz from this source revision')
    artifact = parser.parse_args().artifact.resolve()
    if not artifact.is_file() or not artifact.name.endswith(('.whl', '.tar.gz')):
        parser.error(f'expected an existing .whl or .tar.gz: {artifact}')
    smoke(artifact)


if __name__ == '__main__':
    main()
