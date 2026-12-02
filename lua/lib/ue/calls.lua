-- calls.lua: engine calls and reflective writes for the ue library (unreal.*),
-- typed input packing over ue.params.
-- unreal.call_pure(x, fn [, args]): calls a const or pure native function
--   (lua_read);
-- unreal.call(x, fn [, args]): calls any function, Blueprint ones too
--   (lua_write: it changes the game; say what it does before running it);
--   a function, parameter, struct member or enum value it lacks raises
--   with the closest names;
-- unreal.set(x, path, value): writes one reflected field path on an object
--   (lua_write: say what it changes before running it);
-- unreal.name_index(text): a name's {index, number} in the pool, or nil.
-- x: the object (a ref, its text, an address or an exact name); a class
-- only for a static function, which runs on its default object. fn: a function ref, or its name ('Name' or
-- 'Owner:Name') on x's class chain. args: by name ({A = 2, B = 3}) or in
-- parameter order ({2, 3}); a missing input is zero. Inputs pack from Lua
-- values: booleans, integers (range-checked), numbers, enums (a number or
-- a name), names (text), strings (FString inputs, UTF-8 to UTF-16LE),
-- objects (refs of the property's class; false or nil for none), classes
-- (deriving from the property's MetaClass), and structs (tables of members,
-- or a name for a lone-name struct such as a tag); texts, arrays, sets,
-- maps, delegates and interfaces are refused.
-- Returns the outputs {Name = value} (the return value and the non-const
-- reference parameters), decoded as unreal.get decodes them, and _left: the
-- by-value inputs a Blueprint function left holding memory the agent cannot
-- free (one leaked value each), when any.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem = ue, mem
local type, ipairs, pairs, next, error, pcall, tostring, tonumber =
  type, ipairs, pairs, next, error, pcall, tostring, tonumber
local mtype = math.type
local tconcat = table.concat
local sformat, spack, ssub, srep, sbyte, schar, slower, smatch =
  string.format, string.pack, string.sub, string.rep, string.byte, string.char, string.lower, string.match

local Parm, OutParm, ConstParm, ReturnParm, ReferenceParm = 0x80, 0x100, 0x2, 0x400, 0x8000000
local CastClass, FunctionStatic = 0x20, 0x2000
local MaxStructDepth = 4
local NameCacheMax = 256
local Ints = {
  Int8Property = {'<i1', -0x80, 0x7F}, Int16Property = {'<i2', -0x8000, 0x7FFF},
  IntProperty = {'<i4', -0x80000000, 0x7FFFFFFF}, Int64Property = {'<i8'},
  UInt16Property = {'<I2', 0, 0xFFFF}, UInt32Property = {'<I4', 0, 0xFFFFFFFF}, UInt64Property = {'<i8'},
}
local Pointers = {ObjectProperty = true, ClassProperty = true, ObjectPtrProperty = true, ClassPtrProperty = true}
local ClassKinds = {ClassProperty = true, ClassPtrProperty = true}

-- Whether the class (a ref) is base or derives from it.
local function derives(cls, base)
  local want, depth = ue.info(base).address, 0
  while cls and depth < 64 do
    if ue.info(cls).address == want then return true end
    cls, depth = ue.super(cls), depth + 1
  end
  return false
end

local function carried(flags)
  return (flags & ReturnParm) ~= 0 or ((flags & OutParm) ~= 0 and (flags & ConstParm) == 0)
end

-- A name's pool index and number ('Base' or 'Base_N'); cached for the session.
local names, cached = {}, 0
function U.name_index(text)
  if type(text) ~= 'string' or text == '' then return nil end
  local hit = names[text]
  if hit ~= nil then return hit or nil end
  local base, n = smatch(text, '^(.*)_(%d+)$')
  local found
  local cursor = 0
  while cursor and not found do
    local idx, txt
    -- 1024 a batch: a miss walks the whole pool, and a 4096 batch held a tick for most of its budget.
    idx, txt, cursor = ue.names(cursor, 1024)
    for i = 1, #txt do
      if txt[i] == text then found = {index = idx[i], number = 0} break end
      if base and txt[i] == base and #n < 10 and (#n == 1 or ssub(n, 1, 1) ~= '0') then
        found = found or {index = idx[i], number = tonumber(n) + 1}
      end
      if (i & 255) == 0 then P.breathe() end
    end
    P.breathe()
  end
  if cached >= NameCacheMax then names, cached = {}, 0 end
  names[text], cached = found or false, cached + 1
  return found
end

-- The function to call: a ref, or a name on x's class chain ('Owner:Name' picks one).
local function function_of(x, fn)
  if type(fn) ~= 'string' then return U.ref(fn) end
  local owner, name = smatch(fn, '^([^:]+):(.+)$')
  name = name or fn
  local owner_raw = owner and U.raw(owner)
  local lower = slower(name)
  local any
  local names = {}
  for _, f in ipairs(U.functions(x)) do
    if not owner or f.owner == owner or f.owner == owner_raw then
      if f.name == name then return f.fn end
      if not any and slower(f.name) == lower then any = f.fn end
      names[#names + 1] = f.name
    end
  end
  if any then return any end
  local list = {}
  for _, f in ipairs(U.functions(x)) do
    if not owner or f.owner == owner or f.owner == owner_raw then list[#list + 1] = f end
  end
  local shown = P.find_member(list, name)
  if shown then return shown.fn end
  error(sformat('unreal.call: no function %s on the class chain of %s%s', fn, ue.info(U.ref(x)).name,
                check.hint(name, names)), 3)
end

-- A class (any kind: its cast flags say so) runs only a static function, on
-- its default object: an instance function would read the template's fields,
-- not a live object's.
local function default_object(info, f, params)
  if (params.flags & FunctionStatic) == 0 then
    error(sformat('unreal.call: %s is a class and %s is no static function: give an instance (unreal.find{class = %q})',
                  info.name, ue.info(f).name, info.name), 4)
  end
  local cdo = mem.ptr(info.address + ue.layout().reflection.default_object)
  local d = cdo and ue.object(cdo)
  if not d then error(sformat('unreal.call: class %s has no default object', info.name), 4) end
  return d
end

local pack_value

-- A struct's bytes from a table of members (or a list in member order).
local function pack_struct(prop, value, name, depth, strings, base_offset)
  if depth >= MaxStructDepth then error(sformat('unreal.call: %s nests structs too deep to pack', name), 0) end
  local members = P.members(prop.struct)
  if #members == 1 and members[1].type == 'NameProperty' and type(value) == 'string' then
    return pack_value(members[1], value, name, depth + 1, strings, (base_offset or 0) + members[1].offset)
  end
  if type(value) ~= 'table' then
    error(sformat('unreal.call: %s is a %s struct: give a table of its members', name, ue.info(prop.struct).name), 0)
  end
  value = P.raw_keys(value, members)   -- members given by display name
  local bytes = srep('\0', prop.elem_size)
  local used = 0
  for i, m in ipairs(members) do
    local v = value[m.name]
    if v == nil then v = value[i] end
    if v ~= nil then
      used = used + 1
      local piece = pack_value(m, v, name .. '.' .. m.name, depth + 1, strings, (base_offset or 0) + m.offset)
      if m.type == 'BoolProperty' then
        local old = sbyte(bytes, m.offset + 1)
        piece = schar((old & ~m.mask) | sbyte(piece))
      end
      bytes = ssub(bytes, 1, m.offset) .. piece .. ssub(bytes, m.offset + #piece + 1)
    end
  end
  for key in pairs(value) do
    if type(key) == 'string' then
      local known, names = false, {}
      for i, m in ipairs(members) do
        known = known or m.name == key
        names[i] = m.name
      end
      if not known then error(sformat('unreal.call: %s has no member %s%s', name, key, check.hint(key, names)), 0) end
    end
  end
  return bytes
end

-- One value's bytes for a property (elem_size bytes; a bool: its byte with the mask set or clear).
function pack_value(prop, value, name, depth, strings, abs_offset)
  local t = prop.type
  if t == 'BoolProperty' then
    if type(value) ~= 'boolean' then error(sformat('unreal.call: %s takes true or false', name), 0) end
    local mask = prop.mask and prop.mask ~= 0 and prop.mask or 0xFF
    return schar(value and mask or 0)
  end
  local int = Ints[t]
  if int then
    if mtype(value) ~= 'integer' then error(sformat('unreal.call: %s takes an integer', name), 0) end
    if int[2] and (value < int[2] or value > int[3]) then error(sformat('unreal.call: %s is out of range for %s', name, t), 0) end
    return spack(int[1], value)
  end
  if t == 'FloatProperty' or t == 'DoubleProperty' then
    if type(value) ~= 'number' then error(sformat('unreal.call: %s takes a number', name), 0) end
    return spack(t == 'FloatProperty' and '<f' or '<d', value)
  end
  if t == 'ByteProperty' or t == 'EnumProperty' then
    local v = value
    if type(value) == 'string' then
      if not prop.enum then error(sformat('unreal.call: %s is a plain byte: give a number', name), 0) end
      v = nil
      local names = {}
      for i, e in ipairs(ue.enum(prop.enum)) do
        if e.name == value or smatch(e.name, '[^:]*$') == value or U.display(e.name) == value
           or U.display(smatch(e.name, '[^:]*$')) == value then
          v = e.value
          break
        end
        names[i] = smatch(e.name, '[^:]*$')
      end
      if v == nil then error(sformat('unreal.call: %s has no value named %s%s', name, value, check.hint(value, names)), 0) end
    end
    if mtype(v) ~= 'integer' then error(sformat('unreal.call: %s takes an integer or an enum name', name), 0) end
    local size = prop.inner and prop.inner.elem_size or prop.elem_size
    local fmt = ({[1] = '<I1', [2] = '<I2', [4] = '<I4', [8] = '<i8'})[size]
    if not fmt then error(sformat('unreal.call: %s is a %d-byte enum, which cannot be packed', name, size), 0) end
    if size < 8 and v < 0 then v = v + (1 << (8 * size)) end
    if size < 8 and (v < 0 or v >= (1 << (8 * size))) then error(sformat('unreal.call: %s is out of range', name), 0) end
    return spack(fmt, v)
  end
  if t == 'NameProperty' then
    local found = type(value) == 'table' and value.index and value or U.name_index(value)
    if not found then error(sformat('unreal.call: %s: the name pool has no name %s', name, tostring(value)), 0) end
    return spack('<i4i4', found.index, found.number or 0)
  end
  if t == 'StrProperty' then
    if not strings then
      error(sformat('unreal.set: cannot write %s (StrProperty) directly in memory', name), 0)
    end
    if value == nil or value == false or value == '' then return srep('\0', prop.elem_size) end
    if type(value) ~= 'string' then error(sformat('unreal.call: %s takes a string', name), 0) end
    strings[abs_offset] = value
    return srep('\0', prop.elem_size)
  end
  if Pointers[t] then
    if value == nil or value == false then return srep('\0', prop.elem_size) end
    local r = U.ref(value)
    local info = ue.info(r)
    if ClassKinds[t] then
      if (info.class_cast & CastClass) == 0 then
        error(sformat('unreal.call: %s takes a class; %s is an instance of %s', name, info.name, info.class_name), 0)
      end
      if not prop.meta_class or not derives(r, prop.meta_class) then
        error(sformat('unreal.call: %s takes a class deriving from %s; %s does not', name,
                      prop.meta_class and ue.info(prop.meta_class).name or '(unreadable)', info.name), 0)
      end
    elseif not prop.class or not derives(info.class, prop.class) then
      error(sformat('unreal.call: %s takes an object of class %s; %s is of class %s', name,
                    prop.class and ue.info(prop.class).name or '(unreadable)', info.name, info.class_name), 0)
    end
    return spack('<i8', info.address) .. srep('\0', prop.elem_size - 8)
  end
  if t == 'StructProperty' and prop.struct then return pack_struct(prop, value, name, depth, strings, abs_offset) end
  if t == 'InterfaceProperty' and (value == nil or value == false) then return srep('\0', prop.elem_size) end
  error(sformat('unreal.call: cannot pack %s (%s): only scalars, enums, names, strings, objects and plain structs', name, t), 0)
end

-- A proxy's inputs with every name and object name looked up, so its pack
-- (under P.atomic) walks neither the name pool nor the object table: name
-- text as its {index, number}, an object's name as its ref, inside structs
-- too. The walks breathe, so this runs before P.atomic. args stays as it
-- is; a changed table is a copy. A name the pool lacks raises here, as the
-- pack would (its miss cache may be wiped by then, and the pack would walk
-- again); an object name no object has raises as unreal.ref does. name: the
-- input's path for messages, as the pack names it.
local function missing_name(name, v)
  error(sformat('unreal.call: %s: the name pool has no name %s', name, tostring(v)), 0)
end
local function looked_up(prop, v, depth, name)
  local t = prop.type
  if t == 'NameProperty' then
    if type(v) == 'string' then return U.name_index(v) or missing_name(name, v) end
    return v
  end
  if Pointers[t] then
    if type(v) == 'string' then return U.ref(v) end
    return v
  end
  if t ~= 'StructProperty' or not prop.struct or depth >= MaxStructDepth then return v end
  local members = P.members(prop.struct)
  if #members == 1 and members[1].type == 'NameProperty' and type(v) == 'string' then
    return {[members[1].name] = U.name_index(v) or missing_name(name, v)}
  end
  if type(v) ~= 'table' then return v end
  local out
  for i, m in ipairs(members) do
    local key, item = m.name, v[m.name]
    if item == nil then key, item = i, v[i] end
    if item ~= nil then
      local new = looked_up(m, item, depth + 1, name .. '.' .. m.name)
      if new ~= item then
        if not out then
          out = {}
          for k, x in pairs(v) do out[k] = x end
        end
        out[key] = new
      end
    end
  end
  return out or v
end

function P.call_inputs(fn, args)
  if type(args) ~= 'table' then return args end
  local out
  for _, p in ipairs(ue.params(fn).params) do
    if (p.flags & ReturnParm) == 0 and p.dim == 1 then
      local v = args[p.name]
      if v ~= nil then
        local new = looked_up(p, v, 0, p.name)
        if new ~= v then
          if not out then
            out = {}
            for k, x in pairs(args) do out[k] = x end
          end
          out[p.name] = new
        end
      end
    end
  end
  return out or args
end

-- The parameters fn takes from a caller: every one but the return value and
-- the pure outputs (out, not by reference), which the call only fills.
local function takes(p)
  if (p.flags & ReturnParm) ~= 0 then return false end
  return (p.flags & OutParm) == 0 or (p.flags & ReferenceParm) ~= 0
end
P.takes_param = takes

-- 'A (IntProperty), B (StructProperty Vector)' of a parameter list.
local function described(list)
  local out = {}
  for i, p in ipairs(list) do
    out[i] = p.struct and sformat('%s (%s %s)', p.name, p.type, ue.info(p.struct).name) or sformat('%s (%s)', p.name, p.type)
  end
  return #out > 0 and tconcat(out, ', ') or 'none'
end

-- The block for fn's inputs from args, the parameters, and any FString inputs {[offset] = text}.
-- strict (a proxy's call): args by name only, and every input it takes given.
local function block_of(fn, args, strict)
  local params = ue.params(fn)
  local block = srep('\0', params.parms_size)
  local strings = {}
  local inputs = {}
  for _, p in ipairs(params.params) do
    if (p.flags & ReturnParm) == 0 then inputs[#inputs + 1] = p end
  end
  args = args or {}
  if type(args) ~= 'table' then args = {args} end
  if P.names_map then   -- inputs given by display name (an entry may name the function as their owner)
    local fn_name = ue.info(fn).name
    for _, p in ipairs(inputs) do p.owner = fn_name end
    args = P.raw_keys(args, inputs)
  end
  local where = strict and strict.where or 'unreal.call'
  for key in pairs(args) do
    if type(key) == 'string' then
      local known = false
      for _, p in ipairs(inputs) do known = known or p.name == key end
      if not known then
        local plain = {}
        for i, p in ipairs(inputs) do plain[i] = p.name end
        if strict then
          error(sformat('%s: %s takes no input %s%s; its inputs: %s', where, ue.info(fn).name, key, check.hint(key, plain),
                        described(inputs)), 3)
        end
        error(sformat('unreal.call: %s takes no parameter %s%s; its inputs in order: %s (give them by position, {a, b}, '
                      .. 'where a name differs)', ue.info(fn).name, key, check.hint(key, plain), described(inputs)), 3)
      end
    elseif strict then
      error(sformat('%s: %s takes its inputs by name, {Name = value}; its inputs: %s', where, ue.info(fn).name,
                    described(inputs)), 3)
    elseif mtype(key) ~= 'integer' or key < 1 or key > #inputs then
      error(sformat('unreal.call: %s takes %d inputs', ue.info(fn).name, #inputs), 3)
    end
  end
  if strict then
    local missing, given = {}, {}
    for _, p in ipairs(inputs) do
      if takes(p) then given[#given + 1] = p end
      if takes(p) and args[p.name] == nil then missing[#missing + 1] = p end
    end
    if #missing > 0 then
      error(sformat('%s: %s needs every input; missing %s (its inputs: %s; a world context is never filled in: pass the '
                    .. 'world)', where, ue.info(fn).name, described(missing), described(given)), 3)
    end
  end
  for i, p in ipairs(inputs) do
    local v = args[p.name]
    if v == nil and not strict then v = args[i] end
    if v ~= nil then
      if p.dim ~= 1 then error(sformat('unreal.call: %s is a static array, which cannot be packed', p.name), 3) end
      local ok, piece = pcall(pack_value, p, v, p.name, 0, strings, p.offset)
      if not ok then error(piece, 3) end
      block = ssub(block, 1, p.offset) .. piece .. ssub(block, p.offset + #piece + 1)
    end
  end
  return block, params, next(strings) and strings or nil
end

-- A call without the entry step (P.enter): target a ref, f a function ref;
-- the outputs {Name = value, _left}, and with strict (a proxy's call, run
-- under P.atomic, so nothing in it yields; its inputs went through
-- P.call_inputs first) the parameters too. One value
-- otherwise, and tail-called, so its errors name the caller's line.
function P.call_core(op, target, f, args, strict)
  local info = ue.info(target)
  local block, params, strings = block_of(f, args, strict)
  if (info.class_cast & CastClass) ~= 0 then target = default_object(info, f, params) end
  local out, left = op(target, f, block, strings)
  local result, ctx = {_left = left}, P.context()
  for _, p in ipairs(params.params) do
    if carried(p.flags) then
      result[p.name] = P.decode(p, ssub(out, p.offset + 1, p.offset + p.size), ctx, 0, 0)
    end
  end
  if strict then return result, params end
  return result
end

local function call_with(op, x, fn, args)
  P.enter()
  local target = U.ref(x)
  return P.call_core(op, target, function_of(target, fn), args)
end

function U.call_pure(x, fn, args) return call_with(ue.call_pure, x, fn, args) end
function U.call(x, fn, args) return call_with(ue.call, x, fn, args) end

-- unreal.set(x, path, value): reflective property write (lua_write only).
function U.set(x, path, value)
  P.enter()
  if type(path) ~= 'string' or path == '' then error('unreal.set: give a field path', 2) end
  P.instance(x)
  local ctx = P.context()
  local prop, at, holder, base = P.resolve(x, path, ctx.memo, ctx)
  if prop.dim ~= 1 then error(sformat('unreal.set: %s is a static array; index an element', path), 2) end
  local ok, piece = pcall(pack_value, prop, value, path, 0, nil, 0)
  if not ok then error(piece, 2) end
  local old = mem.read(at, #piece)
  if prop.type == 'BoolProperty' then
    local mask = prop.mask and prop.mask ~= 0 and prop.mask or 0xFF
    piece = schar((sbyte(old) & ~mask) | sbyte(piece))
  end
  mem.write{at, piece, expect = old}
  return P.value_at(prop, at, holder, base, ctx)
end
