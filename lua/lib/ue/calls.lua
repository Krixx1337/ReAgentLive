-- calls.lua: engine calls and reflective writes for the ue library (unreal.*),
-- typed input packing over ue.params.
-- unreal.call_pure(x, fn [, args]): calls a const or pure native function
--   (lua_read);
-- unreal.call(x, fn [, args]): calls any function, Blueprint ones too
--   (lua_write: it changes the game; say what it does before running it);
--   a function, parameter, struct member or enum value it lacks raises
--   with the closest names;
-- unreal.set(x, path, value): writes one reflected field path on an object
--   (lua_write: say what it changes before running it); an array takes a
--   Lua list (or an array a proxy read) as its whole new content;
-- unreal.add(x, path, value): appends value to the array at path, returns
--   its new count; unreal.remove(x, path [, value]): removes every element
--   equal to value, or with no value the element path indexes
--   ('Items[3]'), returns removed, count; unreal.unique(x, path): keeps the
--   first of each equal element, returns removed, count. Element shapes:
--   those describe('ue.array_set') lists, and no others (an array or
--   string member given empty: left out, {} or ''); a refusal names the
--   member that fails and why. Plain elements (structs the engine marks
--   no-destructor and zero-constructed among them; a rewritten struct
--   keeps its unreflected bytes) within the array's capacity are written in
--   place; past it (set, add), and the others always, the engine copies the
--   whole new content in (op ue.array_set) on its own allocator, sized as it
--   likes (at least the count): many single adds past capacity may copy as
--   many times, so set a long list once. Only an object's own array field
--   grows (or takes non-plain elements), not one inside a struct or another
--   container. The lookups
--   before the write (names, objects by name) may yield; the write itself
--   runs on one tick;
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
-- reference parameters), decoded as unreal.get decodes them (a string
-- output: its text, its memory then freed by the engine; an output owning
-- other memory, such as an array or a text, refuses the call), and _left:
-- the by-value inputs a Blueprint function left holding memory the agent
-- cannot free (one leaked value each), when any.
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
local sformat, spack, sunpack, ssub, srep, sbyte, schar, slower, smatch =
  string.format, string.pack, string.unpack, string.sub, string.rep, string.byte, string.char, string.lower, string.match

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
      local piece = pack_value(m, v, name .. '.' .. P.member_label(m, members), depth + 1, strings,
                               (base_offset or 0) + m.offset)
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

-- strings when packing an array's elements (element below): an FString or
-- array inside one packs only empty, as zero bytes (an empty one owns
-- nothing; the engine's copy makes it its own).
local Element = {}

-- A Lua value that stands for an empty array or string: nil, false, '', {},
-- or a read array ({count = 0}).
local function empty_value(v)
  if v == nil or v == false or v == '' then return true end
  if type(v) ~= 'table' then return false end
  local meta = getmetatable(v)
  if meta and meta.__frozen then v = meta.__encode end
  if v.count ~= nil then return v.count == 0 end
  return next(v) == nil
end

-- One value's bytes for a property (elem_size bytes; a bool: its byte with the mask set or clear).
function pack_value(prop, value, name, depth, strings, abs_offset)
  local t = prop.type
  if strings == Element and (t == 'StrProperty' or t == 'ArrayProperty') then
    if not empty_value(value) then
      error(sformat('unreal.call: %s (%s) owns memory: an array element takes it only empty (leave it out, or give '
                    .. "{} or '')", name, t), 0)
    end
    return srep('\0', prop.elem_size)
  end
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
      local new = looked_up(m, item, depth + 1, name .. '.' .. P.member_label(m, members))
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

-- A call's outputs {Name = value, _left}, decoded from its block on one tick.
local function outputs(params, out, left, texts)
  local result, ctx = {_left = left}, P.context()
  for _, p in ipairs(params.params) do
    if carried(p.flags) then
      local text = texts and texts[p.offset]
      if text ~= nil and p.type == 'StrProperty' then result[p.name] = text
      else result[p.name] = P.decode(p, ssub(out, p.offset + 1, p.offset + p.size), ctx, 0, 0) end
    end
  end
  return result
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
  local out, left, texts = op(target, f, block, strings)
  local result = P.one_value(outputs, params, out, left, texts)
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

-- A pack's error as the writing function's own (pack_value names unreal.call).
local function as_write(err, where)
  return (tostring(err):gsub('^unreal%.call: ', where .. ': ', 1))
end

-- Arrays (unreal.set of a whole array, add, remove, unique): element bytes
-- packed from Lua values, then written in the array's own buffer within
-- its capacity, or copied in by the engine past it (ue.array_set). Plain
-- elements: nothing in them owns memory, so overwriting or dropping one
-- frees nothing and leaks nothing. A struct is plain only when the engine
-- says so (its property's no-destructor flag, and zero-constructed or plain
-- old data): its reflected members alone cannot show unreflected fields
-- that own memory. Owning elements (owning_refusal) always go through the
-- engine's copy, which frees the old ones itself. A struct the engine
-- never destroys (no_destructor) owns nothing, unreflected bytes included:
-- it goes through the engine's copy too, since zero need not be its value.
local MaxArrayBytes = 1 << 20
local ZeroConstructor, PlainOldData, NoDestructor = 0x200, 0x40000000, 0x1000000000
local PlainTypes = {BoolProperty = true, ByteProperty = true, EnumProperty = true, NameProperty = true,
                    FloatProperty = true, DoubleProperty = true}
for t in pairs(Ints) do PlainTypes[t] = true end
for t in pairs(Pointers) do PlainTypes[t] = true end
local function plain_element(prop, depth)
  if PlainTypes[prop.type] then return true end
  if prop.type ~= 'StructProperty' or not prop.struct or depth >= MaxStructDepth then return false end
  local flags = prop.flags or 0
  if (flags & NoDestructor) == 0 or (flags & (ZeroConstructor | PlainOldData)) == 0 then return false end
  for _, m in ipairs(P.members(prop.struct)) do
    if not plain_element(m, depth + 1) then return false end
  end
  return true
end

-- A struct the engine never destroys (its property's no-destructor flag),
-- members plain or such structs: whatever its unreflected bytes hold, it
-- owns nothing (a destroy frees nothing), so the engine's copy of it frees
-- and duplicates nothing either. Not zero-constructed: zero may be no
-- value of it, so it is never written in place.
local function no_destructor(prop, depth)
  if prop.type ~= 'StructProperty' or not prop.struct or depth >= MaxStructDepth then return false end
  if ((prop.flags or 0) & NoDestructor) == 0 then return false end
  for _, m in ipairs(P.members(prop.struct)) do
    if not (plain_element(m, depth + 1) or ((m.dim or 1) == 1 and no_destructor(m, depth + 1))) then return false end
  end
  return true
end

-- Why the engine's copy (ue.array_set, the same rule) cannot take struct
-- elements of prop, named path: nil when it can. It takes a struct
-- owning memory only through arrays and strings (zero bytes: an empty
-- one), beside plain members, no-destructor structs or such structs, with
-- every 8-aligned qword a reflected member (no unreflected pointer can sit
-- there), or a no-destructor struct itself. The engine destroys the old
-- elements; the new ones' containers are given empty.
local function owning_refusal(prop, path, depth)
  if prop.type ~= 'StructProperty' then return sformat('%s is a %s', path, tostring(prop.type)) end
  if not prop.struct then return sformat('%s is a struct of no readable type or size', path) end
  if depth >= MaxStructDepth then return sformat('%s nests structs too deep to check', path) end
  if no_destructor(prop, depth) then return nil end
  local members, covered = P.members(prop.struct), {}
  if #members == 0 then
    return sformat('%s has no reflected members and the engine runs its destructor (no NoDestructor flag)', path)
  end
  for _, m in ipairs(members) do
    local at = path .. '.' .. P.member_label(m, members)
    local container = (m.type == 'ArrayProperty' or m.type == 'StrProperty') and m.elem_size == 16
    if not (container or plain_element(m, depth + 1) or ((m.dim or 1) == 1 and no_destructor(m, depth + 1))) then
      if (m.dim or 1) ~= 1 then
        return sformat('%s is a static array of %s, which own memory', at, tostring(m.type))
      end
      local why = owning_refusal(m, at, depth + 1)
      if why then return why end
    end
    for byte = m.offset, m.offset + m.size - 1 do covered[byte // 8] = true end
  end
  for q = 0, prop.elem_size // 8 - 1 do
    if not covered[q] then
      return sformat('%s has no reflected member at +0x%x (8 bytes where an unreflected pointer owning memory '
                     .. 'could sit) and the engine runs its destructor (no NoDestructor flag)', path, q * 8)
    end
  end
  return nil
end

-- A packed element laid over base (the element's bytes in memory): the
-- reflected members from piece, everything else (unreflected fields,
-- padding) from base. Not a struct: piece.
local function overlay(prop, piece, base, depth)
  if prop.type ~= 'StructProperty' or not prop.struct or depth >= MaxStructDepth then return piece end
  local out = base
  for _, m in ipairs(P.members(prop.struct)) do
    local from, to = m.offset + 1, m.offset + m.size
    local new = ssub(piece, from, to)
    if m.type == 'BoolProperty' then
      local mask = m.mask and m.mask ~= 0 and m.mask or 0xFF
      new = schar((sbyte(out, from) & ~mask) | (sbyte(piece, from) & mask))
    elseif m.type == 'StructProperty' then
      new = overlay(m, new, ssub(out, from, to), depth + 1)
    end
    out = ssub(out, 1, from - 1) .. new .. ssub(out, to + 1)
  end
  return out
end

-- The array at path on x: its property, the address of its TArray, the
-- element size, and how it grows: {ref, name, offset, owning} when it is
-- the own field of the object holding it (x, or the object a pointer on the
-- path leads to; its address that object's plus the field's offset), or
-- nil; raises naming where for anything else.
local function array_at(x, path, where)
  if type(path) ~= 'string' or path == '' then error(where .. ': give a field path', 3) end
  local ctx = P.context()
  local prop, at, holder, base = P.resolve(x, path, ctx.memo)
  if prop.type ~= 'ArrayProperty' then
    error(sformat('%s: %s is a %s, not an array: only array fields are supported (not maps, sets or others)',
                  where, path, tostring(prop.type)), 3)
  end
  if (prop.dim or 1) ~= 1 then
    error(sformat('%s: %s is a static array of %d arrays, which is not supported', where, path, prop.dim), 3)
  end
  local inner = prop.inner
  if not inner then error(sformat("%s: %s's element property does not read", where, path), 3) end
  if (inner.dim or 1) ~= 1 or (inner.elem_size or 0) <= 0 then
    error(sformat('%s: %s holds %s elements of %d bytes in %d slots, which are not supported (an element must be '
                  .. 'one sized value)', where, path, tostring(inner.type), inner.elem_size or 0, inner.dim or 1), 3)
  end
  local owning = not plain_element(inner, 0)
  local why = owning and owning_refusal(inner, path .. '[]', 0)
  if why then
    error(sformat('%s: %s holds %s elements, which are not supported: %s. Supported: numbers, bools, enums, '
                  .. 'names, objects, classes, structs the engine never destroys, and structs owning memory only '
                  .. 'through arrays and strings given empty', where, path, inner.type, why), 3)
  end
  local grow = holder and prop.offset and at == base + prop.offset and {holder, prop.name, prop.offset, owning} or nil
  if owning and not grow then
    error(sformat("%s: %s holds %s elements, which own memory: only an object's own array field takes them "
                  .. "(through the engine's copy), not one inside a struct or another container", where, path,
                  inner.type), 3)
  end
  return prop, at, inner.elem_size, grow
end

-- A value with its names and object names looked up (this may walk, and
-- yield), so its pack under P.atomic walks nothing.
local function looked(prop, value, path, where)
  local ok, out = pcall(looked_up, prop, value, 0, path)
  if not ok then error(as_write(out, where), 0) end
  return out
end

-- The first array or string in an owning element's bytes (piece) that is
-- not empty: its member path under name, or nil.
local function filled_container(prop, piece, name, depth)
  if prop.type ~= 'StructProperty' or not prop.struct or depth >= MaxStructDepth then return nil end
  local members = P.members(prop.struct)
  for _, m in ipairs(members) do
    local at = name .. '.' .. P.member_label(m, members)
    if (m.type == 'ArrayProperty' or m.type == 'StrProperty') and m.elem_size == 16 then
      if ssub(piece, m.offset + 1, m.offset + m.size) ~= srep('\0', m.size) then return at end
    elseif m.type == 'StructProperty' then
      local inner = filled_container(m, ssub(piece, m.offset + 1, m.offset + m.size), at, depth + 1)
      if inner then return inner end
    end
  end
  return nil
end

-- add, remove and unique on owning elements send the kept elements again
-- (the engine's copy), which takes their arrays and strings only empty.
local function check_resent(inner, piece, path, i, where)
  local filled = filled_container(inner, piece, sformat('%s[%d]', path, i), 0)
  if filled then
    error(sformat("%s: %s is not empty: %s sends the existing elements of %s again through the engine's copy, "
                  .. 'which takes their arrays and strings only empty. unreal.set of the whole array would drop '
                  .. "every element's arrays and strings (their existing contents lost), so only use it when "
                  .. 'that is meant', where, filled, where, path), 0)
  end
end

-- One element's bytes from a Lua value.
local function element(inner, value, path, where)
  local ok, piece = pcall(pack_value, inner, value, path, 0, Element, 0)
  if not ok then error(as_write(piece, where), 0) end
  if #piece < inner.elem_size then piece = piece .. srep('\0', inner.elem_size - #piece) end
  return piece
end

-- The array's header and its elements' bytes now.
local function array_now(at, size, path, where)
  local header = mem.read(at, 16)
  local data, num, max = sunpack('<i8i4i4', header)
  if num < 0 or max < num or (num > 0 and data == 0) then
    error(sformat('%s: %s does not hold a valid array header', where, path), 0)
  end
  if num * size > MaxArrayBytes then error(sformat('%s: %s holds %d elements: too many to rewrite', where, path, num), 0) end
  return header, data, num, max, num > 0 and mem.read(data, num * size) or ''
end

-- Writes the elements (bytes) into the array's buffer, then its count;
-- each write checks the bytes it replaces are still what was read. Past its
-- capacity, or for owning elements, the engine copies them in instead
-- (grow: array_at's).
local function array_write(at, size, header, data, num, max, bytes, path, where, grow)
  local count = #bytes // size
  if grow and grow[4] then return ue.array_set(grow[1], grow[2], grow[3], bytes) end
  if count > max then
    if not grow then
      error(sformat('%s: %s has room for %d elements (its capacity) and holds %d; %d do not fit, and only an '
                    .. "object's own array field grows, not one inside a struct or another container",
                    where, path, max, num, count), 0)
    end
    return ue.array_set(grow[1], grow[2], grow[3], bytes)
  end
  if count > 0 then
    local old = mem.read(data, #bytes)
    if old ~= bytes then mem.write{data, bytes, expect = old} end
  end
  if count ~= num then mem.write{at + 8, spack('<i4', count), expect = ssub(header, 9, 12)} end
  return count
end

-- A Lua list, or the rows of an array a proxy or get read.
local function list_of(value, where)
  local meta = type(value) == 'table' and getmetatable(value)
  if meta and meta.__frozen then value = meta.__encode end
  if type(value) ~= 'table' or (meta and meta.__proxy) then error(where .. ': an array takes a list of its elements', 0) end
  if type(value.rows) == 'table' then value = value.rows end
  return value
end

-- Every write below runs in two steps. First what may walk or yield: the
-- path resolved once to learn its property, and the values' names and
-- object names looked up. Then, under P.atomic (nothing yields), the path
-- resolved again (its object's ref checked again), the values packed, the
-- array's header read and the bytes written: no address read before a
-- yield is ever written after it.
local function set_array(x, path, value)
  local prop = array_at(x, path, 'unreal.set')
  local list, values = list_of(value, 'unreal.set'), {}
  for i, v in ipairs(list) do values[i] = looked(prop.inner, v, sformat('%s[%d]', path, i - 1), 'unreal.set') end
  P.atomic(function()
    local now, at, size, grow = array_at(x, path, 'unreal.set')
    local inner, pieces = now.inner, {}
    local header, data, num, max, raw = array_now(at, size, path, 'unreal.set')
    for i, v in ipairs(values) do
      local piece = element(inner, v, sformat('%s[%d]', path, i - 1), 'unreal.set')
      -- A rewritten element keeps its unreflected bytes.
      if i <= num then piece = overlay(inner, piece, ssub(raw, (i - 1) * size + 1, i * size), 0) end
      pieces[i] = piece
    end
    array_write(at, size, header, data, num, max, tconcat(pieces), path, 'unreal.set', grow)
  end)
  return U.get(x, path)
end

-- unreal.set(x, path, value): reflective property write (lua_write only).
function U.set(x, path, value)
  P.enter()
  if type(path) ~= 'string' or path == '' then error('unreal.set: give a field path', 2) end
  P.instance(x)
  local ctx = P.context()
  local prop = P.resolve(x, path, ctx.memo)
  if prop.dim ~= 1 then error(sformat('unreal.set: %s is a static array; index an element', path), 2) end
  if prop.type == 'ArrayProperty' then
    local ok, out = pcall(set_array, x, path, value)
    if not ok then error(out, 2) end
    return out
  end
  local ok, v = pcall(looked, prop, value, path, 'unreal.set')
  if not ok then error(v, 2) end
  local done, why = pcall(P.atomic, function()
    local now, at = P.resolve(x, path, ctx.memo)
    local packed, piece = pcall(pack_value, now, v, path, 0, nil, 0)
    if not packed then error(as_write(piece, 'unreal.set'), 0) end
    local old = mem.read(at, #piece)
    if now.type == 'BoolProperty' then
      local mask = now.mask and now.mask ~= 0 and now.mask or 0xFF
      piece = schar((sbyte(old) & ~mask) | sbyte(piece))
    end
    mem.write{at, piece, expect = old}
  end)
  if not done then error(why, 2) end
  return P.get_one(x, path, ctx.memo)  -- resolved again and read on one tick
end

-- unreal.add(x, path, value): appends one element; the array's new count.
function U.add(x, path, value)
  P.enter()
  local ok, count = pcall(function()
    local prop = array_at(x, path, 'unreal.add')
    local v = looked(prop.inner, value, path, 'unreal.add')
    return P.atomic(function()
      local now, at, size, grow = array_at(x, path, 'unreal.add')
      local piece = element(now.inner, v, path, 'unreal.add')
      local header, data, num, max, raw = array_now(at, size, path, 'unreal.add')
      if grow and grow[4] then
        for i = 0, num - 1 do check_resent(now.inner, ssub(raw, i * size + 1, (i + 1) * size), path, i, 'unreal.add') end
      end
      return array_write(at, size, header, data, num, max, raw .. piece, path, 'unreal.add', grow)
    end)
  end)
  if not ok then error(count, 2) end
  return count
end

-- The elements of raw (size bytes each) kept by keep(piece, i), joined, and
-- how many were dropped. check: owning elements (grow[4]) are sent again,
-- each kept one checked (check_resent).
local function filtered(raw, size, keep, check)
  local out, dropped = {}, 0
  for i = 0, #raw // size - 1 do
    local piece = ssub(raw, i * size + 1, (i + 1) * size)
    if keep(piece, i) then
      if check then check(piece, i) end
      out[#out + 1] = piece
    else
      dropped = dropped + 1
    end
  end
  return tconcat(out), dropped
end

-- unreal.remove(x, path, value): every element equal to value (an object:
-- the same object; a struct: its reflected members); with no value, path
-- ends in the index to remove ('Items[3]'). Returns removed, the array's
-- new count.
function U.remove(x, path, value)
  P.enter()
  local ok, removed, count = pcall(function()
    local index
    if value == nil then
      local base, i = smatch(type(path) == 'string' and path or '', '^(.*)%[(%d+)%]$')
      if not base then
        error("unreal.remove: give the value to remove, or index the element in the path ('Items[3]')", 0)
      end
      path, index = base, tonumber(i)
    end
    local prop = array_at(x, path, 'unreal.remove')
    local v = value ~= nil and looked(prop.inner, value, path, 'unreal.remove')
    return P.atomic(function()
      local now, at, size, grow = array_at(x, path, 'unreal.remove')
      local inner = now.inner
      local piece = value ~= nil and element(inner, v, path, 'unreal.remove')
      local header, data, num, max, raw = array_now(at, size, path, 'unreal.remove')
      if index and index >= num then error(sformat('unreal.remove: %s has %d elements', path, num), 0) end
      local kept, dropped = filtered(raw, size, function(p, i)
        if index then return i ~= index end
        return overlay(inner, piece, p, 0) ~= p
      end, grow and grow[4] and function(p, i) check_resent(inner, p, path, i, 'unreal.remove') end)
      return dropped, array_write(at, size, header, data, num, max, kept, path, 'unreal.remove', grow)
    end)
  end)
  if not ok then error(removed, 2) end
  return removed, count
end

-- unreal.unique(x, path): keeps the first of each equal element, in order. Returns removed, the new count.
function U.unique(x, path)
  P.enter()
  local ok, removed, count = pcall(function()
    array_at(x, path, 'unreal.unique')
    return P.atomic(function()
      local now, at, size, grow = array_at(x, path, 'unreal.unique')
      local header, data, num, max, raw = array_now(at, size, path, 'unreal.unique')
      local seen = {}
      local kept, dropped = filtered(raw, size, function(p)
        if seen[p] then return false end
        seen[p] = true
        return true
      end, grow and grow[4] and function(p, i) check_resent(now.inner, p, path, i, 'unreal.unique') end)
      return dropped, array_write(at, size, header, data, num, max, kept, path, 'unreal.unique', grow)
    end)
  end)
  if not ok then error(removed, 2) end
  return removed, count
end
