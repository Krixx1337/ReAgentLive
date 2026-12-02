"""Per-build IDA workspaces: one shared database per target build that agents grow together, beside the saves
it grew from and a small manifest. Plain Python, standard library only: the client creates a store
(`Tools.ida_workspace`), IDA's side (reagentlive_ida) adds to it from inside the database's worker.

    <home>/ida/<build key>/workspace.rlsave      the seed save the database was made from
                           workspace.rlsave.i64  the shared database (IDA writes it beside the seed)
                           saves/NNNN-<name>     every save added since (rl.fetch)
                           labels.jsonl          the host's rows of this build when the store was made
                           manifest.json         build, mode, prefix, host labels files, seeded, ports
                           .lock                 the store's file lock
    <home>/ida/.locks/<hash>.lock                a labels file's lock (the file itself may sit in a host's repo)

A `fresh` store is a private temporary folder of the same shape (manifest `mode` "fresh"): nothing it gathers
reaches the shared store or the host's labels file.

Locks guard only these files, briefly: adding a save, the manifest, merging names into a labels file. The
database itself needs none: every agent opening the same path attaches to one IDA worker, which runs one call
at a time. A lock is an OS byte-range lock, so a crashed holder releases it with its process; one not taken
within LOCK_SECONDS raises LockTimeout and the caller falls back to a private copy, saying so.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import time

from .paths import under

SEED = 'workspace.rlsave'
DATABASE = SEED + '.i64'
MANIFEST = 'manifest.json'
STORE_LOCK = '.lock'
SEED_LABELS = 'labels.jsonl'
SAVES = 'saves'
LOCK_SECONDS = 30.0
FRESH_PREFIX = 'reagentlive-ida-fresh-'


class LockTimeout(Exception):
    """A lock not taken within its timeout: its holder is slow or hung."""


def _try_lock(handle) -> bool:
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle):
    with contextlib.suppress(OSError):
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def lock_file(path: str, timeout: float | None = None):
    """Holds an exclusive lock on the file `path` (made if missing) for the block; LockTimeout past `timeout`
    seconds. Two handles conflict even in one process, so two agents in one process exclude each other too."""
    timeout = LOCK_SECONDS if timeout is None else timeout
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    handle = open(path, 'a+b')
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(handle):
            if time.monotonic() >= deadline:
                raise LockTimeout(f'{path} held by another writer for {timeout:g} s')
            time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


def store_lock(store: str, timeout: float | None = None):
    """The lock on a store's files (saves, manifest, seed)."""
    return lock_file(os.path.join(store, STORE_LOCK), timeout)


def labels_lock(labels: str, root: str | None = None, timeout: float | None = None):
    """The lock on a labels file, kept under `root` (default `<home>/ida`; IDA's side passes its store's parent,
    so both sides agree whatever environment each runs in), never beside the file: it may sit in a repo."""
    key = hashlib.sha1(os.path.normcase(os.path.abspath(labels)).encode('utf-8')).hexdigest()[:16]
    return lock_file(os.path.join(root or under('ida'), '.locks', key + '.lock'), timeout)


def store_dir(build: dict) -> str:
    """A shared store's folder for a build {module, timestamp, module_size}: `<home>/ida/<build key>`."""
    from .client.snapshot import build_key

    return under('ida', build_key(build['module'], int(build['timestamp']), int(build['module_size'])))


def fresh_dir() -> str:
    """A new private store folder under the system's temporary folder."""
    return tempfile.mkdtemp(prefix=FRESH_PREFIX)


def lock_root(store: str, manifest: dict | None) -> str:
    """Where a store's labels locks live: a shared store's parent (`<home>/ida`), a fresh store itself."""
    return store if (manifest or {}).get('mode') == 'fresh' else os.path.dirname(os.path.abspath(store))


def database_path(store: str) -> str | None:
    """What to open in IDA: the database when IDA made it, else the seed save, else None (no store)."""
    for name in (DATABASE, SEED):
        path = os.path.join(store, name)
        if os.path.isfile(path):
            return path
    return None


def store_of(database: str | None) -> str | None:
    """The store folder holding a database (or seed) path, or None for a database outside any store."""
    if not database:
        return None
    folder = os.path.dirname(os.path.abspath(database))
    return folder if os.path.isfile(os.path.join(folder, MANIFEST)) else None


def read_manifest(store: str) -> dict | None:
    try:
        with open(os.path.join(store, MANIFEST), encoding='utf-8') as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def write_manifest(store: str, manifest: dict):
    """Replaces the manifest whole (write then rename); the caller holds the store lock."""
    path = os.path.join(store, MANIFEST)
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8', newline='\n') as handle:
        json.dump(manifest, handle, indent=1, sort_keys=True)
        handle.write('\n')
    os.replace(temporary, path)


def update_manifest(store: str, change, timeout: float | None = None) -> dict:
    """Read, `change(manifest)` in place, write, under the store lock; the new manifest. LockTimeout passes up."""
    with store_lock(store, timeout):
        manifest = read_manifest(store) or {}
        change(manifest)
        write_manifest(store, manifest)
        return manifest


def add_save(store: str, path: str, timeout: float | None = None, name: str | None = None) -> str:
    """Copies a save into the store's saves (numbered, so the order they were added in stays), counted in the
    manifest; the copy's path (`name`: its name after the number, default the file's). LockTimeout passes
    up: the caller keeps its own copy and says so."""
    with store_lock(store, timeout):
        folder = os.path.join(store, SAVES)
        os.makedirs(folder, exist_ok=True)
        number = len(os.listdir(folder))
        target = os.path.join(folder, f'{number:04d}-{name or os.path.basename(path)}')
        shutil.copyfile(path, target)
        manifest = read_manifest(store) or {}
        manifest['saves'] = manifest.get('saves', 0) + 1
        write_manifest(store, manifest)
        return target


def private_copy(path: str) -> str:
    """A save kept outside the store when its lock was not taken: a copy under the temporary folder."""
    folder = os.path.join(tempfile.gettempdir(), 'reagentlive-ida-private')
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f'{int(time.time() * 1000)}-{os.path.basename(path)}')
    shutil.copyfile(path, target)
    return target


def concatenate(paths: list[str], out: str) -> int:
    """Several saves of one build as one file the loader opens (its first line a function row): every line
    once, in order. The loader joins overlapping bytes and refuses differing ones. Lines written."""
    seen, lines = set(), []
    for path in paths:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                line = line.strip()
                if line and line not in seen:
                    seen.add(line)
                    lines.append(line)
    # Function rows first: the loader claims a file by its first line, and the first function is the entry.
    functions = [line for line in lines if '"row":"function"' in line.replace(' ', '')]
    chosen = set(functions)
    with open(out, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write('\n'.join(functions + [line for line in lines if line not in chosen]) + '\n')
    return len(lines)


def save_build(path: str) -> dict | None:
    """A save file's build {module, module_size, timestamp, base} from its first function row, or None."""
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get('row') == 'function':
                    return {'module': row['module'], 'module_size': int(row['module_size']),
                            'timestamp': int(row['timestamp']), 'base': int(row['base'], 16)}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def build_rows(paths: list[str], build: dict) -> list[dict]:
    """The rows of one build {module, module_size, timestamp} in labels files (missing files skipped)."""
    out = []
    for path in paths:
        try:
            with open(path, encoding='utf-8') as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and str(row.get('module', '')).lower() == build['module'].lower() \
                            and row.get('module_size') == build['module_size'] \
                            and row.get('timestamp') == build['timestamp']:
                        out.append(row)
        except OSError:
            continue
    return out


def seed_addresses(rows: list[dict], base: int) -> list[int]:
    """The functions a labels file names in a build, by rank of their kind (user, exec, then the rest that are
    code: never a global or a vtable), each once: the addresses a new workspace fetches first."""
    rank = {'user': 0, 'exec': 1}
    best: dict[int, int] = {}
    for row in rows:
        kind = row.get('kind')
        if kind not in rank:
            continue
        try:
            rva = int(str(row['rva']), 16)
        except (KeyError, ValueError):
            continue
        best[rva] = min(best.get(rva, 9), rank[kind])
    return [base + rva for rva, _ in sorted(best.items(), key=lambda item: (item[1], item[0]))]


__all__ = ['DATABASE', 'LOCK_SECONDS', 'LockTimeout', 'MANIFEST', 'SEED', 'SEED_LABELS', 'add_save', 'build_rows',
           'concatenate', 'database_path', 'fresh_dir', 'labels_lock', 'lock_file', 'lock_root', 'private_copy',
           'read_manifest', 'save_build', 'seed_addresses', 'store_dir', 'store_lock', 'store_of', 'update_manifest',
           'write_manifest']
