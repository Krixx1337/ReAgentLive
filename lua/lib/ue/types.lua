-- types.lua: refs, objects and types for the ue library (unreal.*).
-- unreal.ref(x): a ref from a ref, a ref value, its text (ue:Class@0x...#i),
--   a proxy (unreal.obj), an address (an integer or "0x..." text), an exact name (a miss names those differing only in case;
--   an asset before the Package of its name), a path name (/Script/Pkg.Object; outers joined by . or :) or
--   a row holding one as ref; every unreal.* function takes these. A row
--   is what find, each and an object field's get give; a name found once is
--   cached for the session;
--   unreal.describe(x): an object's name, class, outer,
--   path and slot; unreal.type(x): the struct an object's fields come from;
--   unreal.fields(x [, {own, depth}]): every field of its type chain, most
--   derived first, each with owner (the struct declaring it) and, for an
--   object, class or struct property, class_name or struct_name beside the
--   class or struct ref; own (depth 1) or depth n keeps the n most derived
--   structs' fields and adds {left_out, from}: the inherited fields left out
--   and the structs they come from;
--   unreal.derives(x, name): whether a class, struct or object's class is
--   name or derives from it;
--   unreal.field(x, {name, owner, type, class, struct, array}): one field of
--   x by name (any case) first, else the unique field matching type/class/
--   struct among owner's fields (or any owner); returns prop, how, candidates
--   (nil, why, candidates when zero or ambiguous);
--   unreal.functions(x [, {own, depth}]): the functions of its class chain
--   and its native interfaces, each {name, owner, fn, flags, exec_addr?};
--   own (depth 1) or depth n keeps the n most derived classes' (and the
--   interfaces they implement) and adds {left_out, from}, as unreal.fields;
--   unreal.interfaces(x):
--   the interfaces x's class chain implements, each {interface, class (its
--   ref), owner (the class declaring it), offset (PointerOffset), and on an
--   object vtable (the table pointer at that offset), its module and rva};
--   unreal.addr(x): the address of the object x names; unreal.enum(x): every {name, value} of an enum (by exact
--   name, the first object of that name that is an enum, or any ref), in
--   order;
--   unreal.overrides(x [, {n, offset, first, max}]): the virtual-table slots
--   where a class's default object differs from its super class's: {class,
--   super, table_addr, super_table_addr, slots, stop, super_slots,
--   super_stop, differ, more?, note?, rows = {{slot, rva, super_rva,
--   module?, super_module?, name?}}}.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, rl = ue, rl
local type, ipairs, pairs, error, pcall, tostring, getmetatable = type, ipairs, pairs, error, pcall, tostring, getmetatable
local mtype, mmin, mmax = math.type, math.min, math.max
local sformat, slower, sfind = string.format, string.lower, string.find
local tconcat, tinsert = table.concat, table.insert

P.MaxOuterSteps = 16

-- A ref from anything a chunk or a client holds; raises when none.
function U.ref(x, depth)
  local kind = type(x)
  if kind == 'userdata' then return x end
  if kind == 'table' then
    local meta = getmetatable(x)
    if meta and meta.__proxy then return meta.__encode end  -- a proxy (unreal.obj)
    if meta and meta.__frozen then
      error(sformat('unreal.ref: %s is a frozen copy of a read value, no object: pass the proxy it was read from '
                    .. '(or an object field, which reads as a proxy)', meta.__frozen.path), 2)
    end
    -- A row (find, each, an object field's get: {ref, name, class}) passes on its ref; a ref value is
    -- {ref = {index, serial, address}, kind, class}, whose ref is a list.
    local inner = x.ref
    if inner ~= nil and x.kind == nil and not (type(inner) == 'table' and inner[1] ~= nil) and (depth or 0) < 2 then
      return U.ref(inner, (depth or 0) + 1)
    end
    return ue.ref(x)
  end
  if mtype(x) == 'integer' then
    local r = ue.object(x)
    if not r then error(sformat('unreal.ref: no object at 0x%x (in its own table slot)', x), 2) end
    return r
  end
  if kind == 'string' then
    if sfind(x, '^ue:[^@%s]*@0[xX]%x+#%d') then return ue.ref(x) end  -- a ref's printed text
    if sfind(x, '^0[xX]%x+$') then return U.ref(tonumber(x), (depth or 0) + 1) end  -- an address as text
    local near = {}
    local hit = P.named(x, near)
    if not hit then error('unreal.ref: no object named ' .. x .. P.name_hint(x, near), 2) end
    return hit
  end
  error('unreal.ref: give a ref, a ref value a result gave ({ref = {...}}), its text (ue:Class@0x...#index), an address, '
        .. 'an exact name, or a row with one as its ref (find, get)', 2)
end

-- Whether r is a class or struct (it has a super struct slot).
function P.is_struct(r)
  return (pcall(ue.super, r))
end

-- An object by exact name: the first that is no Package, since a package
-- shares its asset's name (/Game/Data/DT_X holds DT_X); a Package only when
-- no other object has the name. A package path (/Game/Data/DT_X) or a path
-- name (/Script/Pkg.Object, Outer.Inner: outers joined by . or :, as
-- describe's path and the SDK dump's) names one object.
function P.named(text, near)
  if P.is_path(text) then return P.by_name(text, 'path', nil, near) end
  local package  -- the first Package of the name, seen by the same walk
  local function accept(r, info)
    if info.class_name ~= 'Package' then return true end
    package = package or r
    return false
  end
  local hit = P.by_name(text, 'object', accept, near)   -- a display name matches its raw one (name_test)
  return hit or package
end

-- What a miss by exact name appends: the names differing only in case, else
-- where to search by part.
function P.name_hint(text, near)
  local hint = check.hint(text, near)
  if hint ~= '' then return hint end
  local ok, last, chain = pcall(P.split_path, text)
  if ok and chain then
    return sformat('; a path is the exact names of the outers and the object joined by . or : '
                   .. '(unreal.describe(x).path); '
                   .. 'unreal.find{name = %q} searches by part', last)
  end
  return sformat('; names are exact and case-sensitive: unreal.find{name = %q} searches by part', text)
end

-- A class or struct by exact name.
function U.struct(name)
  local near = {}
  local hit = type(name) == 'string' and P.by_name(name, 'struct', function(r) return P.is_struct(r) end, near)
  if hit then return hit end
  if type(name) ~= 'string' then error('unreal.struct: give a class or struct name', 2) end
  error('unreal.struct: no class or struct named ' .. name .. P.name_hint(name, near), 2)
end

-- The struct an object's fields come from: itself for a class or struct, else its class.
function U.type(x)
  local r = U.ref(x)
  if P.is_struct(r) then return r end
  return ue.info(r).class
end

-- The outer chain's names, innermost last, and the object's path.
function P.path(info)
  local parts, outer, steps = {info.path_name or info.name}, info.outer, 0
  while outer and steps < P.MaxOuterSteps do
    local up = ue.info(outer)
    tinsert(parts, 1, up.path_name or up.name)
    outer, steps = up.outer, steps + 1
  end
  return tconcat(parts, '.')
end

-- {ref, address, index, serial?, name, class, outer?, path, flags, super?, size?}
function U.describe(x)
  P.enter()
  local r = U.ref(x)
  local i = ue.info(r)
  local row = {ref = r, address = i.address, index = i.index, name = i.name, class = i.class_name, flags = i.flags,
               path = P.path(i)}
  if i.serial ~= 0 then row.serial = i.serial end
  if i.outer then row.outer = ue.info(i.outer).name end
  local ok, up, size = pcall(ue.super, r)
  if ok then
    row.size = size
    if up then row.super = ue.info(up).name end
  end
  return row
end

-- A struct's members (its own and inherited, most derived first), each with
-- its owner; memo: a table kept for one call (decoding asks often).
-- breathe: room for the next struct between structs, or the next tick (a
-- deep class's chain, read cold, holds a tick for milliseconds); never
-- inside a live value's decode, which revalidates only at its own
-- checkpoints.
function P.members(t, memo, breathe)
  local key = memo and tostring(t)
  if memo and memo[key] then return memo[key] end
  local out, depth = {}, 0
  while t and depth < 64 do
    local owner = ue.info(t).name
    for _, p in ipairs(breathe and P.sliced(ue.props, t) or ue.props(t)) do
      p.owner = owner
      out[#out + 1] = p
    end
    t = ue.super(t)
    depth = depth + 1
    if breathe then P.breathe() end
  end
  if memo then memo[key] = out end
  return out
end

-- Every field of x's type chain: {name, type, offset, size, owner, ...} as ue.props gives them, with
-- class_name (and struct_name) beside a class (struct) ref, so a row reads without another call.
local function named(p)
  if p.class and p.class_name == nil then p.class_name = ue.info(p.class).name end
  if p.struct and p.struct_name == nil then p.struct_name = ue.info(p.struct).name end
  if p.inner then named(p.inner) end
  if p.value then named(p.value) end
end
P.prop_names = named
-- With {own = true} (depth 1) or {depth = n}: only the fields of the n most
-- derived structs, then a second result {left_out, from} counting the
-- inherited fields left out and naming the structs they come from.
local FieldsOptions = {'own:boolean', 'depth:count'}
function U.fields(x, opts)
  P.enter()
  opts = check.options(opts, FieldsOptions, 'unreal.fields')
  local t = U.type(x)
  local depth = opts and (opts.depth or (opts.own and 1))
  if not depth then
    local out = P.members(t, nil, true)
    for i = 1, #out do
      named(out[i])
      if (i & 15) == 0 then P.breathe() end
    end
    return P.with_natives(out, t)
  end
  local out, left, from, level, kept = {}, 0, {}, 0, {}
  while t and level < 64 do
    local owner = ue.info(t).name
    local props = ue.props(t)
    if level < depth then
      kept[owner] = true
      for _, p in ipairs(props) do
        p.owner = owner
        named(p)
        out[#out + 1] = p
      end
    elseif #props > 0 then
      left = left + #props
      from[#from + 1] = owner
    end
    t = ue.super(t)
    level = level + 1
  end
  return P.with_natives(out, U.type(x), kept), {left_out = left, from = from}
end

-- Field rows with the host's native members of t appended (only those of the owners kept, when given).
function P.with_natives(out, t, kept)
  for _, row in ipairs(P.native_members(t)) do
    if not kept or kept[row.owner] then
      row.m = nil
      out[#out + 1] = row
    end
  end
  return out
end

local ObjectLike = {
  ObjectProperty = true, ObjectPtrProperty = true,
  WeakObjectProperty = true, LazyObjectProperty = true,
}

-- The object class a property holds (single or array inner) and whether it is an array.
function P.held_class(p)
  if ObjectLike[p.type] and p.class then return p.class, false end
  if p.type == 'ArrayProperty' and p.inner and ObjectLike[p.inner.type] and p.inner.class then
    return p.inner.class, true
  end
end

function U.derives(x, name)
  if not x or type(name) ~= 'string' then return false end
  local t, raw = U.type(x), U.raw(name)
  for _ = 1, 64 do
    if not t then return false end
    local own = ue.info(t).name
    if own == name or own == raw then return true end
    t = ue.super(t)
  end
  return false
end

local function field_names(list)
  local out = {}
  for i, p in ipairs(list) do out[i] = p.owner .. '.' .. p.name end
  return tconcat(out, ', ')
end

-- Find a field by name (any case, a display name, a blueprint member's short name; matching filter) first,
-- else (only with a filter besides name) the unique field matching {type, class, struct, array} declared by owner (or any owner).
local FieldOptions = {'name', 'owner', 'type', 'class', 'struct', 'array'}
function U.field(x, opts)
  P.enter()
  if type(opts) == 'string' then opts = {name = opts} end
  if type(opts) ~= 'table' then error('unreal.field: give a field name or {name, owner, type, class, struct, array}', 2) end
  check.options(opts, FieldOptions, 'unreal.field')
  local name, owner, kind, cls_name, struct_name, want_array =
    opts.name, opts.owner, opts.type, opts.class, opts.struct, opts.array
  local struct_raw = struct_name and U.raw(struct_name)
  local function fits(p)
    if cls_name then
      local held, is_arr = P.held_class(p)
      if not held then return false end
      if want_array ~= nil and is_arr ~= want_array then return false end
      if not U.derives(held, cls_name) then return false end
    elseif want_array ~= nil and (p.type == 'ArrayProperty') ~= want_array then
      return false
    end
    if kind and p.type ~= kind then return false end
    if struct_name and (p.type ~= 'StructProperty' or (p.struct_name ~= struct_name and p.struct_name ~= struct_raw)) then
      return false
    end
    return true
  end
  local fields = U.fields(x)
  if name then
    local want = slower(name)
    for i, p in ipairs(fields) do
      if slower(p.name) == want and fits(p) then return p, 'name', {p} end
      if (i & 15) == 0 then P.breathe() end
    end
    local ok, shown = pcall(P.find_field, fields, name)   -- raises when two members share a short name
    if not ok then return nil, shown, {} end
    if shown and fits(shown) then return shown, 'display name', {shown} end
    if not (owner or kind or cls_name or struct_name or want_array ~= nil) then   -- only a name: a miss is a miss
      local names = {}
      for i, p in ipairs(fields) do names[i] = p.name end
      return nil, sformat('no field %s%s', name, check.hint(name, names)), {}
    end
  end
  local found, owner_raw = {}, owner and U.raw(owner)
  for i, p in ipairs(fields) do
    if fits(p) and (not owner or p.owner == owner or p.owner == owner_raw) then found[#found + 1] = p end
    if cls_name or (i & 15) == 0 then P.breathe() end   -- U.derives walks a held class's parents
  end
  if #found == 1 then return found[1], 'type: ' .. found[1].owner .. '.' .. found[1].name, found end
  local what = cls_name or struct_name or kind or name or 'matching'
  local hint = ''
  if name then  -- the name missed: the closest names first
    local names = {}
    for i, p in ipairs(fields) do names[i] = p.name end
    hint = check.hint(name, names)
  end
  if #found > 1 then return nil, sformat('ambiguous %s: %s%s', what, field_names(found), hint), found end
  return nil, sformat('no %s field%s%s', what, owner and (' on ' .. owner) or '', hint), found
end

-- The functions of x's class chain: {fn, name, owner, flags, exec_addr (the native entry; absent when 0)},
-- then those of
-- each native interface a class of the chain implements, once each:
-- {fn, name, owner (the interface), flags, interface = true, offset (the
-- interface part's in an instance)}. ue.call refuses those: through
-- ProcessEvent on the object they would run another function. An interface
-- list that does not read lists nothing more. It breathes between classes
-- and every 16 functions. With {own = true} (depth 1) or {depth = n}, as
-- unreal.fields: only the functions of the n most derived classes (and the
-- interfaces those implement), then a second result {left_out, from}
-- counting the inherited functions left out and naming their classes.
local FunctionsOptions = {'own:boolean', 'depth:count'}
function U.functions(x, opts)
  P.enter()
  opts = check.options(opts, FunctionsOptions, 'unreal.functions')
  local limit = opts and (opts.depth or (opts.own and 1))
  local t, out, depth, chain, left, from = U.type(x), {}, 0, {}, 0, {}
  while t and depth < 64 do
    local owner = ue.info(t).name
    if not limit or depth < limit then
      chain[#chain + 1] = t
      for i, f in ipairs(P.sliced(ue.funcs, t)) do
        f.owner = owner
        local ok, p = pcall(ue.params, f.fn)
        if ok and p.exec_addr ~= 0 then f.exec_addr = p.exec_addr end
        out[#out + 1] = f
        if (i & 15) == 0 then P.breathe() end
      end
    else
      local _, total = ue.funcs(t, 1, 0)
      if total > 0 then
        left = left + total
        from[#from + 1] = owner
      end
    end
    t = ue.super(t)
    depth = depth + 1
    P.breathe()
  end
  local seen = {}
  for _, c in ipairs(chain) do
    local ok, list = pcall(ue.interfaces, c)
    if not ok then break end
    for _, entry in ipairs(list) do
      local key = ue.info(entry.class).index
      if not seen[key] then
        seen[key] = true
        local owner = ue.info(entry.class).name
        for _, f in ipairs(ue.funcs(entry.class)) do
          f.owner, f.interface, f.offset = owner, true, entry.offset
          local fine, p = pcall(ue.params, f.fn)
          if fine and p.exec_addr ~= 0 then f.exec_addr = p.exec_addr end
          out[#out + 1] = f
        end
        P.breathe()
      end
    end
  end
  if limit then return out, {left_out = left, from = from} end
  return out
end

-- The interfaces x's class chain implements (UClass::Interfaces, most
-- derived class first, each interface once): {interface (name), class (its
-- ref), owner (the class whose list holds it), offset (PointerOffset: where
-- the interface part sits in an instance)}; on an object (not a class) also
-- vtable, the qword at that offset (the interface part's virtual table), with
-- module and rva when an image holds it. A class whose list does not read
-- gives {owner, error} and the walk goes on up the chain.
function U.interfaces(x)
  P.enter()
  local r = U.ref(x)
  local object = not P.is_struct(r)
  local address = object and ue.info(r).address
  local mods = object and mem.modules() or {}
  local t, out, seen, depth = U.type(r), {}, {}, 0
  while t and depth < 64 do
    local owner = ue.info(t).name
    local ok, list = pcall(ue.interfaces, t)
    if not ok then
      out[#out + 1] = {owner = owner, error = tostring(list)}
    else
      for _, entry in ipairs(list) do
        local key = ue.info(entry.class).index
        if not seen[key] then
          seen[key] = true
          local row = {interface = ue.info(entry.class).name, class = entry.class, owner = owner, offset = entry.offset}
          if object then
            local fine, table_addr = pcall(mem.ptr, address + entry.offset)
            if fine and table_addr then
              row.vtable = table_addr
              for k, m in ipairs(mods) do
                if table_addr >= m.base and table_addr - m.base < m.size then
                  row.rva, row.module = table_addr - m.base, m.name
                  break
                end
              end
            end
          end
          out[#out + 1] = row
        end
      end
    end
    t, depth = ue.super(t), depth + 1
    P.breathe()
  end
  return out
end

-- unreal.addr(x): the address of the object x names (anything unreal.ref takes: a ref, its text, a row, a
-- proxy), as an integer: what a ref's text carries after '@', without parsing it.
function U.addr(x)
  return ue.info(U.ref(x)).address
end

-- unreal.enum(x): ue.enum of x; an exact name takes the first object so
-- named that is an enum (a struct or a property may share its name).
function U.enum(x)
  if type(x) == 'string' and not sfind(x, '^ue:') then
    local near = {}
    local hit = P.by_name(x, 'enum', function(r) return (pcall(ue.enum, r)) end, near)
    if hit then return ue.enum(hit) end
    local others = #U.find{name = x, exact = true, max = 16}
    error(sformat('unreal.enum: no enum named %s%s (%d other objects by that name)', x, check.hint(x, near), others), 2)
  end
  return ue.enum(U.ref(x))
end

-- unreal.overrides(x [, {length, offset, first, max, slots}]): x's class (x
-- a class or an object) against its super class, by their default objects'
-- virtual tables (the table at offset, 0). Each table ends where the walk
-- meets another table (one some default object holds: its own or a native
-- part's, stop 'next_table'), an entry that is no code ('not_code'), an
-- unreadable one or length slots (1024, up to 4096: 'cap'; it bounds the
-- table, not the rows). Rows are the slots that differ, from slot first
-- (0), at most max (64): {slot, rva, super_rva, module?, super_module?
-- (when not the process image), name? (the ProcessEvent slot)}; a slot past
-- the super's last is added (super_rva nil). differ counts them all; more:
-- true when max cut the rows, next_first then the slot to pass as first.
-- slots (a slot or a list of them): rows for those slots alone, a slot that
-- does not differ with same = true. note: both share one table (a Blueprint
-- class), the end is a guess, the class's table is shorter than its super's,
-- or first or a slot asked lies past the table's end.
local OverrideOptions = {'length:count', 'offset:index', 'first:index', 'max:count', 'slots'}
P.MaxDefaultBytes = 4096
local TableBatch = 1024
local function default_table(class, what, offset)
  local info = ue.info(class)
  local cdo = mem.ptr(info.address + ue.layout().reflection.default_object)
  if not cdo then error(sformat('unreal.overrides: %s %s has no default object', what, info.name), 3) end
  local t = native.vtable(cdo, {n = 1, offset = offset})
  if t.error then error(sformat('unreal.overrides: %s Default__%s: %s', what, info.name, t.error), 3) end
  return t.table_addr, info.name
end
-- The addresses in module m's read-only data that default objects hold
-- (their tables: the class's own and its native parts', within the object's
-- size, MaxDefaultBytes at most): with no run-time type information the next
-- table starts at one of these. Built by one walk of the object table, kept
-- for the session per module.
local function table_starts(m)
  local kept = P.table_starts
  if kept and kept.base == m.base then return kept.set end
  local data = {}
  for _, s in ipairs(mem.sections(m.base).sections) do
    if not s.executable and not s.writable then data[#data + 1] = s end
  end
  local layout = ue.layout()
  local class_at, size_at = layout.object.class, layout.reflection.struct_size
  local set, sunpack = {}, string.unpack
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local _, _, _, _, fl, at = ue.objects(first, TableBatch)
    for i = 1, #at do
      local cdo = at[i]
      if cdo ~= 0 and (fl[i] & 0x10) ~= 0 then  -- RF_ClassDefaultObject
        local class = mem.readable(cdo + class_at, 8) and mem.ptr(cdo + class_at)
        local size = class and mem.readable(class + size_at, 4) and mem.i32(class + size_at) or 0
        size = mmin(size, P.MaxDefaultBytes)
        size = size - size % 8
        if size >= 8 and mem.readable(cdo, size) then
          local bytes = mem.read(cdo, size)
          for j = 1, size, 8 do
            local v = sunpack('<I8', bytes, j)
            for _, s in ipairs(data) do
              if v >= s.addr and v - s.addr < s.size then set[v] = true break end
            end
          end
        end
        P.breathe()
      end
    end
    first = first + TableBatch
    P.breathe()
  end
  P.table_starts = {base = m.base, set = set}
  return set
end
-- Entry slot of the table at t: {address, rva, name (its module)}, or nil and why past its end (no
-- code, unreadable). seen keeps the modules met so far with their code sections.
local function entry(t, slot, seen)
  local a = t + slot * 8
  if not mem.readable(a, 8) then return nil, 'unreadable' end
  local v = mem.u64(a)
  local function placed(m)
    for _, s in ipairs(m.code) do
      if v >= s.addr and v - s.addr < s.size then return {address = v, rva = v - m.base, name = m.name} end
    end
    return nil, 'not_code'
  end
  for _, m in ipairs(seen) do
    if v >= m.base and v - m.base < m.size then return placed(m) end
  end
  local hit = native.module(v)
  if not hit then return nil, 'not_code' end
  local sections = mem.sections(hit.base)
  local m = {base = hit.base, size = sections.size, name = hit.name, code = {}}
  for _, s in ipairs(sections.sections) do
    if s.executable then m.code[#m.code + 1] = s end
  end
  seen[#seen + 1] = m
  return placed(m)
end
-- How many slots the table at t has (at most n) and why it ends there.
local function table_length(t, n, starts, seen)
  for slot = 0, n - 1 do
    if slot > 0 and starts[t + slot * 8] then return slot, 'next_table' end
    local e, why = entry(t, slot, seen)
    if not e then return slot, why end
    if (slot & 63) == 63 then P.breathe() end
  end
  return n, 'cap'
end
local function count_option(v, lo, hi, name)
  if v ~= nil and (mtype(v) ~= 'integer' or v < lo or v > hi) then
    error(sformat('unreal.overrides: %s is %d to %d', name, lo, hi), 3)
  end
end
function U.overrides(x, opts)
  check.options(opts, OverrideOptions, 'unreal.overrides')
  opts = opts or {}
  local class = U.type(x)
  local kind = ue.info(class).class_name
  if not (kind and sfind(kind, 'Class$')) then
    error(sformat('unreal.overrides: %s is a %s, not a class', ue.info(class).name, tostring(kind)), 2)
  end
  local up = ue.super(class)
  if not up then error(sformat('unreal.overrides: %s has no super class', ue.info(class).name), 2) end
  count_option(opts.length, 1, 4096, 'length')
  count_option(opts.first, 0, 4095, 'first')
  count_option(opts.max, 1, 4096, 'max')
  local n, offset, first, max = opts.length or 1024, opts.offset or 0, opts.first or 0, opts.max or 64
  local wanted
  if opts.slots ~= nil then
    local list = type(opts.slots) == 'table' and opts.slots or {opts.slots}
    wanted = {}
    for _, s in ipairs(list) do
      if mtype(s) ~= 'integer' or s < 0 or s > 4095 then error('unreal.overrides: slots is a slot or a list of slots, 0 to 4095', 2) end
      wanted[s] = true
    end
  end
  if mtype(offset) ~= 'integer' or offset < 0 or offset % 8 ~= 0 then
    error('unreal.overrides: offset is a part\'s offset in the object, a multiple of 8', 2)
  end
  local mine, name = default_table(class, 'class', offset)
  local theirs, super_name = default_table(up, 'super class', offset)
  local out = {class = name, super = super_name, table_addr = mine, super_table_addr = theirs, rows = {}}
  if mine == theirs then
    out.note = 'the same table: a Blueprint class keeps its native parent\'s; compare that one with its super'
    return out
  end
  local seen = {}
  local starts = table_starts(native.module(mine))
  out.slots, out.stop = table_length(mine, n, starts, seen)
  out.super_slots, out.super_stop = table_length(theirs, n, starts, seen)
  local image = mem.modules()[1].name
  local pe = ue.layout().reflection.process_event_slot
  out.differ = 0
  for slot = 0, out.slots - 1 do
    local e, why = entry(mine, slot, seen)
    if not e then out.slots, out.stop = slot, why break end  -- changed since it was measured
    local s = slot < out.super_slots and entry(theirs, slot, seen) or nil
    local differs = not s or s.address ~= e.address
    if differs then out.differ = out.differ + 1 end
    if (wanted and wanted[slot]) or (not wanted and differs and slot >= first) then
      if #out.rows >= max then
        if not out.more then out.more, out.next_first = true, slot end
      else
        local row = {slot = slot, rva = e.rva, super_rva = s and s.rva or nil}
        if e.name ~= image then row.module = e.name end
        if s and s.name ~= image then row.super_module = s.name end
        if slot == pe then row.name = 'ProcessEvent' end
        if not differs then row.same = true end
        out.rows[#out.rows + 1] = row
      end
    end
    if (slot & 63) == 63 then P.breathe() end
  end
  local guess = out.stop ~= 'next_table' and not native.rtti(mine)
  local past = {}
  if wanted then
    for s in pairs(wanted) do
      if s >= out.slots then past[#past + 1] = s end
    end
    table.sort(past)
  elseif first > 0 and first >= out.slots then
    past[1] = first
  end
  if #past > 0 then
    out.note = sformat("slot %s lies past the table's end (%d slots, stop %s): slots count from 0; length "
      .. 'bounds the table, max the rows', tconcat(past, ', '), out.slots, out.stop)
  elseif out.slots < out.super_slots then
    out.note = 'the class\'s table ends before its super class\'s: one of the two ends is wrong; bound them with length'
  elseif guess then
    out.note = sformat('no run-time type information and no next table found: the end (%s) may run on into '
      .. 'the next table (rows past its real end belong to that one): bound it with length', out.stop)
  end
  return out
end

-- The fields of a member list as one line, each declaring struct named,
-- most derived first ("A: x, y; B: z, 3 more"), at most cap names
-- each, so a big derived class never hides its bases' fields.
P.MaxFieldsPerStruct = 12
function P.field_list(list, cap)
  cap = cap or P.MaxFieldsPerStruct
  local parts, names, owner, extra = {}, {}, nil, 0
  local function flush()
    if not owner then return end
    local text = #names > 0 and tconcat(names, ', ') or 'none'
    if extra > 0 then text = sformat('%s, %d more', text, extra) end
    parts[#parts + 1] = owner .. ': ' .. text
  end
  for _, p in ipairs(list) do
    if p.owner ~= owner then flush() owner, names, extra = p.owner, {}, 0 end
    if #names < cap then names[#names + 1] = p.name else extra = extra + 1 end
  end
  flush()
  return #parts > 0 and tconcat(parts, '; ') or 'none'
end

-- The names of a struct's members, most derived first (for check.hint).
function P.member_names(t, memo)
  local out = {}
  for i, p in ipairs(P.members(t, memo)) do out[i] = p.name end
  return out
end

-- A member of a struct by name (any case), or nil and its fields as one line (P.field_list).
function P.member(t, name, memo)
  local list = P.members(t, memo)
  local want = slower(name)
  for _, p in ipairs(list) do
    if slower(p.name) == want then return p end
  end
  local shown = P.find_field(list, name)
  if shown then return shown end
  return nil, P.field_list(list)
end

-- Yields while this tick has no budget left, then waits for the game
-- thread: library loops call it between steps, and it returns true when it
-- yielded (the caller revalidates what it read before). It yields when less
-- is left than the margin or than twice the dearest step seen on this tick
-- (the time between two of its calls), so a step dearer than the margin
-- (an unoptimized build, a slow frame, a big batch) still ends in time.
-- Where rl.yield cannot yield (a script-made coroutine, a C call such as a
-- table.sort comparator) it does nothing and the chunk runs on under its
-- deadline, as before.
P.Margin = 1500
P.EnterMargin = 1000
local last_tick, last_us, dearest = -1, 0, 0
-- What this tick still holds for the call: its fair share (rl.budget_us),
-- never more than its own deadline (rl.deadline_us): a call whose deadline
-- is below its share (a tick mod's) would otherwise run past it.
local function room()
  local share, own = rl.budget_us(), rl.deadline_us()
  return share < own and share or own
end
P.room = room
local function try_yield()
  return (pcall(rl.yield))
end
-- Atomic work (a proxy's read or call, P.atomic) never yields: breathe and
-- enter do nothing on a thread inside it, so the work runs on one tick
-- under the deadline. Keyed by thread, so a killed call leaves nothing set.
local atomic_depth = setmetatable({}, {__mode = 'k'})
local running = coroutine.running
local function leave_atomic(co, depth, ok, ...)
  atomic_depth[co] = depth > 0 and depth or nil
  if not ok then error((...), 0) end
  return ...
end
function P.atomic(fn, ...)
  local co = running()
  local depth = atomic_depth[co] or 0
  atomic_depth[co] = depth + 1
  return leave_atomic(co, depth, pcall(fn, ...))
end
local function inside_atomic()
  return atomic_depth[running()] ~= nil
end
-- Waits for a game-thread tick; raises at once (unavailable, the op's own
-- message) when none ever ran, since then waiting is in vain.
function P.wait_game()
  if inside_atomic() then return end  -- its ops raise unavailable off the game thread
  while not rl.on_game_thread() do
    local ok, why = pcall(ue.count)
    if not ok and sfind(tostring(why), 'no engine tick has run yet', 1, true) then error(why, 0) end
    rl.yield()
  end
end
function P.breathe()
  if inside_atomic() then return false end
  local tick, now = rl.tick(), rl.time_us()
  if tick ~= last_tick then
    last_tick, dearest = tick, 0
  elseif now - last_us > dearest then
    dearest = now - last_us
  end
  last_us = now
  local left = room()
  if left < P.Margin or left < 2 * dearest then
    if try_yield() then
      P.wait_game()
      last_tick, last_us, dearest = rl.tick(), rl.time_us(), 0
      return true
    end
    P.cannot_yield(dearest)
  end
  return false
end
-- A scan that must yield and cannot (called inside a C call or a coroutine
-- of the chunk's own): it runs on under the call's deadline, and just before
-- that kills it, raises a limit error saying why and what to pass.
function P.cannot_yield(dearest)
  if rl.deadline_us() >= mmax(P.Margin, 2 * (dearest or 0)) then return end
  local _, why = pcall(rl.yield)
  why = tostring(why):gsub('^rl%.yield: ', ''):gsub('; the chunk runs on under its deadline$', '')
  rl.limit('unreal: this scan spans ticks but cannot yield here (' .. why
           .. '): call it at the chunk\'s top level, not inside a gsub callback, a table.sort comparator, a metamethod '
           .. 'or a coroutine of your own (a whole-table scan takes many ticks); a narrow one may fit one tick with a larger '
           .. 'deadline_us on the lua_read call (the most one tick holds, such as deadline_us = 50000)', 0)
end
-- A library entry point's first step: when less than margin (EnterMargin)
-- is left of this tick's budget it yields once, so a call that starts late
-- in a tick (right after a walk, say) runs on a fresh one instead of at
-- its deadline; it also starts the step timing breathe uses. Values a
-- chunk read before the call may be from an earlier frame then. It yields
-- at most once a call, so a call always makes progress.
function P.enter(margin)
  if inside_atomic() then return false end
  if room() < (margin or P.EnterMargin) then
    local game = rl.on_game_thread()
    if try_yield() then
      if game then P.wait_game() end
      last_tick, last_us, dearest = rl.tick(), rl.time_us(), 0
      return true
    end
  end
  local tick = rl.tick()
  if tick ~= last_tick then last_tick, dearest = tick, 0 end
  last_us = rl.time_us()
  return false
end

-- All of a struct's own properties (op ue.props) or a class's own
-- functions (ue.funcs), P.Slice a call with a breathe between: one call
-- for a class of thousands (an anim blueprint's) holds a tick for
-- milliseconds. A ref gone stale across a yield raises stale_ref.
P.Slice = 256
function P.sliced(op, r)
  local all, first = {}, 1
  while true do
    local part, total = op(r, first, P.Slice)
    for k = 1, #part do all[#all + 1] = part[k] end
    first = first + P.Slice
    if first > total then return all end
    P.breathe()
  end
end

-- Whether text is in s, any case (plain, no patterns).
function P.contains(s, text)
  return sfind(slower(s), slower(text), 1, true) ~= nil
end
