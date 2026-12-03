"""Export reflected labels and layouts from a live Unreal target into the JSONL files
`reagentlive_ida` and the code helper (`labels-*`) read.

- `export_labels(client, path, *, module=None, kinds=('exec', 'vtable'), timeout=300.0)`:
  derives native UFunction exec thunks (`Class::execName`) and class default object vtables
  (`vtbl_Class`) for one loaded module, merges them with preserved rows in `path` (user names,
  confirmed globals, other non-regenerated kinds with all extra keys such as signatures, and
  every other build's lines verbatim), and replaces `path` atomically.
- `export_layout(client, path, names, *, closure=None, timeout=180.0)`:
  exports classes, structs, their own reflected fields (sorted by offset) and enums in the
  JSONL format `reagentlive_ida.layout_types.layouts` reads, optionally following super chains
  and referenced types up to `closure` steps (capped at `MAX_LAYOUT_TYPES`), and replaces
  `path` atomically.
- `dump_sdk(client, *, timeout=120.0, functions=True)`: walks every loaded class, script struct and enum (each
  owner's own fields, and each class's own functions with their parameters) into `<home>/sdk/<build key>.jsonl`:
  `export_layout`'s rows plus `path` (and `package`, `flags`, `array_dim`), `function` rows, and one `globals`
  row (GObjects, GNames, GWorld, GEngine and ProcessEvent as RVAs, and EngineVersion, the engine's version string
  as `unreal.engine_version` finds it), merged with the rows already there, published with one atomic replace.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from collections import deque

from ..client.connection import CallFailed
from ..client.snapshot import build_key
from ..paths import under

LABEL_KINDS = frozenset({'exec', 'vtable'})
LABEL_RANK = {'user': 0, 'global': 1, 'exec': 2, 'interface': 3}
LABEL_BASE_KEYS = frozenset({'module', 'module_size', 'timestamp', 'rva', 'name', 'kind'})
MAX_LAYOUT_TYPES = 1024
LAYOUT_BATCH = 32
EXPORT_MAX_BYTES = 16 << 20
DEFAULT_LABELS_TIMEOUT = 300.0
DEFAULT_LAYOUT_TIMEOUT = 180.0
DEFAULT_SDK_TIMEOUT = 120.0   # seconds per page
SDK_PAGE_ROWS = 4000          # rows (owners, fields, enums) a page holds, whole owners only
SDK_TICK_WAIT = 10.0          # how long the dump waits for a game-thread tick
SDK_UNREADABLE_SHOWN = 20     # unreadable owners named in the result (all are counted)
SDK_PAGE_RETRIES = 3          # times a page killed by the hang guard is read again (pages are pure reads)
SDK_GLOBALS_PATH = '/globals'  # the path of the SDK's one globals row
SDK_GLOBAL_NAMES = ('GObjects', 'GNames', 'GWorld', 'GEngine', 'ProcessEvent')
SDK_FUNCTIONS = True          # dump_sdk's default: each class's own functions with their parameters

MODULE_KEY_CHUNK = """local m = ...
local mods = mem.modules()
local hit
if m == nil or m == '' then
  hit = mods[1]
else
  for _, x in ipairs(mods) do
    if x.base == m or string.lower(x.name) == string.lower(tostring(m)) then hit = x break end
  end
end
if not hit then error('no loaded module ' .. tostring(m or '(main)'), 0) end
local pe = mem.u32(hit.base + 0x3c)
return {module = hit.name, base = hit.base, size = mem.u32(hit.base + pe + 0x50), timestamp = mem.u32(hit.base + pe + 8)}"""

EXEC_LABELS_CHUNK = """local base, size = ...
local rows = unreal.exec_entries{max = 100000}
local out, n = {}, 0
for i = 1, #rows do
  local r = rows[i]
  local a = r.exec
  if a and a >= base and a - base < size and r.owner and r.owner ~= '' and r.name and r.name ~= '' then
    n = n + 1
    out[n] = {a - base, r.owner .. '::exec' .. r.name}
  end
  if (i & 255) == 0 then unreal._.breathe() end
end
return out"""

VTABLE_LABELS_CHUNK = """local base, size = ...
local P = unreal._
local Batch, DefaultFlag = 1024, 0x10
local cache, cached = {}, 0
local function name_of(index)
  local t = cache[index]
  if t == nil then
    if cached >= 4096 then cache, cached = {}, 0 end
    t = ue.name(index) or false
    cache[index], cached = t, cached + 1
  end
  return t or nil
end
local function is_bp(s) return string.sub(s, -2) == '_C' end
local by_rva, order = {}, {}
P.enter(P.Margin)
P.wait_game()
local first, count = 0, ue.count()
while first < count do
  local idx, _, nm, _, fl, at = ue.objects(first, Batch)
  local moved = false
  for i = 1, #idx do
    if (fl[i] & DefaultFlag) ~= 0 then
      local a = at[i]
      if moved then
        local r = ue.ref(idx[i])
        if not r or ue.info(r).address ~= a then a = nil end
      end
      if a then
        local n = name_of(nm[i])
        if n and string.sub(n, 1, 9) == 'Default__' and #n > 9 and mem.readable(a, 8) then
          local vt = mem.ptr(a)
          if vt and vt >= base and vt - base < size then
            local rva = vt - base
            local cls = string.sub(n, 10)
            local prev = by_rva[rva]
            if not prev then
              by_rva[rva] = cls
              order[#order + 1] = rva
            elseif is_bp(prev) and not is_bp(cls) then
              by_rva[rva] = cls
            end
          end
        end
      end
    end
    if (i & 63) == 0 and P.breathe() then moved = true end
  end
  first = first + Batch
  P.breathe()
end
local out = {}
for i = 1, #order do
  local rva = order[i]
  out[i] = {rva, 'vtbl_' .. by_rva[rva]}
end
return out"""

LAYOUT_TYPES_CHUNK = """local names, check_enum = ...
local P = unreal._
local out = {}
P.enter(P.Margin)
P.wait_game()
for i = 1, #names do
  local name = names[i]
  local ok, ref = pcall(unreal.struct, name)
  if ok and ref then
    local info = ue.info(ref)
    local super_ref, size = ue.super(ref)
    local is_class = string.sub(info.class_name or '', -5) == 'Class'
    local props = P.sliced(ue.props, ref)
    local fields = {}
    for j = 1, #props do
      fields[j] = P.layout_field(props[j])
      if (j & 31) == 0 then P.breathe() end
    end
    out[i] = {
      found = 'type',
      kind = is_class and 'class' or 'struct',
      name = name,
      size = (size and size > 0) and size or 0,
      super = super_ref and ue.info(super_ref).name or nil,
      fields = fields,
    }
  elseif check_enum then
    local eok, entries = pcall(unreal.enum, name)
    if eok and entries then
      out[i] = {found = 'enum', name = name, entries = entries}
    else
      out[i] = {found = false, name = name}
    end
  else
    out[i] = {found = false, name = name}
  end
  P.breathe()
end
return out"""

LAYOUT_ENUMS_CHUNK = """local names = ...
local P = unreal._
local out = {}
P.enter(P.Margin)
P.wait_game()
for i = 1, #names do
  local name = names[i]
  local ok, entries = pcall(unreal.enum, name)
  if ok and entries then
    out[i] = {found = true, name = name, entries = entries}
  else
    out[i] = {found = false, name = name}
  end
  P.breathe()
end
return out"""


def _write_atomic(path: str, text: str):
    abspath = os.path.abspath(path)
    directory = os.path.dirname(abspath)
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix='.part-', dir=directory)
    try:
        with os.fdopen(handle, 'wb') as out:
            out.write(text.encode('utf-8'))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, abspath)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _check_outcome(outcome):
    if not outcome.ok:
        error = outcome.envelope.get('error') or {}
        raise CallFailed(error.get('kind', 'agent'), error.get('message', ''))
    return outcome.envelope.get('value')


def _parse_kinds(kinds) -> set[str]:
    if kinds is None:
        return set(LABEL_KINDS)
    if isinstance(kinds, str):
        items = [part.strip() for part in kinds.split(',') if part.strip()]
    elif isinstance(kinds, (list, tuple, set, frozenset)):
        items = [str(part).strip() for part in kinds if str(part).strip()]
    else:
        raise CallFailed('runtime', f'export_labels: kinds must be a list of {", ".join(sorted(LABEL_KINDS))}')
    if not items:
        raise CallFailed('runtime', f'export_labels: kinds cannot be empty (choose from {", ".join(sorted(LABEL_KINDS))})')
    bad = [k for k in items if k not in LABEL_KINDS]
    if bad:
        raise CallFailed('runtime', f'export_labels: unknown kind(s) {", ".join(bad)} (takes {", ".join(sorted(LABEL_KINDS))})')
    return set(items)


def _parse_rva(value, module_size: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        rva = value
    elif isinstance(value, str):
        try:
            rva = int(value, 0)
        except ValueError:
            return None
    else:
        return None
    return rva if 0 <= rva < module_size else None


def _keep_labels(lines: list[str], module: str, module_size: int, timestamp: int, regenerated: set[str]):
    """Splits existing labels file lines into kept rows for this build (kinds not being regenerated,
    extra fields preserved) and verbatim lines for other builds. Malformed lines are dropped."""
    kept: list[dict] = []
    other_builds: list[str] = []
    mod_lower = module.lower()
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        row_mod = row.get('module')
        if (isinstance(row_mod, str) and row_mod.lower() == mod_lower
                and row.get('module_size') == module_size and row.get('timestamp') == timestamp):
            rva = _parse_rva(row.get('rva'), module_size)
            name, kind = row.get('name'), row.get('kind')
            if rva is not None and isinstance(name, str) and name and isinstance(kind, str) and kind:
                if kind not in regenerated:
                    extra = {k: v for k, v in row.items() if k not in LABEL_BASE_KEYS}
                    kept.append({'rva': rva, 'name': name, 'kind': kind, 'extra': extra})
            continue
        if 'rva' in row and 'name' in row and 'timestamp' in row:
            other_builds.append(raw.rstrip('\r\n'))
    return kept, other_builds


def merge_labels(rows: list[dict]) -> list[dict]:
    """One row per RVA, sorted by RVA: user < global < exec < interface < vtable/other."""
    ordered = sorted(rows, key=lambda row: (row['rva'], LABEL_RANK.get(row['kind'], 4)))
    out: list[dict] = []
    last_rva = None
    for row in ordered:
        if row['rva'] == last_rva:
            continue
        last_rva = row['rva']
        out.append(row)
    return out


async def export_labels(client, path: str, *, module=None, kinds=('exec', 'vtable'),
                        timeout: float = DEFAULT_LABELS_TIMEOUT) -> dict:
    """Exports reflected labels (`exec`, `vtable`) for `module` (default: main module) into `path`,
    preserving user names, globals, non-regenerated kinds, extra keys (signatures) and other builds."""
    if not isinstance(path, str) or not path.strip():
        raise CallFailed('runtime', 'export_labels: file path is required')
    wanted = _parse_kinds(kinds)
    abspath = os.path.abspath(path)

    key = _check_outcome(await client.run(chunk=MODULE_KEY_CHUNK, args=[module], timeout=min(timeout, 30.0)))
    mod_name, base, mod_size, timestamp = key['module'], int(key['base']), int(key['size']), int(key['timestamp'])

    try:
        with open(abspath, encoding='utf-8') as handle:
            existing_lines = handle.read().splitlines()
    except FileNotFoundError:
        existing_lines = []
    except OSError as error:
        raise CallFailed('runtime', f'export_labels: cannot read {abspath}: {error}') from error

    kept, other_builds = _keep_labels(existing_lines, mod_name, mod_size, timestamp, wanted)
    globals_count = sum(1 for row in kept if row['kind'] == 'global')
    user_count = sum(1 for row in kept if row['kind'] == 'user')
    rows = list(kept)

    exec_count = 0
    if 'exec' in wanted:
        exec_pairs = _check_outcome(await client.run(
            chunk=EXEC_LABELS_CHUNK, args=[base, mod_size], timeout=timeout, max_bytes=EXPORT_MAX_BYTES)) or []
        for rva, name in exec_pairs:
            if isinstance(rva, int) and 0 <= rva < mod_size and isinstance(name, str) and name:
                rows.append({'rva': rva, 'name': name, 'kind': 'exec', 'extra': {}})
                exec_count += 1

    vtable_count = 0
    if 'vtable' in wanted:
        vt_pairs = _check_outcome(await client.run(
            chunk=VTABLE_LABELS_CHUNK, args=[base, mod_size], timeout=timeout, max_bytes=EXPORT_MAX_BYTES)) or []
        for rva, name in vt_pairs:
            if isinstance(rva, int) and 0 <= rva < mod_size and isinstance(name, str) and name:
                rows.append({'rva': rva, 'name': name, 'kind': 'vtable', 'extra': {}})
                vtable_count += 1

    merged = merge_labels(rows)
    out_lines = list(other_builds)
    for row in merged:
        record = {'kind': row['kind'], 'module': mod_name, 'module_size': mod_size,
                  'name': row['name'], 'rva': hex(row['rva']), 'timestamp': timestamp}
        if row.get('extra'):
            record.update(row['extra'])
        out_lines.append(json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(',', ':')))

    try:
        _write_atomic(abspath, ('\n'.join(out_lines) + '\n') if out_lines else '')
    except OSError as error:
        raise CallFailed('runtime', f'export_labels: cannot write {abspath}: {error}') from error

    return {
        'path': abspath,
        'module': mod_name,
        'module_size': mod_size,
        'timestamp': timestamp,
        'total': len(merged),
        'globals': globals_count,
        'user': user_count,
        'exec': exec_count,
        'vtables': vtable_count,
        'other_builds': len(other_builds),
    }


def _is_enum_prop(prop_type: str) -> bool:
    return prop_type in ('EnumProperty', 'ByteProperty')


def _layout_part(part: dict) -> dict:
    out = {'type': part['type'], 'size': int(part.get('size', 0))}
    if part.get('struct'):
        out['struct'] = part['struct']
    if _is_enum_prop(part['type']):
        if part.get('enum'):
            out['enum'] = part['enum']
    elif part.get('class'):
        out['class'] = part['class']
    return out


def _layout_field_line(owner: str, prop: dict, refer) -> dict:
    prop_type = prop['type']
    size = int(prop.get('size', 0))
    line = {'kind': 'field', 'owner': owner, 'field': prop['name'], 'offset': hex(int(prop['offset'])),
            'size': size, 'type': prop_type}
    is_array, is_set, is_map = prop_type == 'ArrayProperty', prop_type == 'SetProperty', prop_type == 'MapProperty'
    if prop_type == 'BoolProperty' and prop.get('mask') is not None:
        line['bool_mask'] = int(prop['mask'])
    if is_array or is_set or is_map:
        inner = prop.get('inner')
        if isinstance(inner, dict) and inner.get('type'):
            line['key' if is_map else 'element'] = _layout_part(inner)
            _refer_part(inner, refer)
        value = prop.get('value')
        if is_map and isinstance(value, dict) and value.get('type'):
            line['value'] = _layout_part(value)
            _refer_part(value, refer)
        stride = prop.get('stride')
        if (is_set or is_map) and stride:
            line['stride'] = int(stride)
            if is_map and prop.get('value_offset') is not None:
                line['value_offset'] = hex(int(prop['value_offset']))
    else:
        if prop.get('struct'):
            line['struct'] = prop['struct']
            refer(prop['struct'], False, 0)
        if _is_enum_prop(prop_type):
            if prop.get('enum'):
                line['enum'] = prop['enum']
                refer(prop['enum'], True, 1 if prop_type == 'ByteProperty' else size)
        elif prop.get('class'):
            line['class'] = prop['class']
            refer(prop['class'], False, 0)
    return line


def _refer_part(part: dict, refer):
    if part.get('struct'):
        refer(part['struct'], False, 0)
    prop_type = part.get('type', '')
    if _is_enum_prop(prop_type):
        if part.get('enum'):
            refer(part['enum'], True, 1 if prop_type == 'ByteProperty' else int(part.get('size', 0)))
    elif part.get('class'):
        refer(part['class'], False, 0)


async def export_layout(client, path: str, names, *, closure: int | None = None,
                        timeout: float = DEFAULT_LAYOUT_TIMEOUT) -> dict:
    """Exports Unreal classes, structs, their own fields (sorted by offset) and enums into `path`
    as JSONL accepted by `reagentlive_ida.layout_types.layouts`."""
    if not isinstance(path, str) or not path.strip():
        raise CallFailed('runtime', 'export_layout: file path is required')
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, (list, tuple)) or not names or not all(isinstance(n, str) and n.strip() for n in names):
        raise CallFailed('runtime', 'export_layout: types must be a non-empty list of type or enum names')
    if closure is not None and (isinstance(closure, bool) or not isinstance(closure, int) or closure < 0):
        raise CallFailed('runtime', f'export_layout: closure must be an integer >= 0, got {closure!r}')

    abspath = os.path.abspath(path)
    follow = closure is not None
    max_depth = closure or 0

    queue: deque[tuple[str, int, bool]] = deque()
    queued_types: set[str] = set()
    enums: dict[str, dict] = {}
    missing: list[str] = []
    capped = False

    def want_type(name: str, depth: int, is_root: bool = False):
        nonlocal capped
        if name in queued_types:
            return
        if len(queued_types) >= MAX_LAYOUT_TYPES:
            capped = True
            return
        queued_types.add(name)
        queue.append((name, depth, is_root))

    def want_enum(name: str, size: int | None, entries=None):
        entry = enums.get(name)
        if entry is None:
            enums[name] = {'size': size or None, 'entries': entries}
        else:
            if not entry['size'] and size:
                entry['size'] = size
            if entry['entries'] is None and entries is not None:
                entry['entries'] = entries

    for raw in names:
        want_type(raw.strip(), 0, is_root=True)

    lines: list[str] = []
    classes_count = structs_count = fields_count = enums_count = 0

    while queue:
        # Process roots (check_enum=True) separately from follow-ups so root enums are detected.
        first_root = queue[0][2]
        batch: list[tuple[str, int, bool]] = []
        while queue and len(batch) < LAYOUT_BATCH and queue[0][2] == first_root:
            batch.append(queue.popleft())

        batch_names = [item[0] for item in batch]
        results = _check_outcome(await client.run(
            chunk=LAYOUT_TYPES_CHUNK, args=[batch_names, first_root], timeout=timeout,
            max_bytes=EXPORT_MAX_BYTES)) or []

        for (type_name, depth, is_root), item in zip(batch, results):
            if not isinstance(item, dict) or not item.get('found'):
                if is_root:
                    missing.append(type_name)
                continue
            if item['found'] == 'enum':
                want_enum(type_name, None, item.get('entries') or [])
                continue

            kind = 'class' if item.get('kind') == 'class' else 'struct'
            head = {'kind': kind, 'name': type_name, 'size': hex(int(item.get('size', 0)))}
            super_name = item.get('super')
            if isinstance(super_name, str) and super_name:
                head['super'] = super_name
                if follow:
                    want_type(super_name, depth)
            if kind == 'class':
                classes_count += 1
            else:
                structs_count += 1
            lines.append(json.dumps(head, ensure_ascii=False, separators=(',', ':')))

            def refer(ref_name: str, is_enum: bool, size: int):
                if not follow:
                    return
                if is_enum:
                    want_enum(ref_name, size or None)
                elif depth < max_depth:
                    want_type(ref_name, depth + 1)

            own_fields = sorted(item.get('fields') or [], key=lambda f: int(f.get('offset', 0)))
            for prop in own_fields:
                field_line = _layout_field_line(type_name, prop, refer)
                lines.append(json.dumps(field_line, ensure_ascii=False, separators=(',', ':')))
                fields_count += 1

    # Fetch any enums referenced by fields whose entries were not resolved yet.
    pending_enums = [name for name, info in enums.items() if info['entries'] is None]
    for start in range(0, len(pending_enums), LAYOUT_BATCH):
        batch_names = pending_enums[start:start + LAYOUT_BATCH]
        results = _check_outcome(await client.run(
            chunk=LAYOUT_ENUMS_CHUNK, args=[batch_names], timeout=timeout, max_bytes=EXPORT_MAX_BYTES)) or []
        for name, item in zip(batch_names, results):
            if isinstance(item, dict) and item.get('found'):
                enums[name]['entries'] = item.get('entries') or []

    for name, info in enums.items():
        if info['entries'] is None:
            continue
        values = [[str(entry['name']), int(entry['value'])] for entry in info['entries']]
        record = {'kind': 'enum', 'name': name}
        if info['size']:
            record['size'] = int(info['size'])
        record['values'] = values
        lines.append(json.dumps(record, ensure_ascii=False, separators=(',', ':')))
        enums_count += 1

    try:
        _write_atomic(abspath, ('\n'.join(lines) + '\n') if lines else '')
    except OSError as error:
        raise CallFailed('runtime', f'export_layout: cannot write {abspath}: {error}') from error

    return {
        'path': abspath,
        'classes': classes_count,
        'structs': structs_count,
        'fields': fields_count,
        'enums': enums_count,
        'missing': missing,
        'capped': capped,
    }


SDK_TICK_CHUNK = """if not ue or not unreal or not unreal._ then error('the ue module is not loaded on this agent', 0) end
unreal._.wait_game()
return ue.count()"""

SDK_PAGE_CHUNK = """local after, max, functions = ...
return unreal._.sdk_page(after, max, functions)"""

SDK_GLOBALS_CHUNK = """return unreal._.sdk_globals()"""

NO_TICK = ('sdk_dump: no game-thread tick ({why}); reflection reads need one: arm it (unreal.draw_arm() in lua_write, as '
           'the host notes allow) or wait for the game to tick, then dump again')


def sdk_path(module: str, timestamp: int, size: int) -> str:
    """Where the SDK dump of one build lives: `<home>/sdk/<build key>.jsonl` (`REAGENTLIVE_HOME` respected)."""
    return under('sdk', build_key(module, timestamp, size) + '.jsonl')


def readable_row(host, row: dict) -> dict:
    """An SDK file row with `readable` beside its own name (and each param's) from the host's names map
    (names.HostNames), or none of them."""
    row.pop('readable', None)
    for param in row.get('params') or []:
        if isinstance(param, dict):
            param.pop('readable', None)
    if host.map is None:
        return row
    host.map.fresh()
    key = 'field' if row.get('kind') == 'field' else 'name'
    if isinstance(row.get(key), str):
        shown = host.map.for_row(row[key], row.get('owner'), row.get('type'), row.get('size'))
        if shown is not None:
            row['readable'] = shown
    if row.get('kind') == 'function':
        for param in row.get('params') or []:
            if isinstance(param, dict) and isinstance(param.get('name'), str):
                shown = host.map.for_row(param['name'], row.get('name'), param.get('type'), param.get('size'))
                if shown is not None:
                    param['readable'] = shown
    return row


def _dumps(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(',', ':'))


def _sdk_type_rows(item: dict) -> tuple[dict, list[dict]]:
    """A page's type as its layout rows: the type line and its field lines, each with `path`."""
    path, name = item['path'], item['name']
    head = {'kind': 'class' if item.get('kind') == 'class' else 'struct', 'name': name,
            'size': hex(int(item.get('size') or 0))}
    if isinstance(item.get('super'), str) and item['super']:
        head['super'] = item['super']
    head.update(path=path, package=item.get('package'), flags=int(item.get('flags') or 0))
    fields = []
    for prop in item.get('fields') or []:
        line = _layout_field_line(name, prop, lambda *_: None)
        line['path'] = f'{path}:{prop["name"]}'
        line['array_dim'] = int(prop.get('dim') or 1)
        line['flags'] = int(prop.get('flags') or 0)
        if prop.get('meta_class'):
            line['meta_class'] = prop['meta_class']
        if prop.get('underlying'):
            line['underlying'] = prop['underlying']
        fields.append(line)
    return head, fields


def _sdk_param(prop: dict) -> dict:
    """A function parameter as a function row holds it: a field line's keys less kind and owner, `field` as
    `name`, plus flags (CPF_*), and array_dim, meta_class and underlying when they apply."""
    line = _layout_field_line('', prop, lambda *_: None)
    del line['kind'], line['owner']
    line = {'name': line.pop('field'), **line, 'flags': int(prop.get('flags') or 0)}
    if int(prop.get('dim') or 1) != 1:
        line['array_dim'] = int(prop['dim'])
    if prop.get('meta_class'):
        line['meta_class'] = prop['meta_class']
    if prop.get('underlying'):
        line['underlying'] = prop['underlying']
    return line


def _sdk_function_rows(item: dict) -> list[dict] | None:
    """A page's type's own functions as function rows (None when they were not walked or did not read):
    path `<type path>:<function>`, flags (FUNC_*), the exec entry as an rva in the process image (or
    exec_module beside it, or exec_addr in no module; none when null), parms_size, return_offset when it
    returns, and its parameters in declaration order."""
    found = item.get('functions')
    if item.get('functions_unreadable') or found is None:
        return None
    rows = []
    for fn in (found if isinstance(found, list) else []):
        row = {'kind': 'function', 'owner': item['name'], 'name': fn['name'], 'path': f"{item['path']}:{fn['name']}",
               'flags': int(fn.get('flags') or 0)}
        entry = fn.get('exec')
        if isinstance(entry, dict) and isinstance(entry.get('rva'), int):
            row['exec'] = hex(entry['rva'])
            if entry.get('module'):
                row['exec_module'] = entry['module']
        elif isinstance(entry, dict) and isinstance(entry.get('address'), int):
            row['exec_addr'] = hex(entry['address'])
        row['parms_size'] = int(fn.get('parms_size') or 0)
        if fn.get('return_offset') is not None:
            row['return_offset'] = hex(int(fn['return_offset']))
        params = fn.get('params')
        row['params'] = [_sdk_param(p) for p in (params if isinstance(params, list) else [])]
        rows.append(row)
    return rows


def _sdk_enum_row(item: dict) -> dict:
    return {'kind': 'enum', 'name': item['name'],
            'values': [[str(entry['name']), int(entry['value'])] for entry in item.get('entries') or []],
            'path': item['path'], 'package': item.get('package'), 'flags': int(item.get('flags') or 0)}


_GLOBAL_KEYS = ('status', 'rva', 'module', 'count', 'more', 'candidates', 'address', 'slot', 'check', 'vtables',
                'agree', 'others', 'others_more', 'what', 'how')


def _sdk_globals_row(found: dict, module: str, size: int, timestamp: int) -> dict:
    """The walker's globals as the SDK's globals row: each of the four {status, rva?, ..., what, how},
    numbers as hex text, keyed to the build as label rows are; and EngineVersion as the walker gave it."""
    row = {'kind': 'globals', 'path': SDK_GLOBALS_PATH, 'module': module, 'module_size': size, 'timestamp': timestamp}
    for name in SDK_GLOBAL_NAMES:
        entry = found.get(name) if isinstance(found, dict) else None
        if not isinstance(entry, dict):
            entry = {'status': 'unavailable', 'how': 'the walker gave nothing'}
        entry = dict(entry)
        for key in ('rva', 'address'):
            if isinstance(entry.get(key), int) and not isinstance(entry[key], bool):
                entry[key] = hex(entry[key])
        if isinstance(entry.get('candidates'), list):
            entry['candidates'] = [hex(int(c)) for c in entry['candidates']]
        if isinstance(entry.get('others'), list):
            entry['others'] = [{key: hex(value) if key in ('rva', 'address') and isinstance(value, int) else value
                                for key, value in other.items()} for other in entry['others']
                               if isinstance(other, dict)]
        row[name] = {key: entry[key] for key in _GLOBAL_KEYS if key in entry} | \
            {key: value for key, value in entry.items() if key not in _GLOBAL_KEYS}
    version = found.get('EngineVersion') if isinstance(found, dict) else None
    if not isinstance(version, dict):
        version = {'status': 'unavailable', 'how': 'the walker gave nothing'}
    version = dict(version)
    if isinstance(version.get('rva'), int) and not isinstance(version['rva'], bool):
        version['rva'] = hex(version['rva'])
    row['EngineVersion'] = version
    return row


def _globals_brief(row: dict) -> dict:
    """The dump result's view of a globals row: each global's rva, or its status (and count)."""
    brief = {}
    for name in SDK_GLOBAL_NAMES:
        entry = row.get(name) or {}
        if entry.get('status') == 'found' and 'module' not in entry:
            brief[name] = entry.get('rva')
        elif entry.get('status') == 'found':
            brief[name] = f"{entry['module']}+{entry.get('rva')}"
        elif entry.get('status') == 'ambiguous':
            brief[name] = f"ambiguous ({entry.get('count')} slots)"
        else:
            brief[name] = entry.get('status', 'unavailable')
    version = row.get('EngineVersion') or {}
    brief['EngineVersion'] = version.get('version') or (
        f"{version['status']}: {version['branch']}" if version.get('branch') else version.get('status', 'unavailable'))
    return brief


def _field_order(row: dict):
    offset = row.get('offset', 0)
    return (int(offset, 0) if isinstance(offset, str) else int(offset), int(row.get('bool_mask') or 0),
            str(row.get('field', '')), str(row.get('path', '')))


def _read_sdk(path: str) -> tuple[dict, dict, dict, dict, dict | None, int]:
    """An SDK file's rows: types by path, their fields and their functions by owner path, enums by path, the
    globals row (or None), and the count of lines dropped (unparsable, or without a path)."""
    types, fields, functions, enums, globals_row, dropped = {}, {}, {}, {}, None, 0
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return types, fields, functions, enums, None, 0
    except OSError as error:
        raise CallFailed('runtime', f'sdk_dump: cannot read {path}: {error}') from error
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            dropped += 1
            continue
        if not isinstance(row, dict) or not isinstance(row.get('path'), str) or not row['path']:
            dropped += 1
            continue
        kind = row.get('kind')
        if kind in ('class', 'struct'):
            types[row['path']] = row
        elif kind == 'enum':
            enums[row['path']] = row
        elif kind == 'field' and ':' in row['path']:
            fields.setdefault(row['path'].rpartition(':')[0], {})[row['path']] = row
        elif kind == 'function' and ':' in row['path']:
            functions.setdefault(row['path'].rpartition(':')[0], {})[row['path']] = row
        elif kind == 'globals' and row['path'] == SDK_GLOBALS_PATH:
            globals_row = row
        else:
            dropped += 1
    return types, fields, functions, enums, globals_row, dropped


def _enum_sizes(fields: dict, enums: dict):
    """Each enum's size and underlying type from the first field (in file order) holding it, by short name,
    as export_layout sizes its enums; an enum no field holds has neither."""
    found: dict[str, tuple[int, str | None]] = {}
    for owner in sorted(fields):
        for row in sorted(fields[owner].values(), key=_field_order):
            dim = max(int(row.get('array_dim') or 1), 1)
            parts = [(row, int(row.get('size') or 0) // dim)]
            parts += [(row[key], int(row[key].get('size') or 0)) for key in ('element', 'key', 'value')
                      if isinstance(row.get(key), dict)]
            for part, size in parts:
                name = part.get('enum')
                if not name or name in found or not _is_enum_prop(part.get('type', '')):
                    continue
                if part['type'] == 'ByteProperty':
                    found[name] = (1, 'ByteProperty')
                elif size:
                    found[name] = (size, part.get('underlying'))
    for row in enums.values():
        row.pop('size', None)
        row.pop('underlying', None)
        hit = found.get(row['name'])
        if hit:
            row['size'] = hit[0]
            if hit[1]:
                row['underlying'] = hit[1]


def _no_tick(probe, waited: float):
    """The probe's failure as the dump's error: a clear one when no game-thread tick runs."""
    error = probe.envelope.get('error') or {}
    message = error.get('message', '')
    if 'no engine tick has run yet' in message:
        return CallFailed('unavailable', NO_TICK.format(why='none has run yet'))
    if error.get('kind') == 'limit' and message.startswith('timeout'):
        return CallFailed('unavailable', NO_TICK.format(why=f'none within {waited:g} s'))
    return CallFailed(error.get('kind', 'agent'), message)


def _hang_killed(outcome) -> bool:
    """Whether a page call died at the hang guard (a stall in the game, not the walk); other limits stand."""
    error = outcome.envelope.get('error') or {}
    return (not outcome.ok and error.get('kind') == 'limit'
            and str(error.get('message', '')).startswith('hang guard:'))


async def dump_sdk(client, *, timeout: float = DEFAULT_SDK_TIMEOUT, page_rows: int = SDK_PAGE_ROWS,
                   functions: bool = SDK_FUNCTIONS, names=None, file: str | None = None) -> dict:
    """Walks every loaded class, script struct and enum into this build's SDK file (`sdk_path`), merged with
    the rows already there, or into `file` (the caller's path), written fresh from this walk alone and never
    merged: a type or enum seen again replaces its rows (a type's fields with it, and its
    functions when they were walked and read), one not seen is kept, a new one is added. Rows are sorted by
    path (fields by offset, functions by name): one state, one file. functions: each class's own functions.
    names: a row's namer (readable_row over the host's names) giving each row its `readable` name;
    without it no row keeps one."""
    started = time.monotonic()
    key = _check_outcome(await client.run(chunk=MODULE_KEY_CHUNK, args=[None], timeout=min(timeout, 30.0)))
    module, size, timestamp = key['module'], int(key['size']), int(key['timestamp'])
    path = os.path.abspath(file) if file else sdk_path(module, timestamp, size)

    waited = min(timeout, SDK_TICK_WAIT)
    probe = await client.run(chunk=SDK_TICK_CHUNK, timeout=waited)
    if not probe.ok:
        raise _no_tick(probe, waited)

    new_types: dict[str, tuple[dict, list[dict]]] = {}
    new_functions: dict[str, list[dict]] = {}
    functions_lost = 0
    new_enums: dict[str, dict] = {}
    unreadable: set[str] = set()
    after, pages, retried, tries = 0, 0, 0, 0
    while after is not None:
        outcome = await client.run(chunk=SDK_PAGE_CHUNK, args=[after, page_rows, bool(functions)], timeout=timeout,
                                   max_bytes=EXPORT_MAX_BYTES)
        if _hang_killed(outcome) and tries < SDK_PAGE_RETRIES:
            tries += 1                  # a random stall at the wrong moment: read the same page again
            retried += 1
            continue
        page = _check_outcome(outcome) or {}
        pages, tries = pages + 1, 0
        for item in page.get('types') or []:
            new_types[item['path']] = _sdk_type_rows(item)
            walked = _sdk_function_rows(item)
            if walked is not None:
                new_functions[item['path']] = walked
            else:
                new_functions.pop(item['path'], None)
                functions_lost += bool(item.get('functions_unreadable'))
        for item in page.get('enums') or []:
            new_enums[item['path']] = _sdk_enum_row(item)
        unreadable.update(page.get('unreadable') or [])
        nxt = page.get('after')
        if nxt is not None and (isinstance(nxt, bool) or not isinstance(nxt, int) or nxt <= after):
            raise CallFailed('runtime', f'sdk_dump: a page went back to slot {nxt!r} from {after}')
        after = nxt
    unreadable -= set(new_types) | set(new_enums)   # read on another page (a slot reused between pages)

    # The four engine globals: one more call, after the pages. Its failure keeps the pages' work (and the
    # file's old globals row); the result says why.
    new_globals, globals_error = None, None
    tries = 0
    while True:
        outcome = await client.run(chunk=SDK_GLOBALS_CHUNK, timeout=timeout)
        if _hang_killed(outcome) and tries < SDK_PAGE_RETRIES:
            tries += 1
            retried += 1
            continue
        break
    if outcome.ok:
        new_globals = _sdk_globals_row(outcome.envelope.get('value'), module, size, timestamp)
    else:
        error = outcome.envelope.get('error') or {}
        globals_error = f"{error.get('kind', 'agent')}: {error.get('message', '')}"

    types, fields, functions_, enums, globals_row, dropped = ({}, {}, {}, {}, None, 0) if file else _read_sdk(path)

    def all_paths(types, enums, fields, functions_):
        # A function's key is apart from a field's: the two may share a path.
        return (set(types) | set(enums) | {p for rows in fields.values() for p in rows}
                | {('function', p) for rows in functions_.values() for p in rows})
    old_paths = all_paths(types, enums, fields, functions_)
    new_paths = (set(new_types) | set(new_enums) | {row['path'] for _, rows in new_types.values() for row in rows}
                 | {('function', row['path']) for rows in new_functions.values() for row in rows})
    for type_path, (head, rows) in new_types.items():
        types[type_path] = head
        fields[type_path] = {row['path']: row for row in rows}
    for type_path, rows in new_functions.items():   # functions not walked or unread this time: kept
        functions_[type_path] = {row['path']: row for row in rows}
    enums.update(new_enums)
    _enum_sizes(fields, enums)
    if new_globals:
        globals_row = new_globals   # the newest wins whole

    def plain(row: dict) -> dict:
        if names is not None:
            return names(row)
        row.pop('readable', None)
        for param in row.get('params') or []:
            if isinstance(param, dict):
                param.pop('readable', None)
        return row
    for rows in (types, enums):
        for row in rows.values():
            plain(row)
    for owned in (fields, functions_):
        for rows in owned.values():
            for row in rows.values():
                plain(row)

    lines = [_dumps(globals_row)] if globals_row else []
    for type_path in sorted(types):
        lines.append(_dumps(types[type_path]))
        lines.extend(_dumps(row) for row in sorted(fields.get(type_path, {}).values(), key=_field_order))
        lines.extend(_dumps(row) for _, row in sorted(functions_.get(type_path, {}).items()))
    for owner in sorted((set(fields) | set(functions_)) - set(types)):   # rows with no type line (an edited file): kept
        lines.extend(_dumps(row) for row in sorted(fields.get(owner, {}).values(), key=_field_order))
        lines.extend(_dumps(row) for _, row in sorted(functions_.get(owner, {}).items()))
    lines.extend(_dumps(enums[enum_path]) for enum_path in sorted(enums))
    final_paths = all_paths(types, enums, fields, functions_)

    try:
        _write_atomic(path, ('\n'.join(lines) + '\n') if lines else '')
    except OSError as error:
        raise CallFailed('runtime', f'sdk_dump: cannot write {path}: {error}') from error

    result = {
        'path': path,
        'merged': not file,
        'module': module,
        'types': len(types),
        'fields': sum(len(rows) for rows in fields.values()),
        'functions': sum(len(rows) for rows in functions_.values()),
        'enums': len(enums),
        'added': len(new_paths - old_paths),
        'replaced': len(new_paths & old_paths),
        'kept': len((old_paths - new_paths) & final_paths),
        'unreadable': len(unreadable),
        'pages': pages,
        'retried': retried,
        'elapsed_s': round(time.monotonic() - started, 2),
    }
    removed = len(old_paths - final_paths)
    if removed:
        result['removed'] = removed   # fields a type seen again no longer declares
    if dropped:
        result['dropped_lines'] = dropped
    if unreadable:
        result['unreadable_owners'] = sorted(unreadable)[:SDK_UNREADABLE_SHOWN]
    if functions_lost:
        result['functions_unreadable'] = functions_lost   # classes whose functions did not read: old rows kept
    if globals_row:
        result['globals'] = _globals_brief(globals_row)
    if globals_error:
        result['globals_error'] = globals_error + ('; the file keeps its old globals row' if globals_row else '')
    return result


__all__ = [
    'DEFAULT_LABELS_TIMEOUT', 'DEFAULT_LAYOUT_TIMEOUT', 'DEFAULT_SDK_TIMEOUT', 'EXEC_LABELS_CHUNK', 'LABEL_KINDS',
    'LAYOUT_ENUMS_CHUNK', 'LAYOUT_TYPES_CHUNK', 'MAX_LAYOUT_TYPES', 'MODULE_KEY_CHUNK', 'SDK_GLOBALS_CHUNK',
    'SDK_FUNCTIONS', 'SDK_GLOBAL_NAMES', 'SDK_GLOBALS_PATH', 'SDK_PAGE_CHUNK', 'SDK_TICK_CHUNK', 'VTABLE_LABELS_CHUNK', 'dump_sdk', 'export_labels', 'export_layout', 'merge_labels', 'readable_row',
    'sdk_path',
]
