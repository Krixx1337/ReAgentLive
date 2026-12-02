"""The verbs every frontend serves (MCP tools, CLI commands): a chunk call,
`describe` and `status`, over one client, the result budget and the Python log.

    tools = Tools(Client(prefix, pid), CallLog(client='mcp'))
    answer = await tools.lua('lua_read', chunk='return mem.modules()[1]')
    answer.text, answer.ok

The typed reads (`find`, `get`, `each`, `read`, `peek`) are thin wrappers over the shipped
library's `unreal.*` functions (lua/lib/ue/), which every call carries; `script`
reads a Blueprint function's bytecode in one chunk, decodes it here (ue/kismet.py) and
names its operands in a second. The code verbs (`code`: disasm, xrefs and the rest)
run in the code helper on image snapshots (reagentlive.code). A host's own verbs come from its `--project`
folder (verbs/project.py), each a project Lua file run like lua_read. Tick mods (`mod_start`, `mod_stop`,
`mod_list`) run in this process (verbs/mods.py).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, replace

from .. import ida_workspace as ida_workspace_module
from .. import identity, scripts
from ..budget import DEFAULT_MAX_CHARS, DEFAULT_OPTIONS, Options, render
from ..client.client import Client, Outcome, convert_args, failed
from ..client.connection import CallFailed
from ..client.status import StatusError, tick_count_ms
from ..code import CodeTools
from ..log import CallLog
from ..ue import assets as assets_module
from ..ue import export as export_module
from ..ue import kismet
from .mods import Mods

DESCRIBE_CHUNK = 'local filter, options = ...\nreturn rl.describe(filter, options)'
MODULES_CHUNK = "return rl.describe('?').modules"   # no op name holds '?': the modules alone
STATUS_TIMEOUT = 3.0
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
# order: the function, its class chain, the called functions and the types the named properties hold.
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
CALLS = frozenset({kismet.ex.FinalFunction, kismet.ex.LocalFinalFunction, kismet.ex.CallMath,
                   kismet.ex.CallMulticastDelegate})
RATE_SAMPLE = 0.25


@dataclass
class Answer:
    text: str
    ok: bool
    record: dict | None = None


class Tools:
    def __init__(self, client: Client, log: CallLog | None = None, *, max_chars: int = DEFAULT_MAX_CHARS,
                 options: Options = DEFAULT_OPTIONS):
        self.client, self.log = client, log or CallLog(path='')
        self.max_chars, self.options = max_chars, options
        self.code = CodeTools(client, self.log, max_chars=max_chars, options=options)
        self.mods = Mods(client)
        self.loaded: identity.Loaded | None = None   # the Python this process loaded (status's `code`)
        self.reload = 'off'                          # 'auto' under the reloading front (mcp/front.py)
        self.names = None                            # the host's names (names.HostNames), when on

    def use_names(self, host):
        """Turns the host's names on (a names.HostNames) or off (None): the prelude every call carries (and the
        map it loads into the agent), display names in results and error messages, the SDK file's readable names
        and the code tools' labels."""
        self.names = host
        self.client.prelude = host.prelude if host is not None else None
        self.code.labels = host.labels if host is not None else []

    def code_report(self) -> dict | None:
        """Which code runs: version, hashes of the loaded Python and of the Lua library the next call sends, and
        whether the Python on disk differs (stale) with what happens about it."""
        if self.loaded is None:
            return None
        out = self.loaded.report()
        out['reload'] = self.reload
        if out['stale']:
            if self.reload == 'off':
                out['note'] = 'restart the MCP server to load the changed Python (it runs with --no-reload)'
            elif self.mods.running():
                out['note'] = ('the reload waits while tick mods run: mod_stop them, or call reload (it stops '
                               'them, on_stop runs)')
            else:
                out['note'] = 'reloads once no call runs (or call reload)'
        front = os.environ.get('REAGENTLIVE_FRONT')
        if self.reload == 'auto' and front and front != identity.digest(identity.snapshot(
                [identity.PACKAGE / name for name in identity.FRONT_FILES])):
            out['front_stale'] = True
            out['front_note'] = "the server's front process changed: restart the MCP client to load it"
        return out

    def worker_state(self) -> Answer:
        """The front's `__state`: running mods (a reload waits for them) and the code identity."""
        return self._json({'mods_running': len(self.mods.running()), 'code': self.code_report()})

    def _answer(self, tool: str, outcome: Outcome, *, session: str | None, kept: bool, max_chars: int | None,
                options: Options | None = None, rename: bool = False, **extra) -> Answer:
        names = None
        if rename and self.names is not None and outcome.envelope.get('value') is not None:
            outcome.envelope['value'], names = self.names.rename(outcome.envelope['value'])
        error = outcome.envelope.get('error')
        if self.names is not None and isinstance(error, dict) and isinstance(error.get('message'), str):
            error['message'], _ = self.names.rename_text(error['message'])
        rendered = render(outcome.envelope, max_chars=self.max_chars if max_chars is None else max_chars,
                          session=session if kept else None, options=self.options if options is None else options,
                          notices=outcome.notices, names=names)
        record = self.log.record(tool, outcome, rendered, session=session, target=self._target(), **extra)
        return Answer(rendered.text, rendered.ok, record)

    def _target(self):
        return self.client.view.pid if self.client.view is not None else self.client.pid

    async def lua(self, tool: str, *, chunk: str | None = None, file=None, args=None, session: str | None = None,
                  close: bool = False, mutating: bool = False, timeout: float | None = None,
                  max_chars: int | None = None, deadline_us: int = 0, max_rows: int = 0, max_bytes: int = 0) -> Answer:
        outcome = await self.client.run(chunk=chunk, file=file, args=convert_args(list(args or [])),
                                        session=session, close=close,
                                        mutating=mutating, timeout=timeout, deadline_us=deadline_us,
                                        max_rows=max_rows, max_bytes=max_bytes)
        return self._answer(tool, outcome, session=session or None, kept=bool(session) and not close,
                            max_chars=max_chars, rename=True)

    async def host_verb(self, verb, paths: list[str], arguments: dict, *, session: str | None = None,
                        timeout: float | None = None, max_chars: int | None = None,
                        deadline_us: int | None = None) -> Answer:
        """A project's verb (verbs/project.py HostVerb): its files with its mapped args, logged under its name,
        under the verb's deadline unless the call gives one."""
        args = verb.args(arguments) if verb.args else []
        outcome = await self.client.run(file=list(paths), args=convert_args(list(args)), session=session,
                                        mutating=verb.mutating, timeout=timeout,
                                        deadline_us=deadline_us or verb.deadline_us)
        return self._answer(verb.name, outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                            rename=True)

    async def typed(self, tool: str, chunk: str, args: list, *, session: str | None = None,
                    timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """One typed read: a fixed chunk over the library."""
        outcome = await self.client.run(chunk=chunk, args=convert_args(args), session=session, timeout=timeout)
        return self._answer(tool, outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                            rename=True)

    async def find(self, *, name: str | None = None, cls: str | None = None, outer=None, exact: bool = False,
                   live: bool = False, max: int | None = None, **call) -> Answer:
        """Objects by name text and/or class (or a parent class): rows {ref, name, class, outer}."""
        options = {key: value for key, value in (('name', name), ('class', cls), ('outer', outer),
                                                 ('exact', exact or None), ('live', live or None), ('max', max))
                   if value is not None}
        return await self.typed('find', FIND_CHUNK, [options], **call)

    async def get(self, object, paths=None, *, elements: int | None = None, nonzero: bool = False,
                  **call) -> Answer:
        """An object's fields, one path's value ('A.B', 'Items[2].Count'), or a table of paths' values."""
        options = {key: value for key, value in (('elements', elements), ('nonzero', nonzero or None))
                   if value is not None}
        return await self.typed('get', GET_CHUNK, [object, paths, options], **call)

    async def each(self, *, cls: str, fields: list | None = None, outer=None, live: bool = True,
                   max: int | None = None, **call) -> Answer:
        """One row per live instance of a class (or a subclass) with the chosen fields' values."""
        options = {key: value for key, value in (('class', cls), ('fields', fields), ('outer', outer),
                                                 ('live', live), ('max', max)) if value is not None}
        return await self.typed('each', EACH_CHUNK, [options], **call)

    async def read(self, target, n: int | None = None, *, offset: int = 0, layout: str | None = None,
                   **call) -> Answer:
        """Raw bytes at an address, or of an object (a ref, its text or a name) at offset, its ref checked: n
        (64) bytes, or a typed layout ('u8 phase, pad 3, f32 duration') decoded into named values."""
        return await self.typed('read', READ_CHUNK, [target, offset, n, layout], **call)

    async def peek(self, target, n: int | None = None, *, offset: int = 0, owner: bool = False,
                   regions: bool = True, session: str | None = None, timeout: float | None = None,
                   max_chars: int | None = None) -> Answer:
        """What n (8) qwords at an address (or an object's, at offset) hold, a row each: object, module (with
        `label` where the host's checked labels name the value; `address_label` the qword's own address), heap,
        value (with name_hint) or unreadable."""
        outcome = await self.client.run(chunk=PEEK_CHUNK, args=convert_args([target, offset, n, bool(owner),
                                                                              bool(regions)]),
                                        session=session, timeout=timeout)
        value = outcome.envelope.get('value')
        if outcome.ok and isinstance(value, dict) and self.code.labels and isinstance(value.get('rows'), list):
            rows = [row for row in value['rows'] if isinstance(row, dict)]
            wanted = {row.get('address') for row in rows} | {row.get('ptr') for row in rows if row.get('kind') == 'module'}
            try:
                known = await self.code.label_names(wanted, outcome.notices)
            except CallFailed as error:
                known = {}
                outcome.notices.append(f'labels: {error.message}; no names')
            for row in rows:
                if row.get('kind') == 'module' and row.get('ptr') in known:
                    row['label'] = known[row['ptr']]
                if row.get('address') in known:
                    row['address_label'] = known[row['address']]
        return self._answer('peek', outcome, session=session or None, kept=bool(session), max_chars=max_chars,
                            rename=True)

    async def native_member(self, object, offset: int, type: str, name: str, **call) -> Answer:
        """Appends a native member (a name for state reflection does not list) to the host's native members file,
        after checking it on the object's class chain: no overlap with a reflected field, inside the class."""
        native = self.names.native if self.names is not None else None
        if native is None:
            return self._refused('native_member', CallFailed('unavailable', 'native_member: the host config names no '
                                                                            'native members file (names.native)'))
        outcome = await self.client.run(chunk=NATIVE_MEMBER_CHUNK, args=convert_args([object, offset,
                                                                                     f'{type} {name}']),
                                        session=call.get('session'), timeout=call.get('timeout'))
        placed = outcome.envelope.get('value')
        if outcome.ok and isinstance(placed, dict):
            try:
                line = native.append(str(placed['owner']), int(placed['offset']), str(placed['type']),
                                     str(placed['name']), int(placed['timestamp']))
            except (OSError, KeyError, ValueError) as error:
                return self._refused('native_member', CallFailed('runtime', f'native_member: {error}'))
            outcome.envelope['value'] = {'line': line, 'file': native.path, 'owner': placed['owner']}
        return self._answer('native_member', outcome, session=None, kept=False, max_chars=call.get('max_chars'),
                            rename=True)

    async def script(self, object, function: str | None = None, *, raw: bool = False, entry: int | None = None,
                     to: int | None = None, match: str | None = None, session: str | None = None,
                     timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """A Blueprint function's bytecode as statements: {function, ref, size, statements [{offset, op, text}],
        stopped?, events?, functions?, matched?}. object is the function (a ref, its text, an address or a name),
        or an object or class with `function` its name (Owner:Name picks one). raw: the bytes, undecoded. entry:
        one event, the statements reachable from that offset (gotos, branches and pushes followed); to: statements
        before it (with entry: from entry to there, in order). An uber graph read whole lists its events. match:
        statements whose text or op contains it, any case; matched says how many of how many."""
        def answer(outcome):
            return self._answer('script', outcome, session=session or None, kept=bool(session), max_chars=max_chars)

        for name, given in (('entry', entry), ('to', to)):
            if given is not None and given < 0:
                return answer(Outcome(failed(0, 'runtime', f'script: {name} must be at least 0, got {given}'), 0, None))
        first = await self.client.run(chunk=SCRIPT_CHUNK,
                                      args=convert_args([object, function]) + [not raw, not raw and entry is None],
                                      session=session, timeout=timeout)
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
        decoded = kismet.decode(code, entry or 0, entry is not None and to is None, wide)
        statements = [s for s in decoded.statements if to is None or s.offset < to]
        operands = kismet.Operands()
        for statement in statements:
            kismet.collect(statement, operands)
        objects, properties = sorted(operands.objects), sorted(operands.properties)
        names = sorted(index for index in operands.names if index > 0)
        second = await self.client.run(chunk=SYMBOLS_CHUNK, args=[found.get('fn'), objects, properties, names],
                                       session=session, timeout=timeout)
        resolved = second.envelope.get('value')
        if not second.ok or not isinstance(resolved, dict):
            return answer(second)
        symbols, refs = _symbols(resolved, objects, properties, names)
        value = dict(head)
        want = match.lower() if match else None
        rows, calls = [], {}
        for statement in statements:
            op, text = kismet.op_name(statement.op), kismet.render(statement, symbols)
            if want and want not in text.lower() and want not in op.lower():
                continue
            rows.append({'offset': kismet.target(statement.offset), 'op': op, 'text': text})
            _calls(statement, symbols, refs, calls)
        value['statements'] = rows
        if want:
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
            value['events'] = [{'offset': kismet.target(offset), 'function': name}
                               for offset, name in sorted(events, key=lambda event: event[0])]
        elif found.get('events_note'):
            value['note'] = found['events_note']
        return answer(_joined(first, second, value))

    async def code_verb(self, verb: str, args: dict | None = None, *, live=None, timeout: float | None = None,
                        max_chars: int | None = None):
        """One code verb (by its code-helper name: disasm, xrefs, touches, disp-scan, vcalls, sig-check, sig-bytes,
        labels-sign, labels-port, labels-check) with its args, on the helper; `live` ranges are read from the target."""
        return await self.code.call(verb, args, live=live, timeout=timeout, max_chars=max_chars)

    async def export_labels(self, file: str, *, module=None, kinds=('exec', 'vtable'),
                            timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Export reflected labels (`exec`, `vtable`) for one module into a labels JSONL file."""
        started = time.monotonic()
        try:
            value = await export_module.export_labels(
                self.client, file, module=module, kinds=kinds,
                timeout=export_module.DEFAULT_LABELS_TIMEOUT if timeout is None else timeout)
            envelope = {'ok': True, 'value': value}
        except CallFailed as error:
            envelope = failed(0, error.kind, error.message)
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1))
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self._answer('export_labels', outcome, session=None, kept=False, max_chars=max_chars, options=plain)

    async def export_layout(self, file: str, types, *, closure: int | None = None,
                            timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Export Unreal classes, structs, own fields and enums into a layout JSONL file."""
        started = time.monotonic()
        try:
            value = await export_module.export_layout(
                self.client, file, types, closure=closure,
                timeout=export_module.DEFAULT_LAYOUT_TIMEOUT if timeout is None else timeout)
            envelope = {'ok': True, 'value': value}
        except CallFailed as error:
            envelope = failed(0, error.kind, error.message)
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1))
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self._answer('export_layout', outcome, session=None, kept=False, max_chars=max_chars, options=plain)

    async def sdk_dump(self, *, timeout: float | None = None, functions: bool | None = None,
                       file: str | None = None, max_chars: int | None = None) -> Answer:
        """Walk every loaded class, struct and enum into this build's SDK file, merged with what it holds, or
        into `file`, written fresh."""
        started = time.monotonic()
        try:
            value = await export_module.dump_sdk(
                self.client, timeout=export_module.DEFAULT_SDK_TIMEOUT if timeout is None else timeout,
                functions=export_module.SDK_FUNCTIONS if functions is None else functions,
                names=self.names.sdk_row if self.names is not None else None, file=file or None)
            envelope = {'ok': True, 'value': value}
        except CallFailed as error:
            envelope = failed(0, error.kind, error.message)
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1))
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self._answer('sdk_dump', outcome, session=None, kept=False, max_chars=max_chars, options=plain)

    async def assets_export(self, classes, *, match: str | None = None, max: int | None = None,
                            timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Each live object of the classes to its own JSON file under <home>/assets/<build key>/ (ue/assets.py): a
        summary back, never the data."""
        started = time.monotonic()
        try:
            value = await assets_module.export_assets(
                self.client, classes, match=match, max=max or assets_module.MAX_OBJECTS,
                timeout=assets_module.DEFAULT_TIMEOUT if timeout is None else timeout, names=self.names)
            envelope = {'ok': True, 'value': value}
        except CallFailed as error:
            envelope = failed(0, error.kind, error.message)
        except OSError as error:
            envelope = failed(0, 'runtime', f'assets_export: {error}')
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1))
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self._answer('assets_export', outcome, session=None, kept=False, max_chars=max_chars, options=plain)

    async def ida_workspace(self, *, mode: str = 'shared', seed: bool | None = None, addr=None,
                            save: str | None = None, module: str | None = None,
                            max_chars: int | None = None) -> Answer:
        """The IDA database to open for the target's build (ida_workspace.py): the build's shared one, made and
        pre-seeded on first use, or a fresh private one."""
        started = time.monotonic()
        notices: list[str] = []
        try:
            value = await ida_workspace_module.prepare(self, mode=mode, seed=seed, addr=addr, save=save,
                                                       module=module)
            notices = value.pop('notices', [])
            envelope = {'ok': True, 'value': value}
        except ValueError as error:
            envelope = failed(0, 'runtime', f'ida_workspace: {error}')
        except OSError as error:
            envelope = failed(0, 'file', f'ida_workspace: {error}')
        outcome = Outcome(envelope, 0, self.client.connection.generation if self.client.connection else None,
                          duration_ms=round((time.monotonic() - started) * 1000, 1), notices=notices)
        plain = replace(self.options, address_keys=frozenset(), address_suffixes=(),
                        address_list_keys=frozenset())
        return self._answer('ida_workspace', outcome, session=None, kept=False, max_chars=max_chars, options=plain)

    async def close(self):
        """Ends the mods' loops (no on_stop) and the code helper, if one started."""
        await self.mods.close()
        await self.code.close()

    def _json(self, value, ok: bool = True) -> Answer:
        return Answer(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=repr), ok)

    def _refused(self, tool: str, error: CallFailed) -> Answer:
        return self._answer(tool, Outcome(failed(0, error.kind, error.message), 0, None), session=None, kept=False,
                            max_chars=None)

    async def mod_start(self, name: str, *, chunk: str | None = None, file=None) -> Answer:
        """Starts a tick mod (verbs/mods.py) and answers after its first lap: its row, or the error that stopped it."""
        try:
            started = await self.mods.start(name, chunk=chunk, file=file)
        except CallFailed as error:
            return self._refused('mod_start', error)
        if isinstance(started, Outcome):
            return self._answer('mod_start', started, session=None, kept=False, max_chars=None)
        return self._json(started)

    async def mod_stop(self, name: str) -> Answer:
        """Stops a mod (cancel its loop, on_stop, close its session), or forgets an off one: its last row."""
        try:
            row, clean = await self.mods.stop(name)
        except CallFailed as error:
            return self._refused('mod_stop', error)
        return self._json(row, clean)

    def mod_list(self) -> Answer:
        """Every mod this process runs or turned off: state, ticks run and skipped, strikes, last error, uptime."""
        return self._json({'mods': self.mods.list()})

    async def game_thread(self, action: str = 'state', *, force: bool = False, wait_ms: int = 2000,
                          timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Inspect, check, arm or disarm the Unreal Draw game-thread tick provider."""
        if action not in GAME_THREAD_ACTIONS:
            outcome = Outcome(failed(0, 'runtime',
                                     f'game_thread: action must be {", ".join(GAME_THREAD_ACTIONS)}, got {action!r}'),
                              0, None)
            return self._answer('game_thread', outcome, session=None, kept=False, max_chars=max_chars)
        mutating = action in ('arm', 'off')
        outcome = await self.client.run(chunk=GAME_THREAD_CHUNK, args=[action, bool(force), int(wait_ms)],
                                        mutating=mutating, timeout=timeout)
        options = replace(self.options, address_keys=self.options.address_keys | GAME_THREAD_ADDR_KEYS)
        return self._answer('game_thread', outcome, session=None, kept=False, max_chars=max_chars, options=options)

    async def describe(self, filter: str | None = None, *, examples: bool = False, session: str | None = None,
                       timeout: float | None = None, max_chars: int | None = None) -> Answer:
        """Ops (and modules) matching `filter`, the library functions whose name holds it (from their files'
        headers) and the scripts whose path or purpose holds it (`reagentlive.scripts`); with a session, that
        session's globals too."""
        options = {'examples': bool(examples), 'globals': bool(session)}
        outcome = await self.client.run(chunk=DESCRIBE_CHUNK, args=[filter or '', options], session=session,
                                        keep_last=True, timeout=timeout)
        value = outcome.envelope.get('value') if outcome.ok else None
        if isinstance(value, dict):
            functions = scripts.library(filter or '')
            if functions:
                value['library'] = functions
            found = scripts.index(filter or '')
            if found:
                value['scripts'] = found
        return self._answer('describe', outcome, session=session or None, kept=False, max_chars=max_chars)

    async def status(self) -> Answer:
        """The agent's state from its status section, the modules from a short call, and this client's sessions."""
        try:
            view = self.client._status()
            header = view.header()
        except (CallFailed, StatusError) as error:
            text = error.message if isinstance(error, CallFailed) else str(error)
            outcome = Outcome(failed(0, 'agent', text), 0, None)
            answer = self._answer('status', outcome, session=None, kept=False, max_chars=0)
            code = self.code_report()
            if code is not None:
                document = json.loads(answer.text)
                document['code'] = code
                answer.text = json.dumps(document, ensure_ascii=False, separators=(',', ':'))
            return answer
        first, started = view.tick(), time.monotonic()
        report = {'pid': view.pid, 'section': view.name}
        if header is None:
            report['agent'] = 'none live (starting, or a takeover is writing the section)'
        else:
            report.update(build=header.build, generation=header.generation, agent_id=header.agent_id,
                          protocol_major=header.protocol_major, registry_hash=f'0x{header.registry_hash:016x}',
                          endpoint=header.endpoint)
            if header.forced:
                report['forced'] = 'started without the old agent stopping: a module may report a conflict'
        modules = None
        if header is not None:
            outcome = await self.client.run(chunk=MODULES_CHUNK, timeout=STATUS_TIMEOUT)
            modules = outcome.envelope.get('value') if outcome.ok else {
                'error': (outcome.envelope.get('error') or {}).get('message')}
        wait = RATE_SAMPLE - (time.monotonic() - started)
        if wait > 0:
            await asyncio.sleep(wait)
        ticks, now_ms = view.ticks(), tick_count_ms()
        report.update(
            tick=ticks.tick, last_tick=ticks.kind,
            last_tick_age_ms=now_ms - ticks.last_tick_ms if ticks.last_tick_ms else None,
            last_engine_tick_age_ms=now_ms - ticks.last_engine_tick_ms if ticks.last_engine_tick_ms else None,
            ticks_per_second=round((ticks.tick - first) / max(time.monotonic() - started, 1e-3), 1))
        if ticks.stop_request:
            report['stop_request'] = ticks.stop_request
        if modules is not None:
            report['modules'] = modules
        connection = self.client.connection
        report['connected'] = bool(connection and connection.alive)
        report['sessions'] = sorted(self.client.sessions)
        report['code'] = self.code_report()
        if self.names is not None:
            report['names'] = self.names.status()
        report = {key: value for key, value in report.items() if value is not None}
        text = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=repr)
        return Answer(text, True)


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
