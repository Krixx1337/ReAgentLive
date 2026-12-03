"""Live Unreal objects to files: `export_assets(client, classes, ...)` writes each live instance of the given
classes (and their subclasses; no Default__ or archetype objects) to its own JSON file, so asset data reads,
greps and diffs between builds offline instead of live again.

    <home>/assets/<build key>/<Class>/<path>.json   {path, name, class, ref, values, table?, names?}
    <home>/assets/<build key>/index.json            {module, timestamp, size, classes, objects}

`<Class>` is the class asked for (a subclass's object lands there too; its own class is in the file), `<path>`
the object's path name with each character a file name cannot hold as `_`. `values` is `unreal.get` with
nonzero (arrays up to 256 elements), nested object refs left out (their name and class stay) so two builds'
files compare; a DataTable or CurveTable adds `table`, its rows (a curve table's: each curve's keys). A read that failed is `{path, error}` in the index and no
file. With the host's names on, a file's `names` maps each raw name it holds to its readable one; the values
stay raw, so files from a blind run and a named one compare.

Each class asked is listed in one call (an object table walk), its objects read in pages that span ticks
(the library breathes), then published whole: its folder is replaced by one written beside it, so a run that
fails leaves the old one. The index keeps the classes not asked this time. At most `MAX_OBJECTS` objects a
call; the rest is counted as capped (narrow with match or fewer classes). A class with no objects gets `why`:
no such class, a struct (not an object class), only default objects and archetypes, or none loaded now.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time

from ..budget import DEFAULT_OPTIONS, display
from ..client.connection import CallFailed
from ..client.snapshot import build_key
from .export import (EXPORT_MAX_BYTES, MODULE_KEY_CHUNK, SDK_PAGE_RETRIES, SDK_TICK_CHUNK, SDK_TICK_WAIT,
                     _check_outcome, _hang_killed, _no_tick, _write_atomic)
from ..paths import under
from ..engines import ref_text

MAX_OBJECTS = 2000         # objects one call writes, at most
PAGE_OBJECTS = 16          # objects one page call reads
ROW_PAGE = 256             # table rows one call reads (unreal.rows' most)
MAX_ROWS = 10000           # rows a table's file holds, at most
ELEMENTS = 256             # elements an array, set or map shows (unreal.get's most)
DEFAULT_TIMEOUT = 120.0    # seconds per call
FAILURES_SHOWN = 20
NAME_BYTES = 120           # a file name's length past which it is cut and hashed
UNSAFE = re.compile(r'[^A-Za-z0-9._-]+')

LIST_CHUNK = """local class, match, max = ...
local rows, more = unreal.find{class = class, name = match, live = true, max = max}
local out = {}
for i, row in ipairs(rows) do
  local info = ue.info(row.ref)
  out[i] = {ref = row.ref, name = row.name, class = row.class, path = unreal._.path(info)}
  if i % 32 == 0 then unreal._.breathe() end
end
local why
if #out == 0 then
  local ok, t = pcall(unreal.struct, class)
  if not ok then
    why = 'no class or struct named ' .. class .. ' is loaded'
  elseif ue.info(t).class_name ~= 'Class' and not string.find(ue.info(t).class_name, 'Class$') then
    why = class .. ' is a ' .. ue.info(t).class_name .. ', not an object class: its values live inside the '
          .. 'objects holding it (export those, or get the field)'
  elseif match then
    why = 'no live object of ' .. class .. ' has a name holding ' .. match
  else
    local defaults = unreal.find{class = class, live = false, max = 1}
    if #defaults > 0 then
      why = 'only default objects (' .. defaults[1].name .. ') and archetypes of ' .. class .. ' exist, and they '
            .. 'are left out: get reads one; or the objects are not loaded now'
    else
      why = 'no object of ' .. class .. ' is loaded now'
    end
  end
end
return {rows = out, more = more == true, why = why}"""

PAGE_CHUNK = """local refs, elements = ...
local out = {}
for i, r in ipairs(refs) do
  local ok, v = pcall(unreal.get, r, nil, {nonzero = true, elements = elements})
  if ok then
    local is_table = false
    for _, kind in ipairs{'DataTable', 'CurveTable'} do
      is_table = is_table or (pcall(unreal.derives, r, kind) and unreal.derives(r, kind))
    end
    if is_table then v.RowMap = nil end   -- get's note on the rows, which the file holds itself
    out[i] = {values = v, table = is_table or nil}
  else
    out[i] = {error = tostring(v)}
  end
  unreal._.breathe()
end
return out"""

ROWS_CHUNK = """local r, first, n, elements = ...
local rows, next_first, info = unreal.rows(r, {first = first, n = n, nonzero = true, elements = elements})
info.rows, info.next = rows, next_first
return info"""


def assets_dir(module: str, timestamp: int, size: int) -> str:
    """Where one build's asset files live: `<home>/assets/<build key>/`."""
    return under('assets', build_key(module, timestamp, size))


def safe_name(text: str) -> str:
    """A file or folder name for text: unsafe runs as `_`, a long one cut and given a hash of the whole."""
    name = UNSAFE.sub('_', text).strip('._') or '_'
    if len(name) > NAME_BYTES:
        name = name[:NAME_BYTES - 9] + '~' + hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]
    return name


def portable(value, top: bool = True):
    """A result value as file JSON: refs as their text at the top, nested object refs left out (their
    addresses and slots differ between runs), everything else as results display it."""
    if isinstance(value, dict):
        if ref_text(value) is not None:
            return ref_text(value) if top else None
        out = {}
        for key, item in value.items():
            if key == 'ref' and ref_text(item) is not None:
                continue
            out[key] = portable(item, False)
        return display(out, DEFAULT_OPTIONS)
    if isinstance(value, list):
        return [portable(item, False) for item in value]
    return display(value, DEFAULT_OPTIONS)


def _error_text(outcome) -> str:
    error = outcome.envelope.get('error') or {}
    return f"{error.get('kind', 'agent')}: {error.get('message', '')}"


async def _call(client, chunk: str, args: list, timeout: float):
    """One chunk call, again (up to SDK_PAGE_RETRIES) when the hang guard killed it: the outcome."""
    for _ in range(SDK_PAGE_RETRIES + 1):
        outcome = await client.run(chunk=chunk, args=args, timeout=timeout, max_bytes=EXPORT_MAX_BYTES)
        if not _hang_killed(outcome):
            return outcome
    return outcome


async def _read_page(client, refs: list, timeout: float) -> list[dict]:
    """Each ref's {values, table?} or {error}; a page that fails whole is read one object at a time."""
    outcome = await _call(client, PAGE_CHUNK, [refs, ELEMENTS], timeout)
    if outcome.ok and isinstance(outcome.envelope.get('value'), list):
        rows = outcome.envelope['value']
        return [row if isinstance(row, dict) else {'error': 'no value'} for row in rows] + \
            [{'error': 'no value'}] * (len(refs) - len(rows))
    error = (outcome.envelope.get('error') or {}).get('kind')
    if error == 'agent':
        raise CallFailed('agent', _error_text(outcome))
    if len(refs) == 1:
        return [{'error': _error_text(outcome)}]
    out = []
    for ref in refs:
        out += await _read_page(client, [ref], timeout)
    return out


async def _read_rows(client, ref, timeout: float) -> dict:
    """A DataTable's or CurveTable's rows, page by page: {row_struct or curve, count, rows, truncated?} or
    {error}."""
    rows, first, head = [], 0, {}
    while first is not None and len(rows) < MAX_ROWS:
        outcome = await _call(client, ROWS_CHUNK, [ref, first, ROW_PAGE, ELEMENTS], timeout)
        if not outcome.ok:
            return {'error': _error_text(outcome), 'rows': rows} if rows else {'error': _error_text(outcome)}
        page = outcome.envelope.get('value') or {}
        head = {key: page[key] for key in ('row_struct', 'curve', 'count') if key in page}
        rows += page.get('rows') or []
        nxt = page.get('next')
        first = nxt if isinstance(nxt, int) and not isinstance(nxt, bool) and nxt > first else None
    out = {**head, 'rows': rows[:MAX_ROWS]}
    if first is not None or len(rows) > MAX_ROWS:
        out['truncated'] = True
    return out


def _read_index(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as handle:
            index = json.load(handle)
        if isinstance(index, dict) and isinstance(index.get('classes'), dict) and isinstance(index.get('objects'), list):
            return index
    except (OSError, ValueError):
        pass
    return {'classes': {}, 'objects': []}


def _publish(folder: str, part: str):
    """The class's new folder in place of its old one."""
    old = folder + '.old'
    if os.path.isdir(old):
        shutil.rmtree(old)
    if os.path.isdir(folder):
        os.replace(folder, old)
    os.replace(part, folder)
    if os.path.isdir(old):
        shutil.rmtree(old, ignore_errors=True)


async def export_assets(client, classes, *, match: str | None = None, max: int = MAX_OBJECTS,
                        timeout: float = DEFAULT_TIMEOUT, names=None) -> dict:
    """Writes the live instances of each class in `classes` to files (the module docstring); `match`: only
    objects whose name holds it (any case); `max`: objects this call writes at most (MAX_OBJECTS);
    `names`: the host's names (names.HostNames), whose map gives each file its `names`. Returns a summary,
    never the data."""
    started = time.monotonic()
    classes = [c for c in dict.fromkeys(classes or []) if isinstance(c, str) and c]
    if not classes:
        raise CallFailed('runtime', 'assets_export: give classes, a list of class names')
    max = min(max or MAX_OBJECTS, MAX_OBJECTS)
    key = _check_outcome(await client.run(chunk=MODULE_KEY_CHUNK, args=[None], timeout=min(timeout, 30.0)))
    module, size, timestamp = key['module'], int(key['size']), int(key['timestamp'])
    root = assets_dir(module, timestamp, size)
    waited = min(timeout, SDK_TICK_WAIT)
    probe = await client.run(chunk=SDK_TICK_CHUNK, timeout=waited)
    if not probe.ok:
        raise _no_tick(probe, waited)

    index_path = os.path.join(root, 'index.json')
    index = _read_index(index_path)
    index.update(module=module, timestamp=f'{timestamp:08x}', size=f'{size:#x}')
    summary = {'dir': root, 'index': index_path, 'classes': {}, 'objects': 0, 'written': 0, 'failed': 0,
               'tables': 0, 'rows': 0}
    skipped, failures = [], []
    left = max
    for cls in classes:
        if left <= 0:
            skipped.append({'class': cls, 'why': f'the cap of {max} objects was reached: ask again for it'})
            continue
        listed = await _call(client, LIST_CHUNK, [cls, match, left], timeout)
        if not listed.ok:
            if (listed.envelope.get('error') or {}).get('kind') == 'agent':
                raise CallFailed('agent', _error_text(listed))
            skipped.append({'class': cls, 'why': _error_text(listed)})
            continue
        found = listed.envelope.get('value') or {}
        objects = [row for row in found.get('rows') or [] if isinstance(row, dict)]
        left -= len(objects)
        folder = os.path.join(root, safe_name(cls))
        part = folder + '.part'
        if os.path.isdir(part):
            shutil.rmtree(part)
        os.makedirs(part)
        entries, stats, used = [], {'objects': len(objects), 'written': 0}, set()
        try:
            for start in range(0, len(objects), PAGE_OBJECTS):
                page = objects[start:start + PAGE_OBJECTS]
                read = await _read_page(client, [row['ref'] for row in page], timeout)
                for row, got in zip(page, read):
                    path = row.get('path') or row.get('name') or '?'
                    entry = {'path': path, 'name': row.get('name'), 'class': row.get('class')}
                    if 'error' in got:
                        entry['error'] = got['error']
                        failures.append({'class': cls, 'path': path, 'why': got['error']})
                        entries.append(entry)
                        continue
                    document = {'path': path, 'name': row.get('name'), 'class': row.get('class'),
                                'ref': ref_text(row['ref']), 'values': portable(got.get('values'), False)}
                    if got.get('table'):
                        table = await _read_rows(client, row['ref'], timeout)
                        document['table'] = portable(table, False)
                        summary['tables'] += 1
                        summary['rows'] += len(table.get('rows') or [])
                        if 'error' in table:
                            failures.append({'class': cls, 'path': path, 'why': 'rows: ' + table['error']})
                    if names is not None:
                        readable = names.readable_names(document)
                        if readable:
                            document['names'] = readable
                    stem = safe_name(path.lstrip('/'))
                    name, n = stem, 1
                    while name.lower() in used:
                        n += 1
                        name = f'{stem}~{n}'
                    used.add(name.lower())
                    _write_atomic(os.path.join(part, name + '.json'),
                                  json.dumps(document, ensure_ascii=False, indent=1, sort_keys=True) + '\n')
                    entry['file'] = f'{safe_name(cls)}/{name}.json'
                    if names is not None and document.get('names'):
                        shown = {k: document['names'][v] for k, v in (('name', entry['name']), ('class', entry['class']))
                                 if isinstance(v, str) and v in document['names']}
                        if shown:
                            entry['readable'] = shown
                    entries.append(entry)
                    stats['written'] += 1
            _publish(folder, part)
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        stats['failed'] = stats['objects'] - stats['written']
        if not objects and found.get('why'):
            stats['why'] = found['why']
        if found.get('more'):
            stats['capped'] = True
        index['classes'][cls] = {**stats, 'match': match, 'at': time.strftime('%Y-%m-%dT%H:%M:%S')}
        index['objects'] = [o for o in index['objects'] if not (isinstance(o, dict) and o.get('query') == cls)]
        index['objects'] += [{'query': cls, **entry} for entry in entries]
        index['objects'].sort(key=lambda o: (str(o.get('query')), str(o.get('path'))))
        _write_atomic(index_path, json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + '\n')
        summary['classes'][cls] = {k: v for k, v in stats.items() if v or k == 'objects'}
        summary['objects'] += stats['objects']
        summary['written'] += stats['written']
        summary['failed'] += stats['failed']
    if skipped:
        summary['skipped'] = skipped
    if failures:
        summary['failures'] = failures[:FAILURES_SHOWN]
    if any(c.get('capped') for c in summary['classes'].values()):
        summary['note'] = (f'capped at {max} objects: narrow with match or fewer classes, or ask the capped '
                           'class alone')
    summary['elapsed_s'] = round(time.monotonic() - started, 2)
    return summary


__all__ = ['MAX_OBJECTS', 'assets_dir', 'export_assets', 'portable', 'safe_name']
