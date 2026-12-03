"""The Unreal verbs (MCP tools and CLI commands, registered in tools.py and cli.py), each a function of the
core's `verbs.Tools` (its client, names and answer):

    answer = await verbs.find(tools, cls='PlayerController')

The typed reads (`find`, `get`, `each`, `read`, `peek`) are thin wrappers over the shipped library's
`unreal.*` functions (lua/lib/ue/), which every call carries; `script` reads a Blueprint function's bytecode
in one chunk, decodes it here (kismet.py) and names its operands in a second. `export_labels`,
`export_layout` and `sdk_dump` run export.py, `assets_export` assets.py; `game_thread` drives the Draw hook.
"""
from __future__ import annotations

import time
from dataclasses import replace

from ..client.client import Outcome, convert_args, failed
from ..client.connection import CallFailed
from ..verbs import Answer, Tools
from . import assets, export, kismet

GAME_THREAD_ACTIONS = ('state', 'find', 'arm', 'off')
GAME_THREAD_CHUNK = """local action, force, wait_ms = ...
if not draw then error('game_thread: draw module is not loaded on this agent', 0) end
local s
if action == 'state' then
  return draw.state()
elseif action == 'find' then
  s = draw.find()
elseif action == 'arm' then
  s = force and draw.arm{force = true} or draw.arm()
elseif action == 'off' then
  return draw.off()
else
  error('game_thread: action must be state, find, arm or off', 0)
end
local stop = rl.time_us() + (wait_ms or 2000) * 1000
while s.mode == 'waiting' and rl.time_us() < stop do
  rl.yield()
  s = draw.state()
end
return s"""
GAME_THREAD_ADDR_KEYS = frozenset({'viewport', 'table', 'draw', 'entry'})
# The typed reads: fixed chunks over the library; their args convert as lua_read's do. find and each
# answer one shape, {rows, more, note?}: rows a list (empty too), more true when max cut it; each adds failed?.
FIND_CHUNK = ('local options = ...\nlocal rows, more, note = unreal.find(options)\n'
              'return {rows = rows, more = more == true, note = note}')
GET_CHUNK = 'local object, paths, options = ...\nreturn unreal.get(object, paths, options)'
EACH_CHUNK = ('local options = ...\nlocal rows, more, note, failed = unreal.each(options)\n'
              'return {rows = rows, more = more == true, note = note, failed = failed}')
READ_CHUNK = """local target, offset, n, layout = ...
local L
if layout then
  local ok, parsed = pcall(native.layout, layout)
  if not ok then error('read: ' .. tostring(parsed):gsub('^native%.layout: ', ''), 0) end
  L = parsed
  if n and n ~= L.size then error(string.format('read: the layout is %d bytes, n is %d: leave n out', L.size, n), 0) end
  n = L.size
end
n = n or 64
local bytes
if math.type(target) == 'integer' then bytes = mem.read(target + offset, n)
else bytes = ue.read(unreal.ref(target), offset, n) end
if not L then return rl.bin(bytes) end
local out = native.unpack(bytes, L)
for _, f in ipairs(L.fields) do   -- pointers as "0x..." text, as results show addresses
  local key = f.name or string.format('+0x%x', f.offset)
  if f.type == 'ptr' then
    local v = out[key]
    if f.array then for i, p in ipairs(v) do v[i] = string.format('0x%x', p) end
    else out[key] = string.format('0x%x', v) end
  end
end
return out"""
# peek: an address, or an object's address plus offset; unreal.peek where the ue module is loaded.
PEEK_CHUNK = """local target, offset, n, owner, regions = ...
local a
if math.type(target) == 'integer' then a = target + offset
else a = ue.info(unreal.ref(target)).address + offset end
if ue and unreal then return unreal.peek(a, {n = n, owner = owner, regions = regions}) end
if owner then error('peek: owner needs the ue module', 0) end
return native.peek(a, {n = n, regions = regions})"""
NATIVE_MEMBER_CHUNK = 'local object, offset, text = ...\nreturn unreal._.native_place(object, offset, text)'
# script: the function and its bytecode (with the size of the engine's Vector struct, which says whether
# vector constants hold doubles or floats, and the class's other scripts for an uber graph, whose events
# enter it), then the decoded operands' names in one call. Properties are named by pairing each struct's
# property chain (ChildProperties, then each FField's Next) with ue.props, which lists the same chain in
# order: the function, its class chain, the called functions and the types (and meta classes) the named
# properties hold.
SCRIPT_CHUNK = """local target, name, decode, events = ...
local fn
if name then
  local want, hit, loose = string.lower(name)
  for _, f in ipairs(unreal.functions(target)) do
    local full = f.owner .. ':' .. f.name
    if f.name == name or full == name then hit = f break end
    if not loose and (string.lower(f.name) == want or string.lower(full) == want) then loose = f end
  end
  hit = hit or loose
  if not hit then error('script: no function ' .. name .. ' on ' .. unreal.describe(target).name, 0) end
  fn = hit.fn
else
  fn = unreal.ref(target)
end
local info = ue.info(fn)
local owner = info.outer and ue.info(info.outer)
local out = {fn = fn, address = info.address, name = info.name, owner = owner and owner.name or nil,
             code = rl.bin(ue.script(fn))}
if decode then
  local ok, size = pcall(function() return select(2, ue.super(unreal.struct('Vector'))) end)
  if ok then out.vector_size = size end
end
if events and owner and string.sub(info.name, 1, 16) == 'ExecuteUbergraph' then
  local ok_f, funcs = pcall(ue.funcs, info.outer)
  if ok_f then
    local others = {}
    for _, f in ipairs(funcs) do
      if f.name ~= info.name then
        local ok, code = pcall(ue.script, f.fn)
        if ok and #code > 0 then others[#others + 1] = {name = f.name, code = rl.bin(code)} end
        unreal._.breathe()
      end
    end
    out.others = others
  else
    out.events_note = 'uber graph events unavailable: ' .. tostring(funcs)
  end
end
return out"""
SYMBOLS_CHUNK = """local fn, objects, properties, names = ...
local P, refl = unreal._, ue.layout().reflection
local out = {names = {}, objects = {}, properties = {}}
for i, index in ipairs(names) do out.names[i] = ue.name(index) or false end
local seen, queue = {}, {}
local function want(r)
  local key = r and tostring(r)
  if key and not seen[key] and #queue < 256 then seen[key] = true queue[#queue + 1] = r end
end
local function chain(r)
  for _ = 1, 64 do
    if not r then return end
    local ok, up = pcall(ue.super, r)
    if not ok then return end
    want(r)
    r = up
  end
end
fn = ue.ref(fn)
chain(fn)
local info = ue.info(fn)
if info.outer then chain(info.outer) end
for i, a in ipairs(objects) do
  local r = ue.object(a)
  out.objects[i] = false
  if r then
    local o = ue.info(r)
    out.objects[i] = {name = o.name, owner = o.outer and ue.info(o.outer).name or nil, ref = r}
    chain(r)
  end
  P.breathe()
end
local pending, left = {}, 0
for _, a in ipairs(properties) do
  if not pending[a] then pending[a], left = true, left + 1 end
end
local found = {}
local function ptr_at(a) return mem.readable(a, 8) and mem.ptr(a) or nil end
local function holds(d)
  if not d then return end
  chain(d.struct)
  chain(d.class)
  chain(d.meta_class)
  holds(d.inner)
  holds(d.value)
end
local walked = 1
while left > 0 and walked <= #queue do
  local t = queue[walked]
  walked = walked + 1
  local ok, props = pcall(ue.props, t)
  if ok then
    local p, i = ptr_at(ue.info(t).address + refl.child_properties), 1
    while p and props[i] do
      if pending[p] then
        found[p], pending[p], left = {name = props[i].name, type = props[i].type}, nil, left - 1
        holds(props[i])
      end
      p, i = ptr_at(p + refl.field_next), i + 1
      if i % 64 == 0 then P.breathe() end
    end
  end
  P.breathe()
end
for i, a in ipairs(properties) do out.properties[i] = found[a] or false end
return out"""
SCRIPT_MORE = 'narrow it with match (statements holding a text), entry (one event) or to'
CALLS = frozenset({kismet.ex.FinalFunction, kismet.ex.LocalFinalFunction, kismet.ex.CallMath,
                   kismet.ex.CallMulticastDelegate})


async def typed(tools: Tools, tool: str, chunk: str, args: list, *, session: str | None = None,
                timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """One typed read: a fixed chunk over the library."""
    outcome = await tools.client.run(chunk=chunk, args=convert_args(args), session=session, timeout=timeout)
    return tools.answer(tool, outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                        rename=True)


async def find(tools: Tools, *, name: str | None = None, cls: str | None = None, outer=None, exact: bool = False,
               live: bool = False, max: int | None = None, **call) -> Answer:
    """Objects by name text and/or class (or a parent class): rows {ref, name, class, outer}."""
    options = {key: value for key, value in (('name', name), ('class', cls), ('outer', outer),
                                             ('exact', exact or None), ('live', live or None), ('max', max))
               if value is not None}
    return await typed(tools, 'find', FIND_CHUNK, [options], **call)


async def get(tools: Tools, object, paths=None, *, elements: int | None = None, nonzero: bool = False,
              **call) -> Answer:
    """An object's fields, one path's value ('A.B', 'Items[2].Count'), or a table of paths' values."""
    options = {key: value for key, value in (('elements', elements), ('nonzero', nonzero or None))
               if value is not None}
    return await typed(tools, 'get', GET_CHUNK, [object, paths, options], **call)


async def each(tools: Tools, *, cls: str, fields: list | None = None, outer=None, live: bool = True,
               max: int | None = None, **call) -> Answer:
    """One row per live instance of a class (or a subclass) with the chosen fields' values."""
    options = {key: value for key, value in (('class', cls), ('fields', fields), ('outer', outer),
                                             ('live', live), ('max', max)) if value is not None}
    return await typed(tools, 'each', EACH_CHUNK, [options], **call)


async def read(tools: Tools, target, n: int | None = None, *, offset: int = 0, layout: str | None = None,
               **call) -> Answer:
    """Raw bytes at an address, or of an object (a ref, its text or a name) at offset, its ref checked: n
    (64) bytes, or a typed layout ('u8 phase, pad 3, f32 duration') decoded into named values."""
    return await typed(tools, 'read', READ_CHUNK, [target, offset, n, layout], **call)


async def peek(tools: Tools, target, n: int | None = None, *, offset: int = 0, owner: bool = False,
               regions: bool = True, session: str | None = None, timeout: float | None = None,
               max_chars: int | None = None) -> Answer:
    """What n (8) qwords at an address (or an object's, at offset) hold, a row each: object, module (with
    `label` where the host's checked labels name the value; `address_label` the qword's own address), heap,
    value (with name_hint) or unreadable."""
    outcome = await tools.client.run(chunk=PEEK_CHUNK, args=convert_args([target, offset, n, bool(owner),
                                                                           bool(regions)]),
                                     session=session, timeout=timeout)
    value = outcome.envelope.get('value')
    if outcome.ok and isinstance(value, dict) and tools.code.labels and isinstance(value.get('rows'), list):
        rows = [row for row in value['rows'] if isinstance(row, dict)]
        wanted = {row.get('address') for row in rows} | {row.get('ptr') for row in rows if row.get('kind') == 'module'}
        try:
            known = await tools.code.label_names(wanted, outcome.notices)
        except CallFailed as error:
            known = {}
            outcome.notices.append(f'labels: {error.message}; no names')
        for row in rows:
            if row.get('kind') == 'module' and row.get('ptr') in known:
                row['label'] = known[row['ptr']]
            if row.get('address') in known:
                row['address_label'] = known[row['address']]
    return tools.answer('peek', outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                        rename=True)


async def native_member(tools: Tools, object, offset: int, type: str, name: str, **call) -> Answer:
    """Appends a native member (a name for state reflection does not list) to the host's native members file,
    after checking it on the object's class chain: no overlap with a reflected field, inside the class."""
    native = tools.names.native if tools.names is not None else None
    if native is None:
        return tools.refused('native_member', CallFailed('unavailable', 'native_member: the host config names no '
                                                                         'native members file (names.native)'))
    outcome = await tools.client.run(chunk=NATIVE_MEMBER_CHUNK, args=convert_args([object, offset,
                                                                                  f'{type} {name}']),
                                     session=call.get('session'), timeout=call.get('timeout'))
    placed = outcome.envelope.get('value')
    if outcome.ok and isinstance(placed, dict):
        try:
            line = native.append(str(placed['owner']), int(placed['offset']), str(placed['type']),
                                 str(placed['name']), int(placed['timestamp']))
        except (OSError, KeyError, ValueError) as error:
            return tools.refused('native_member', CallFailed('runtime', f'native_member: {error}'))
        outcome.envelope['value'] = {'line': line, 'file': native.path, 'owner': placed['owner']}
    return tools.answer('native_member', outcome, session=None, kept=False, max_chars=call.get('max_chars'),
                        rename=True)


async def script(tools: Tools, object, function: str | None = None, *, raw: bool = False, entry: int | None = None,
                 to: int | None = None, match: str | None = None, timeout: float | None = None,
                 max_chars: int | None = None) -> Answer:
    """A Blueprint function's bytecode as statements: {function, ref, size, statements [{offset, op, text,
    from?}], stopped?, events?, functions?, matched?}. object is the function (a ref, its text, an address or a
    name), or an object or class with `function` its name (Owner:Name picks one). raw: the bytes, undecoded.
    entry: one event, the statements reachable from that offset (gotos, branches and pushes followed); to:
    statements before it (with entry: from entry to there, in order). A statement a goto, branch or push of the
    script enters lists their offsets in from. An uber graph read whole lists its events. match: statements
    whose text or op contains it, any case, alternatives split by | (events: only those whose name matches);
    matched says how many of how many. Decoded here, so no session keeps the value: a cut one's digest points
    at match, entry and to."""
    def answer(outcome):
        return tools.answer('script', outcome, session=None, kept=False, max_chars=max_chars, more=SCRIPT_MORE)

    for name, given in (('entry', entry), ('to', to)):
        if given is not None and given < 0:
            return answer(Outcome(failed(0, 'runtime', f'script: {name} must be at least 0, got {given}'), 0, None))
    first = await tools.client.run(chunk=SCRIPT_CHUNK,
                                   args=convert_args([object, function]) + [not raw, not raw and entry is None],
                                   timeout=timeout)
    found = first.envelope.get('value')
    if not first.ok or not isinstance(found, dict):
        return answer(first)
    code = bytes(found.get('code') or b'')
    owner = found.get('owner')
    head = {'function': f'{owner}:{found.get("name")}' if owner else found.get('name'), 'ref': found.get('fn'),
            'size': len(code)}
    if raw:
        return answer(_joined(first, first, {**head, 'code': code}))
    if not code:
        return answer(_joined(first, first, {**head, 'statements': [],
                                             'stopped': 'no bytecode (a native function)'}))
    wide = {24: True, 12: False}.get(found.get('vector_size'))
    unchecked = None
    whole = kismet.decode(code, 0, False, wide)
    sources: dict[int, list[int]] = {}   # a statement's offset -> the gotos, branches and pushes entering it
    for statement in whole.statements:
        if statement.op in (kismet.ex.Jump, kismet.ex.JumpIfNot, kismet.ex.PushExecutionFlow):
            sources.setdefault(statement.target, []).append(statement.offset)
    if entry is not None and entry < len(code):
        # A mid-statement offset would read operand bytes as opcodes: entry must start a statement of the whole script.
        starts = sorted(s.offset for s in whole.statements)
        if entry in starts:
            pass
        elif whole.stopped:
            unchecked = (f'entry +0x{entry:x} could not be checked as a statement start: the whole script stops '
                         f'early ({whole.stopped})')
        else:
            near = [f'+0x{at:x}' for at in ([max((at for at in starts if at < entry), default=None),
                                             min((at for at in starts if at > entry), default=None)]) if at is not None]
            return answer(Outcome(failed(0, 'runtime', f'script: entry +0x{entry:x} is not a statement start'
                                                       + (f'; nearest: {", ".join(near)}' if near else '')), 0, None))
    decoded = kismet.decode(code, entry or 0, entry is not None and to is None, wide)
    statements = [s for s in decoded.statements if to is None or s.offset < to]
    operands = kismet.Operands()
    for statement in statements:
        kismet.collect(statement, operands)
    objects, properties = sorted(operands.objects), sorted(operands.properties)
    names = sorted(index for index in operands.names if index > 0)
    second = await tools.client.run(chunk=SYMBOLS_CHUNK, args=[found.get('fn'), objects, properties, names],
                                    timeout=timeout)
    resolved = second.envelope.get('value')
    if not second.ok or not isinstance(resolved, dict):
        return answer(second)
    symbols, refs = _symbols(resolved, objects, properties, names)
    value = dict(head)
    wants = [part for part in match.lower().split('|') if part] if match else []

    def matches(*texts: str) -> bool:
        return not wants or any(want in text.lower() for want in wants for text in texts)
    rows, calls = [], {}
    for statement in statements:
        op, text = kismet.op_name(statement.op), kismet.render(statement, symbols)
        if not matches(text, op):
            continue
        row = {'offset': kismet.target(statement.offset), 'op': op, 'text': text}
        if statement.offset in sources:
            row['from'] = [kismet.target(at) for at in sources[statement.offset]]
        rows.append(row)
        _calls(statement, symbols, refs, calls)
    value['statements'] = rows
    if wants:
        value['matched'] = f'{len(rows)} of {len(statements)} statements'
    if decoded.stopped:
        value['stopped'] = decoded.stopped
    if calls:
        value['functions'] = list(calls.values())
    if found.get('others') is not None:
        events = []
        for other in found['others']:
            offsets = []
            for statement in kismet.decode(bytes(other.get('code') or b''), wide=wide).statements:
                kismet.entries(statement, found.get('address'), offsets)
            events += [(offset, other.get('name')) for offset in offsets]
        shown = [{'offset': kismet.target(offset), 'function': name}
                 for offset, name in sorted(events, key=lambda event: event[0]) if matches(str(name))]
        if shown or not wants:
            value['events'] = shown
    elif found.get('events_note'):
        value['note'] = found['events_note']
    if unchecked:
        value['note'] = f'{value["note"]}; {unchecked}' if value.get('note') else unchecked
    return answer(_joined(first, second, value))


async def export_labels(tools: Tools, file: str, *, module=None, kinds=('exec', 'vtable'),
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Export reflected labels (`exec`, `vtable`) for one module into a labels JSONL file."""
    started = time.monotonic()
    try:
        value = await export.export_labels(tools.client, file, module=module, kinds=kinds,
                                           timeout=export.DEFAULT_LABELS_TIMEOUT if timeout is None else timeout)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('export_labels', envelope, started, max_chars=max_chars)


async def export_layout(tools: Tools, file: str, types, *, closure: int | None = None,
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Export Unreal classes, structs, own fields and enums into a layout JSONL file."""
    started = time.monotonic()
    try:
        value = await export.export_layout(tools.client, file, types, closure=closure,
                                           timeout=export.DEFAULT_LAYOUT_TIMEOUT if timeout is None else timeout)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('export_layout', envelope, started, max_chars=max_chars)


async def sdk_dump(tools: Tools, *, timeout: float | None = None, functions: bool | None = None,
                   file: str | None = None, max_chars: int | None = None) -> Answer:
    """Walk every loaded class, struct and enum into this build's SDK file, merged with what it holds, or
    into `file`, written fresh."""
    started = time.monotonic()
    host = tools.names
    try:
        value = await export.dump_sdk(
            tools.client, timeout=export.DEFAULT_SDK_TIMEOUT if timeout is None else timeout,
            functions=export.SDK_FUNCTIONS if functions is None else functions,
            names=(lambda row: export.readable_row(host, row)) if host is not None else None, file=file or None)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    return tools.local_answer('sdk_dump', envelope, started, max_chars=max_chars)


async def assets_export(tools: Tools, classes, *, match: str | None = None, max: int | None = None,
                        timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Each live object of the classes to its own JSON file under <home>/assets/<build key>/ (assets.py): a
    summary back, never the data."""
    started = time.monotonic()
    try:
        value = await assets.export_assets(tools.client, classes, match=match, max=max or assets.MAX_OBJECTS,
                                           timeout=assets.DEFAULT_TIMEOUT if timeout is None else timeout,
                                           names=tools.names)
        envelope = {'ok': True, 'value': value}
    except CallFailed as error:
        envelope = failed(0, error.kind, error.message)
    except OSError as error:
        envelope = failed(0, 'runtime', f'assets_export: {error}')
    return tools.local_answer('assets_export', envelope, started, max_chars=max_chars)


async def game_thread(tools: Tools, action: str = 'state', *, force: bool = False, wait_ms: int = 2000,
                      timeout: float | None = None, max_chars: int | None = None) -> Answer:
    """Inspect, check, arm or disarm the Unreal Draw game-thread tick provider."""
    if action not in GAME_THREAD_ACTIONS:
        outcome = Outcome(failed(0, 'runtime',
                                 f'game_thread: action must be {", ".join(GAME_THREAD_ACTIONS)}, got {action!r}'),
                          0, None)
        return tools.answer('game_thread', outcome, session=None, kept=False, max_chars=max_chars)
    mutating = action in ('arm', 'off')
    outcome = await tools.client.run(chunk=GAME_THREAD_CHUNK, args=[action, bool(force), int(wait_ms)],
                                     mutating=mutating, timeout=timeout)
    options = replace(tools.options, address_keys=tools.options.address_keys | GAME_THREAD_ADDR_KEYS)
    return tools.answer('game_thread', outcome, session=None, kept=False, max_chars=max_chars, options=options)


def _symbols(resolved: dict, objects: list, properties: list, names: list):
    """The second chunk's answers (arrays in the order asked, false where unresolved) as kismet
    Symbols, and the objects' refs by address."""
    symbols, refs = kismet.Symbols(), {}
    for address, row in zip(objects, resolved.get('objects') or []):
        if isinstance(row, dict):
            symbols.objects[address] = kismet.Object(str(row.get('name', '')), str(row.get('owner') or ''))
            refs[address] = row.get('ref')
    for address, row in zip(properties, resolved.get('properties') or []):
        if isinstance(row, dict) and row.get('name'):
            symbols.properties[address] = kismet.Property(str(row['name']), str(row.get('type') or ''))
    for index, text in zip(names, resolved.get('names') or []):
        if isinstance(text, str):
            symbols.names[index] = text
    return symbols, refs


def _calls(e: kismet.Expr, symbols: kismet.Symbols, refs: dict, out: dict):
    """The functions a statement calls, in order of first use: {name (Owner:Name), ref}."""
    if e.op in CALLS and e.pointer in refs and e.pointer not in out:
        found = symbols.objects[e.pointer]
        out[e.pointer] = {'name': f'{found.owner}:{found.name}' if found.owner else found.name, 'ref': refs[e.pointer]}
    for child in e.children:
        _calls(child, symbols, refs, out)


def _joined(first: Outcome, last: Outcome, value) -> Outcome:
    """One outcome for a verb of two chunk calls: the last envelope carrying `value`, the ticks,
    bytes and time of both."""
    envelope = {**last.envelope, 'value': value}
    joined = Outcome(envelope, last.request_id, last.generation, bytes=last.bytes, duration_ms=last.duration_ms,
                     sources=last.sources, chunk=last.chunk, notices=list(last.notices))
    if first is not last:
        if first.envelope.get('first_tick') is not None:
            envelope['first_tick'] = first.envelope['first_tick']
        envelope['truncated'] = bool(first.envelope.get('truncated') or last.envelope.get('truncated'))
        joined.bytes += first.bytes
        joined.duration_ms += first.duration_ms
        joined.notices = list(first.notices) + [n for n in last.notices if n not in first.notices]
    return joined
