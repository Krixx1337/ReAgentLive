-- proxies.lua: typed proxies for the ue library (unreal.*).
-- unreal.obj(x [, how]): a proxy of x (as unreal.ref takes; nil raises with
--   how): p.Field reads a field, p:Fn{Name = v} calls with every input; the
--   read or call itself on one tick; a miss raises with the closest names.
--
-- unreal.obj(unreal.pawn()) with no pawn raises naming the step that failed.
-- A proxy's read or call runs whole on one tick (it never yields; its time
-- inside the engine is not the chunk's Lua time). Before it (not part of it), a type or function list met for the
-- first time and a call's name or object-name inputs are looked up, and
-- those walks may yield (kept for the session after). A gone object raises
-- stale_ref. The proxy is the same table while one is held.
-- Values: object fields as proxies (false for none); structs as frozen
-- copies (assigning raises: unreal.set the whole struct under lua_write);
-- arrays, sets and maps in unreal.get's shape, frozen ({count, rows}, not a
-- list: # and a[1] raise, naming .count and .rows), object elements as
-- proxies; the rest as unreal.get decodes it, frozen. A copy raises on a
-- member it lacks, but next, from, truncated, address, error and a soft
-- reference's object (none loaded) and mismatch read nil.
-- p:Fn{Name = value} (p.Fn{...} too): every input by name, none left out (a
-- world context is never filled in: pass the world); returns the return
-- value, then {Name = value} of the outputs and in-out inputs when Fn has
-- any (and _left as unreal.call gives it). A native pure or const function
-- runs as call_pure; any other needs lua_write. On a class (unreal.statics
-- gives one) Fn is a static function, run on the default object.
-- p.Field = v raises: write with unreal.set. unreal.ref(p) gives its ref
-- for ue.* primitives; tostring(p) is the ref's text; pairs(p) reads every
-- field; a proxy in a result encodes as its ref (a map key: the ref's text).
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, rl = ue, rl
local type, ipairs, next, error, pcall, tostring, select, setmetatable, getmetatable, rawequal, rawlen =
  type, ipairs, next, error, pcall, tostring, select, setmetatable, getmetatable, rawequal, rawlen
local sformat, slower, smatch, sunpack, sbyte = string.format, string.lower, string.match, string.unpack, string.byte
local tconcat = table.concat

local Native, Pure, Const = 0x400, 0x10000000, 0x40000000
local ReturnParm = 0x400
local TypeCacheMax = 256

local Objects = {
  ObjectProperty = true, ObjectPtrProperty = true, ClassProperty = true, ClassPtrProperty = true,
  WeakObjectProperty = true, LazyObjectProperty = true, InterfaceProperty = true,
}
local Softs = {SoftObjectProperty = true, SoftClassProperty = true}

-- Errors. An op's error goes on as it is, so its kind (stale_ref, fault,
-- unavailable) survives; the library's own lose their positions and name
-- the caller's line (level 3: raise, the metamethod, the caller).
local function bare(text)
  for _ = 1, 8 do
    local rest = smatch(text, '^[^\n:]*:%d+: (.*)$')
    if not rest then break end
    text = rest
  end
  return text
end

local function raise(err)
  if type(err) ~= 'string' then error(err, 0) end
  local text = bare(err)
  if smatch(text, '^ue[%.:]') or smatch(text, '^mem%.') or smatch(text, '^rl%.') then error(err, 0) end
  error(text, 3)
end

-- Frozen copies: an empty table whose metatable keeps the data (__encode,
-- so a result holds the data). A text key a copy lacks raises (closest
-- first), except the optional keys of unreal.get's shapes, which read nil;
-- every copy raises on assignment; # and a[i] on an array, set or map copy raise
-- (it is {count, rows}, not a list).
local Optional = {next = true, from = true, truncated = true, rows_error = true, container_error = true, address = true,
                  error = true, object = true, mismatch = true}

local function is_wrapped(v)
  local meta = getmetatable(v)
  return meta ~= nil and (meta.__proxy or meta.__frozen) ~= nil
end

-- An array, set or map copy is {count, rows}, not a list: # and a[1] would
-- read 0 and nil, so they raise and name the members.
local function container_error(info, data)
  local rows = data.rows and #data.rows or 0
  return sformat('unreal.obj: %s is %s %s copy {count, rows}, not a list: count is %s and rows holds the first %d '
                 .. "of them; use .count, and for every element unreal.array_bytes(x, '%s') (an array's raw bytes "
                 .. "at once) or unreal.entries(x, '%s', first, n) (decoded, 256 a page)",
                 info.path, info.container == 'array' and 'an' or 'a', info.container, tostring(data.count), rows,
                 info.path, info.path)
end

local function frozen_index(self, key)
  local meta = getmetatable(self)
  local data = meta.__encode
  local v = data[key]
  local info = meta.__frozen
  if v ~= nil then return v end
  if type(key) ~= 'string' then
    if info.container and type(key) == 'number' then error(container_error(info, data), 2) end
    return v
  end
  if not info.struct and Optional[key] then return nil end
  local want, names = slower(key), {}
  for name, value in next, data do
    if type(name) == 'string' then
      if slower(name) == want then return value end
      names[#names + 1] = name
    end
  end
  if P.names_map then   -- a display name: the raw key it stands for
    local raw = U.raw(key)
    if raw ~= key and data[raw] ~= nil then return data[raw] end
  end
  if info.struct then   -- a blueprint member's short name
    local hit = P.short_pick(names, key)
    if hit then return data[hit] end
  end
  error(sformat('unreal.obj: %s (%s) has no member %s%s (members: %s)', info.path,
                info.struct and ('a ' .. info.struct .. ' struct') or 'a frozen copy', key, check.hint(key, names),
                #names > 0 and tconcat(names, ', ') or 'none'), 2)
end

local function frozen_newindex(self, key)
  local info = getmetatable(self).__frozen
  if info.struct then
    error(sformat("unreal.obj: %s is a frozen copy of a %s struct: setting %s changes nothing in the game; assign the "
                  .. "whole struct with unreal.set(obj, '%s', {...}) under lua_write", info.path, info.struct,
                  tostring(key), info.path), 2)
  end
  error(sformat('unreal.obj: %s is a frozen copy of a read value: setting %s changes nothing in the game; write '
                .. 'with unreal.set under lua_write', info.path, tostring(key)), 2)
end

local function frozen_pairs(self) return next, getmetatable(self).__encode, nil end
local function frozen_len(self)
  local meta = getmetatable(self)
  if meta.__frozen.container then error(container_error(meta.__frozen, meta.__encode), 2) end
  return rawlen(meta.__encode)
end

-- data: a plain table (a decoded value), frozen in place with every plain table in it;
-- info: {path, struct?} for messages.
local proxy  -- below

local function freeze(data, info)
  for k, v in next, data do
    if type(v) == 'table' and not is_wrapped(v) then
      if v.lean and v.ref ~= nil then
        data[k] = proxy(v.ref, v.lean)   -- an object a proxy's read met: a proxy (values.lua, ctx.lean)
      else
        data[k] = freeze(v, {path = info.path .. '.' .. tostring(k)})
      end
    end
  end
  return setmetatable({}, {__index = frozen_index, __newindex = frozen_newindex, __pairs = frozen_pairs,
                           __len = frozen_len, __encode = data, __frozen = info})
end

-- Per class or struct: its own fields by name and any case, its parent's
-- entry (super: one chain shared by every type deriving from it, so a
-- class costs its own fields only, its engine bases once for all), and (on
-- first use) its functions; kept per session in two generations of
-- TypeCacheMax types: a full one becomes the old one, and a type used from
-- the old one moves back, so the types in use stay. Built outside P.atomic
-- (the type chain breathes), so a cold type may yield, but never inside a
-- read.
local types, old_types, typed = {}, {}, 0
local function type_of(t, depth)
  local key = tostring(t)
  local hit = types[key]
  if hit then return hit end
  hit = old_types[key]
  if not hit then
    local s = (depth or 0) < 64 and ue.super(t) or nil
    local super = s and type_of(s, (depth or 0) + 1) or nil
    local owner = ue.info(t).name
    local fields, lower, own = {}, {}, {}
    for _, p in ipairs(ue.props(t)) do
      p.owner = owner
      if fields[p.name] == nil then
        fields[p.name] = p
        own[#own + 1] = p
        local l = slower(p.name)
        if lower[l] == nil then lower[l] = p end
      end
    end
    P.breathe()
    hit = {ref = t, name = owner, fields = fields, lower = lower, own = own, super = super}
  end
  if typed >= TypeCacheMax then types, old_types, typed = {}, types, 0 end
  types[key], typed = hit, typed + 1
  return hit
end

-- A field of the type's chain by its exact name, or (lower) by its lower-case
-- name; the most derived first.
local function chain_field(entry, key, lower)
  local which = lower and 'lower' or 'fields'
  while entry do
    local p = entry[which][key]
    if p then return p end
    entry = entry.super
  end
end

-- Every field of the type's chain, the most derived first, a name once (made
-- on demand: a short or display name, a miss's hints, pairs, a struct's
-- warm-up; kept on the type's entry, never changed after).
local function list_of(entry)
  if entry.list then return entry.list end
  local out, seen, at = {}, {}, entry
  while at do
    for _, p in ipairs(at.own) do
      if not seen[p.name] then
        seen[p.name] = true
        out[#out + 1] = p
      end
    end
    at = at.super
  end
  entry.list = out
  return out
end

-- A failed list (a fault, say) raises and is not kept: the next use reads again.
local function functions_of(entry)
  if entry.fns then return entry.fns end
  local fns = {by = {}, lower = {}, names = {}}
  for _, f in ipairs(U.functions(entry.ref)) do
    if fns.by[f.name] == nil then
      fns.by[f.name] = f
      fns.names[#fns.names + 1] = f.name
      local l = slower(f.name)
      if fns.lower[l] == nil then fns.lower[l] = f end
    end
  end
  entry.fns = fns
  return fns
end

local function field_of(entry, key)
  return chain_field(entry, key) or chain_field(entry, slower(key), true) or P.find_field(list_of(entry), key)
end

-- Builds the types a value of p decodes into (structs, in containers too)
-- and a soft reference's path layout before P.atomic, so the read finds
-- them cached.
local function warm(p, depth)
  if not p or depth > 8 then return end
  if Softs[p.type] then P.soft_layout() end
  if p.type == 'StructProperty' and p.struct then
    local entry = type_of(p.struct)
    -- entry.warm: the shallowest depth it was warmed from (set first, so a
    -- struct holding itself stops); one first met deeper had members cut off
    -- at the cap, so a shallower read warms it again.
    if not entry.warm or entry.warm > depth then
      entry.warm = depth
      for _, m in ipairs(list_of(entry)) do warm(m, depth + 1) end
    end
  end
  warm(p.inner, depth + 1)
  warm(p.value, depth + 1)
end

-- A decoded value as a proxy's read gives it: p the property it was read
-- through (nil: unknown, frozen as it is), path for messages.
local convert
local function rows_of(rows, prop, path)
  local out = {}
  for i, v in ipairs(rows) do out[i] = convert(prop, v, path .. '[' .. (i - 1) .. ']') end
  return out
end

convert = function(p, v, path)
  if type(v) ~= 'table' or is_wrapped(v) then return v end
  if not p then return freeze(v, {path = path}) end
  local t = p.type
  if (p.dim or 1) > 1 then
    local one = setmetatable({dim = 1}, {__index = p})
    return freeze(rows_of(v, one, path), {path = path})
  end
  if Objects[t] then
    if v.ref ~= nil and v.lean then return proxy(v.ref, v.lean) end
    if v.ref ~= nil and v.name ~= nil then return proxy(v.ref) end
    return freeze(v, {path = path})  -- an address no object holds, or a weak pointer that is gone
  end
  if Softs[t] then
    local out = {path = v.path}
    if type(v.object) == 'table' and v.object.ref then out.object = proxy(v.object.ref, v.object.lean) end
    return freeze(out, {path = path})
  end
  if t == 'StructProperty' and p.struct then
    local ok, entry = pcall(type_of, p.struct)
    if ok then
      local members = true
      for k in next, v do
        if type(k) ~= 'string' or chain_field(entry, smatch(k, '^[^@]*')) == nil then members = false break end
      end
      if members then
        local out = {}
        for k, item in next, v do out[k] = convert(chain_field(entry, smatch(k, '^[^@]*')), item, path .. '.' .. k) end
        return freeze(out, {path = path, struct = entry.name})
      end
    end
    return freeze(v, {path = path})  -- raw bytes, a tag list, an instanced struct
  end
  if (t == 'ArrayProperty' or t == 'SetProperty' or t == 'MapProperty') and type(v.rows) == 'table' then
    local out = {}
    for k, item in next, v do out[k] = item end
    if t == 'MapProperty' then
      local rows = {}
      for i, row in ipairs(v.rows) do
        local at = path .. '[' .. (i - 1) .. ']'
        rows[i] = freeze({key = convert(p.inner, row.key, at .. '.key'), value = convert(p.value, row.value, at .. '.value')},
                         {path = at})
      end
      out.rows = rows
    else
      out.rows = rows_of(v.rows, p.inner, path)
    end
    return freeze(out, {path = path, container = ({ArrayProperty = 'array', SetProperty = 'set', MapProperty = 'map'})[t]})
  end
  return freeze(v, {path = path})
end
P.proxy_value = convert

-- Plain values a read decodes in place: their unpack format (and a bool's mask).
local Plain = {
  Int8Property = '<i1', Int16Property = '<i2', IntProperty = '<i4', Int64Property = '<i8', UInt16Property = '<I2',
  UInt32Property = '<I4', FloatProperty = '<f', DoubleProperty = '<d',
}

-- The decoder's type memo for proxy reads, kept across reads in the
-- session (a struct field read each tick otherwise walks its type chain
-- each time); started over every MemoReads reads, so it stays small and a
-- type gone since is read again.
local MemoReads = 4096
local memo, memo_reads = {}, 0

-- One field's value, read at once from the object's memory (under P.atomic).
-- ue.read checks the ref (stale_ref when the object is gone); the object's
-- address is the proxy's, which a ref never changes.
local function read_field(meta, p)
  local bytes = ue.read(meta.__encode, p.offset, p.size)
  if p.dim == 1 then
    local fmt = Plain[p.type]
    if fmt and #bytes == p.size then return (sunpack(fmt, bytes)) end
    if p.type == 'BoolProperty' and #bytes >= 1 then
      local mask = p.mask
      if not mask or mask == 0 then mask = 0xFF end
      return (sbyte(bytes, 1) & mask) ~= 0
    end
  end
  memo_reads = memo_reads + 1
  if memo_reads > MemoReads then memo, memo_reads = {}, 0 end
  local ctx = P.context({memo = memo})
  ctx.lean = true
  return convert(p, P.decode(p, bytes, ctx, 0, 0, meta.__addr + p.offset), p.name)
end

-- A call: the return value, then the outputs when there are any.
local function invoke(r, f, args)
  local pure = (f.flags & Native) ~= 0 and (f.flags & (Pure | Const)) ~= 0
  local result, params = P.call_core(pure and ue.call_pure or ue.call, r, f.fn, args, {where = 'unreal.obj'})
  local value, outs
  for _, p in ipairs(params.params) do
    local v = result[p.name]
    if v ~= nil then
      if (p.flags & ReturnParm) ~= 0 then
        value = convert(p, v, f.name)
      else
        outs = outs or {}
        outs[p.name] = convert(p, v, f.name .. '.' .. p.name)
      end
    end
  end
  if result._left then
    outs = outs or {}
    outs._left = result._left
  end
  return value, outs
end

-- A call's inputs with names and object names looked up, and the types its
-- outputs decode into built (outside P.atomic: these may yield).
local function prepare(f, args)
  local ready = P.call_inputs(f.fn, args)
  for _, p in ipairs(ue.params(f.fn).params) do warm(p, 0) end
  return ready
end

-- p.Fn: a function calling Fn on p's object, p:Fn{...} or p.Fn{...}; kept per proxy.
local function bind(self, f, key)
  local meta = getmetatable(self)
  local method = function(...)
    local n, a, b = select('#', ...), ...
    if rawequal(a, self) then n, a, b = n - 1, b, select(3, ...) end
    if n > 1 or (a ~= nil and type(a) ~= 'table') then
      error(sformat('unreal.obj: call %s with one table of its inputs by name: p:%s{Name = value}', f.name, f.name), 2)
    end
    -- Names and objects by name, and the result's types, before the atomic
    -- part: those walks may yield, the pack and call may not.
    local ready, args = pcall(prepare, f, a)
    if not ready then raise(args) end
    local ok, value, outs = pcall(P.atomic, invoke, meta.__encode, f, args)
    if not ok then raise(value) end
    if outs then return value, outs end
    return value
  end
  meta.__methods[key] = method
  return method
end

-- Whether the proxy's object is a class or struct, and its type entry,
-- kept on the proxy (an object's class never changes; a reused slot is
-- another proxy).
local function shape(meta, info)
  local class = meta.__class
  if class == nil then
    class = P.is_struct(meta.__encode)
    meta.__class = class
  end
  local entry = meta.__type
  if not entry then
    entry = type_of(class and meta.__encode or info.class)
    meta.__type = entry
  end
  return class, entry
end

-- What key names on the proxy's object: a field to read (its types built),
-- or a bound method; raises on a miss. Outside P.atomic: a cold type or
-- function list may yield.
local function lookup(self, meta, key)
  local info = ue.info(meta.__encode)  -- stale_ref when the object is gone
  local class, entry = shape(meta, info)
  local p = field_of(entry, key)
  if p and not class then
    warm(p, 0)
    return p
  end
  local fns = functions_of(entry)
  local f = fns.by[key] or fns.lower[slower(key)]
  if not f then
    local list = {}
    for i, name in ipairs(fns.names) do list[i] = fns.by[name] end
    f = P.find_member(list, key)
  end
  if f then return nil, bind(self, f, key) end
  if p then
    error(sformat("unreal.obj: %s is a %s: its fields' values live in its instances (unreal.find{class = '%s'}); its "
                  .. 'proxy calls static functions', info.name, info.class_name or 'struct', info.name), 0)
  end
  if class then
    local hint = check.hint(key, fns.names)
    if hint == '' then hint = '; unreal.functions(x) lists them' end
    error(sformat('unreal.obj: class %s has no function %s%s', info.name, key, hint), 0)
  end
  local names = {}
  for i, field in ipairs(list_of(entry)) do names[i] = field.name end
  for _, name in ipairs(fns.names) do names[#names + 1] = name end
  local hint = check.hint(key, names)
  if hint == '' then hint = '; unreal.fields(x) and unreal.functions(x) list them' end
  error(sformat('unreal.obj: %s (%s) has no field or function %s%s', info.name, info.class_name, key, hint), 0)
end

-- A field met before reads at once: its property is kept on the proxy (an
-- object's class never changes), so a warm read is one checked ue.read.
local function proxy_index(self, key)
  local meta = getmetatable(self)
  local p = meta.__fields[key]
  if not p then
    local method = meta.__methods[key]
    if method then return method end
    if type(key) ~= 'string' then
      error(sformat('unreal.obj: index a proxy by a field or function name, not a %s', type(key)), 2)
    end
    local found, field, bound = pcall(lookup, self, meta, key)
    if not found then raise(field) end
    if bound then return bound end
    p = field
    meta.__fields[key] = p
  end
  local ok, v = pcall(P.atomic, read_field, meta, p)
  if not ok then raise(v) end
  return v
end

local function proxy_newindex(_, key)
  error(sformat("unreal.obj: a proxy reads only: write the field with unreal.set(obj, '%s', value) under lua_write",
                tostring(key)), 2)
end

local function proxy_tostring(self) return tostring(getmetatable(self).__encode) end

local function proxy_eq(a, b)
  local ma, mb = getmetatable(a), getmetatable(b)
  return ma ~= nil and mb ~= nil and ma.__proxy ~= nil and mb.__proxy ~= nil and ma.__encode == mb.__encode
end

local function proxy_pairs(self)
  local meta = getmetatable(self)
  local class, entry = shape(meta, ue.info(meta.__encode))
  if class then return next, {}, nil end  -- a class's or struct's proxy holds no values
  local list, i = list_of(entry), 0
  return function()
    i = i + 1
    local p = list[i]
    if p then return p.name, self[p.name] end
  end, self, nil
end

-- The proxies held, by the object's address; a hit is used only while its
-- ref is this one (slot, address and serial: ref equality), so a reused
-- address gets a proxy of its own. address: the object's, when the caller
-- has it (a read's object field), else ue.info gives it.
local proxies = setmetatable({}, {__mode = 'v'})
proxy = function(r, address)
  address = address or ue.info(r).address
  local hit = proxies[address]
  if hit and getmetatable(hit).__encode == r then return hit end
  local p = setmetatable({}, {__index = proxy_index, __newindex = proxy_newindex, __tostring = proxy_tostring,
                              __eq = proxy_eq, __pairs = proxy_pairs, __encode = r, __addr = address, __proxy = true,
                              __methods = {}, __fields = {}})
  proxies[address] = p
  return p
end
P.proxy = proxy

function U.obj(x, how)
  if x == nil or x == false then
    if how ~= nil then error('unreal.obj: no object (' .. tostring(how) .. ')', 2) end
    error('unreal.obj: give a ref, its text, an address, an exact name or a row with one as its ref', 2)
  end
  local meta = type(x) == 'table' and getmetatable(x)
  if meta and meta.__proxy then return x end
  local ok, r, address = pcall(function()
    local ref = U.ref(x)
    return ref, ue.info(ref).address
  end)
  if not ok then raise(r) end
  return proxy(r, address)
end
