"""The code a process runs: the package's version and hashes of its Python and Lua files, so `status` can say
whether a fix on disk is live, and the MCP front can tell when to reload its worker.

Python is hashed at start (what the process loaded; a module imported later loads what is on disk then) and
compared with the disk on request. The Lua library is read from disk on every call, so its hash is what the
next call sends and it is never stale. A project's Python (`DIR/*.py`) counts with the package's, and so does
its host config (the nearest `reagentlive.json` at or above it), which the worker reads only at start.
"""
from __future__ import annotations

import hashlib
import os
from importlib import metadata
from pathlib import Path

from ._resources import lua_root

PACKAGE = Path(__file__).resolve().parent
# What the MCP front itself runs; a change to these needs the client to restart the server.
FRONT_FILES = ('mcp/front.py', 'runtime.py', 'identity.py')
CONFIG = 'reagentlive.json'   # the host config (names.find_config finds it the same way)


def version() -> str:
    try:
        return metadata.version('reagentlive')
    except metadata.PackageNotFoundError:
        return 'source'


def python_files(project: str | None = None) -> list[Path]:
    """The package's .py files, then the project folder's own (its verbs.py and what it imports beside it)."""
    files = sorted(path for path in PACKAGE.rglob('*.py') if '__pycache__' not in path.parts)
    if project and os.path.isdir(project):
        files += sorted(Path(project).resolve().glob('*.py'))
    return files


def host_config(project: str | None) -> Path | None:
    """The project's host config: `reagentlive.json` in its folder or the nearest folder above it."""
    if not project:
        return None
    folder = Path(project).resolve()
    for place in (folder, *folder.parents):
        if (place / CONFIG).is_file():
            return place / CONFIG
    return None


def code_files(project: str | None = None) -> list[Path]:
    """What a worker loads at start and needs a reload to take up: `python_files`, then the host config."""
    config = host_config(project)
    return python_files(project) + ([config] if config else [])


def lua_files() -> list[Path]:
    root = lua_root()
    return sorted(root.rglob('*.lua')) if root.is_dir() else []


def _name(path: Path) -> str:
    try:
        return path.relative_to(PACKAGE).as_posix()
    except ValueError:
        return path.name


def snapshot(paths: list[Path]) -> dict[str, str]:
    """Each file's name and content hash (16 hex digits); an unreadable file hashes as missing."""
    out = {}
    for path in paths:
        try:
            out[_name(path)] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except OSError:
            out[_name(path)] = 'missing'
    return out


def digest(files: dict[str, str]) -> str:
    joined = ''.join(f'{name}\0{value}\n' for name, value in sorted(files.items()))
    return hashlib.sha256(joined.encode()).hexdigest()[:16]


def stamp(paths: list[Path]) -> tuple:
    """A cheap key that changes when a file is added, removed, rewritten or touched (no content read)."""
    out = []
    for path in paths:
        try:
            stat = path.stat()
            out.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            out.append((str(path), None, None))
    return tuple(out)


def changed(old: dict[str, str], new: dict[str, str]) -> list[str]:
    return sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))


class Loaded:
    """What this process loaded at start, compared with the disk on request."""

    def __init__(self, project: str | None = None):
        self.project = project
        self.python = snapshot(code_files(project))

    def report(self) -> dict:
        now = snapshot(code_files(self.project))
        stale = changed(self.python, now)
        out = {'version': version(), 'python': digest(self.python), 'lua': digest(snapshot(lua_files())),
               'stale': bool(stale)}
        if stale:
            out['stale_files'] = stale[:20]
        return out


__all__ = ['CONFIG', 'FRONT_FILES', 'Loaded', 'changed', 'code_files', 'digest', 'host_config', 'lua_files',
           'python_files', 'snapshot', 'stamp', 'version']
