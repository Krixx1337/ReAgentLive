"""`ida_workspace`: the IDA database an agent opens for a target build (ida_store has the layout).

- `shared` (default): the build's store under `<home>/ida/<build key>/`. The first call for a build creates
  it: the host's labels ported to the build when it has none (CodeTools.port_labels), then pre-seeded: every
  function the labels name in this build, with one level of callees, saved live (capped in count and time)
  into one seed save, the names applied by the loader. Later calls answer the same path: every agent opening it
  attaches to one IDA worker.
- `fresh`: a private temporary store, contributing nothing back: no labels, no port (a cold, blind run); with
  `seed`, pre-seeded and named from the host's labels like a shared one, still private.

Without a target, `save` (a save file of the build) names the build and becomes the seed alone; pre-seeding
and porting need the target and say so. The answer names the file to open, the store, and an `agent` token
for rl.fetch / rl.name / rl.finish.
"""
from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import time

from . import ida_store
from .client.connection import CallFailed
from .client.snapshot import CopyFailed
from .code.verbs import MODULES_CHUNK

SEED_CAP = 64          # labelled functions a new workspace fetches at most
SEED_SECONDS = 120.0   # and for at most this long


async def _target_build(code, module: str | None):
    """The live build {module, module_size, timestamp, base} and its snapshot, or (None, why)."""
    try:
        modules = await code._value(MODULES_CHUNK)
        if module:
            found = [m for m in modules if str(m['name']).lower() == module.lower()]
            if not found:
                return None, None, f'no loaded module {module!r}'
            chosen = found[0]
        else:
            chosen = modules[0]
        snap = await code.cache.get(code.client, chosen['base'])
    except (CallFailed, CopyFailed, OSError) as error:
        return None, None, str(error)
    build = {'module': snap.module, 'module_size': snap.size, 'timestamp': snap.timestamp, 'base': snap.base}
    return build, snap, None


async def _seed(code, store: str, build: dict, labels: list[str], addr, cap: int, seconds: float) -> dict:
    """Saves the labelled functions of the build (and `addr` first) with one level of callees into the seed
    folder, named from this build's labels rows; returns the counts and the files."""
    rows = ida_store.build_rows(labels, build)
    named = os.path.join(store, ida_store.SEED_LABELS)
    if rows:
        import json

        with open(named, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(''.join(json.dumps(row, sort_keys=True, separators=(',', ':')) + '\n' for row in rows))
    addresses = ida_store.seed_addresses(rows, build['base'])
    first = [int(str(addr), 16) if isinstance(addr, str) else int(addr)] if addr is not None else []
    wanted = first + [a for a in addresses if a not in first]
    folder = os.path.join(store, 'seed')
    os.makedirs(folder, exist_ok=True)
    out = {'labelled': len(addresses), 'saved': 0, 'failed': [], 'capped': 0, 'files': []}
    started = time.monotonic()
    for index, address in enumerate(wanted):
        if index >= cap + len(first) or time.monotonic() - started > seconds:
            out['capped'] = len(wanted) - index
            break
        path = os.path.join(folder, f'{index:04d}.jsonl')
        save = {'file': path, 'callees': 1}
        if rows:
            save['labels'] = named
        # Labelled functions and addr are starts the caller knows: saved from there, never a containing one.
        answer = await code.call('disasm', {'addr': f'{address:#x}', 'start': True, 'save': save}, max_chars=0)
        if answer.ok and os.path.isfile(path):
            out['saved'] += 1
            out['files'].append(path)
        else:
            out['failed'].append(f'{address:#x}')
    out['seconds'] = round(time.monotonic() - started, 1)
    return out


async def prepare(tools, *, mode: str = 'shared', seed: bool | None = None, addr=None, save: str | None = None,
                  module: str | None = None, cap: int = SEED_CAP, seconds: float = SEED_SECONDS) -> dict:
    """The workspace to open (module docstring). Raises ValueError with what to do when there is nothing to
    open."""
    if mode not in ('shared', 'fresh'):
        raise ValueError(f"mode is 'shared' or 'fresh', not {mode!r}")
    code = tools.code
    notices: list[str] = []
    build, snap, why = await _target_build(code, module)
    if build is None:
        if not save:
            raise ValueError(f'no target ({why}) and no save: start the target, or give save, a save file of '
                             'the build')
        build = ida_store.save_build(save)
        if build is None:
            raise ValueError(f'{save}: no function row: not a disasm save file')
        notices.append(f'no target ({why}): not ported, not pre-seeded; the workspace holds the save alone')
    elif save and ida_store.save_build(save) != build:
        raise ValueError(f'{save} is a save of another build than the running {build["module"]}')
    seeded = mode == 'shared' or bool(seed)   # shared always: its names are the point
    labels = list(code.labels) if seeded else []   # fresh without seed: cold, no names at all
    private = mode == 'fresh'
    store = ida_store.fresh_dir() if private else ida_store.store_dir(build)
    os.makedirs(store, exist_ok=True)
    agent = f'agent-{secrets.token_hex(3)}'
    answer = {'mode': mode, 'store': store, 'agent': agent,
              'build': {key: build[key] for key in ('module', 'module_size', 'timestamp')}}
    if not private and snap is not None and labels:
        ported = await code.port_labels([snap], notices)   # a new build: the labels follow it first
        if ported:
            answer['ported'] = ported
    existing = ida_store.database_path(store)
    if existing is not None:
        return {**answer, 'open': existing, 'created': False, 'notices': notices}
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(ida_store.store_lock(store))
        except ida_store.LockTimeout as error:
            store, private = ida_store.fresh_dir(), True
            answer['store'] = store
            notices.append(f'the shared store is busy ({error}): made a private workspace at {store} instead; '
                           'nothing it gathers reaches the shared one')
            stack.enter_context(ida_store.store_lock(store))
        existing = ida_store.database_path(store)
        if existing is not None:   # another agent made it while this one waited
            return {**answer, 'open': existing, 'created': False, 'notices': notices}
        files = []
        if save:
            files.append(save)
        if snap is not None and (seeded or addr is not None):
            result = await _seed(code, store, build, labels, addr, cap if seeded else 0, seconds)
            files += result.pop('files')
            answer['seeded'] = result
        elif snap is not None:
            answer['seeded'] = {'labelled': 0, 'saved': 0, 'failed': [], 'capped': 0, 'note': 'cold: not seeded'}
        if not files:
            if private:
                shutil.rmtree(store, ignore_errors=True)
            raise ValueError('nothing to open: no labelled function of this build saved and no addr or save given; '
                             'give addr, the first function to look at')
        seed_path = os.path.join(store, ida_store.SEED)
        ida_store.concatenate(files, seed_path)
        ida_store.write_manifest(store, {
            **(ida_store.read_manifest(store) or {}), **answer['build'], 'base': f'{build["base"]:#x}',
            'mode': 'fresh' if private else 'shared', 'prefix': tools.client.prefix, 'labels': labels,
            'created': time.strftime('%Y-%m-%dT%H:%M:%S'), 'seeded': answer.get('seeded')})
        return {**answer, 'mode': 'fresh' if private else mode, 'open': seed_path, 'created': True,
                'notices': notices}


__all__ = ['SEED_CAP', 'SEED_SECONDS', 'prepare']
