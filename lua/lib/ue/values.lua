-- values.lua: reflected values for the ue library (unreal.*), the native console
-- decoder in Lua.
-- unreal.get(x [, path | {paths}] [, opts]): one value at a path
--   ('Field', 'A.B', 'Items[2].Count'; object pointers are followed), a
--   table of path = value for a list, or every field of the object; a
--   field it lacks raises with the closest names; a function object (no
--   path) gives {name, owner, flags, parms_size, return_offset?, exec
--   ({rva, module?}), params (each with out or ret when it is one)};
-- unreal.entries(x, path [, first [, n [, opts]]]): one page of an array, set
--   or map, n (256) rows from first; arrays, sets and maps nested in a row
--   show opts.elements (16) each, as get's do;
-- unreal.array_bytes(x, path): a whole array's elements as one string of
--   bytes, then count and element size (one read; unpack at unreal.field's
--   offsets): the cheap way to scan every element;
-- unreal.decode(prop, bytes [, opts]): a value from its bytes, as ue.props
--   describes it.
-- opts: elements (elements shown per array, set or map: default 16, at most
-- 256), nonzero (leave out zero fields, at every struct level: 0, false, nil,
-- empty text or tables, raw bytes all zero, structs of zero members; array,
-- set and map elements stay, their struct members pruned).
-- Values: numbers, booleans, strings (FString as UTF-8, FName as Name or
-- Name_N), objects as {ref, name, class} (a null one, and an empty soft
-- pointer, as false), weak pointers that are gone as
-- {index, serial, gone = true}, soft pointers as {path, object} (object only
-- when the loaded object is the one path names; a weak part naming another
-- object, a stale or reused index, gives mismatch instead), structs as
-- {Member = value} (a lone FName struct, such as a gameplay tag, as its
-- name; a tag container as its list of tags), arrays, sets and maps as
-- {count, rows, truncated?} (a map's rows {key, value}), anything else as
-- {hex, byte_count, truncated}; a UInt64 past 2^63 as its decimal text; an
-- FText as its display string through ue.text, read at its address in the
-- same step ({text = false, error} when the engine cannot make one, or for
-- bytes that were not read from memory); a delegate as {object, fn} (the
-- bound object as a weak pointer reads, the function's name; false when
-- unbound), a multicast one as {count, bound = {{object, fn}, ...},
-- truncated?} (its invocation list, elements at most), a sparse multicast
-- one as {sparse = true, bound} (its list lives in engine storage).
-- A decoded struct also indexes by a host's readable member names (those its
-- chunk mentions: names.lua), so last.rows[1].row.Readable finds the raw
-- key; its keys (pairs) stay the raw ones.
-- A path steps into an FInstancedStruct's payload: 'Item.value.Field' or
-- 'Item.Field'.
-- get with no path on a DataTable adds RowMap {native, count, read}: its
-- rows are no reflected field; unreal.rows reads them.
-- Soft pointers are in values_soft.lua; path steps and resolution in
-- values_path.lua (both load after this file and fill P).
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem, rl = ue, mem, rl
local type, ipairs, pairs, error, pcall, tostring, tonumber, next = type, ipairs, pairs, error, pcall, tostring, tonumber, next
local mtype, mmin, mmax = math.type, math.min, math.max
local sformat, sunpack, sbyte, schar, ssub, slower, smatch, sgmatch, srep, sgsub =
  string.format, string.unpack, string.byte, string.char, string.sub, string.lower, string.match, string.gmatch,
  string.rep, string.gsub
local sfind = string.find
local tconcat, tinsert = table.concat, table.insert

local MaxDepth = 3        -- arrays inside arrays
local MaxStructs = 6      -- structs inside structs (a widget style's brush colors sit five deep)
local MaxElements = 256
local DefaultElements = 16
local MaxStringChars = 4096
local MaxReadBytes = 16 << 20  -- element reads in one call
local MaxArrayBytes = 8 << 20  -- unreal.array_bytes: one string, under a session's 12 MiB soft cap

-- Scalar types: their unpack format and size.
local Scalars = {
  Int8Property = {'<i1', 1}, Int16Property = {'<i2', 2}, IntProperty = {'<i4', 4}, Int64Property = {'<i8', 8},
  UInt16Property = {'<I2', 2}, UInt32Property = {'<I4', 4}, UInt64Property = {'<i8', 8},
  FloatProperty = {'<f', 4}, DoubleProperty = {'<d', 8},
}
local Unsigned = {[1] = '<I1', [2] = '<I2', [4] = '<I4', [8] = '<i8'}
local Pointers = {ObjectProperty = true, ClassProperty = true, ObjectPtrProperty = true, ClassPtrProperty = true}
P.Pointers = Pointers

-- The hex values whose bytes are all zero (shown or not), for nonzero.
local Zeroed = setmetatable({}, {__mode = 'k'})
local zero  -- below: whether a decoded value is zero, for nonzero

-- A decoded struct's metatable per member list: a display name the host's
-- names give (P.find_member, names.lua) reads the raw key's value.
local Readable = setmetatable({}, {__mode = 'k'})
local function readable(out, members)
  local mt = Readable[members]
  if not mt then
    mt = {__index = function(tbl, key)
      local p = type(key) == 'string' and P.find_field(members, key)
      if p then return rawget(tbl, p.name) end
    end}
    Readable[members] = mt
  end
  return setmetatable(out, mt)
end

-- A value reads whole on one tick: nothing in a path's resolve or a
-- decode yields, so what it reads is one frame's and nothing is checked
-- again. The one lookup that would yield (FSoftObjectPath's layout, found
-- by a walk of the object table: values_soft.lua) raises NeedSoft inside a
-- value instead; P.one_value then looks it up, between values, and runs
-- the read again from its start (its resolve checks its object again).
-- The run again still defers: a layout whose struct went away in between
-- raises LayoutGone instead of walking inside the value. Outside
-- P.one_value (a proxy's read, which warms it before P.atomic) the lookup
-- runs where it is met.
local NeedSoft = "unreal: a soft pointer needs FSoftObjectPath's layout first (looked up between values)"
P.NeedSoft = NeedSoft
-- First runs in progress per thread (NeedSoft is raised, not looked up);
-- keyed by thread, so a killed call leaves nothing set.
local deferring = setmetatable({}, {__mode = 'k'})
local running = coroutine.running
function P.deferring()
  return deferring[running()] ~= nil
end
local LayoutGone = "unreal: FSoftObjectPath's struct went away while the value was read; read it again"
local function settle(co, depth, ok, ...)
  deferring[co] = depth > 0 and depth or nil
  if ok then return ... end
  local why = ...
  error(why == NeedSoft and LayoutGone or why, 0)
end
local function again(co, depth, fn, args, ok, ...)
  if ok or ... ~= NeedSoft then return settle(co, depth, ok, ...) end
  local found, why = pcall(P.soft_layout)
  if not found then return settle(co, depth, false, why) end
  return settle(co, depth, pcall(fn, table.unpack(args, 1, args.n)))
end
function P.one_value(fn, ...)
  local co = running()
  local depth = deferring[co] or 0
  deferring[co] = depth + 1
  return again(co, depth, fn, table.pack(...), pcall(fn, ...))
end

local function hex(bytes)
  local shown = {}
  for i = 1, mmin(#bytes, 16) do shown[i] = sformat('%02x', sbyte(bytes, i)) end
  local text = tconcat(shown, ' ')
  local out = {hex = text, byte_count = #bytes, truncated = #bytes > 16}
  if not string.find(bytes, '[^\0]') then Zeroed[out] = true end
  return out
end

-- UTF-16LE to UTF-8 (lone surrogates become U+FFFD). A value reads whole
-- on one tick, so this runs in C where it can: one gsub over the code
-- units, each looked up in Units (filled on a miss, at most UnitsKept
-- kept, so a session's memory stays small). Text with surrogates (outside
-- the BMP) goes a character at a time into one kept table instead (this
-- never yields, so nothing else uses it meanwhile; one-character strings
-- are interned). A string per character made a page of long strings pass
-- the session's soft memory cap within one tick.
local function encode(c)
  if c < 0x80 then return schar(c) end
  if c < 0x800 then return schar(0xC0 | (c >> 6), 0x80 | (c & 0x3F)) end
  if c < 0x10000 then return schar(0xE0 | (c >> 12), 0x80 | ((c >> 6) & 0x3F), 0x80 | (c & 0x3F)) end
  return schar(0xF0 | (c >> 18), 0x80 | ((c >> 12) & 0x3F), 0x80 | ((c >> 6) & 0x3F), 0x80 | (c & 0x3F))
end
local UnitsKept = 4096
local kept, surrogate = 0, false
local Units = setmetatable({}, {__index = function(units, pair)
  local c = sunpack('<I2', pair)
  if c >= 0xD800 and c <= 0xDFFF then
    surrogate = true
    return ''
  end
  local text = encode(c)
  if kept < UnitsKept then
    kept = kept + 1
    rawset(units, pair, text)
  end
  return text
end})
local pieces = {}
local function utf8_of(bytes)
  local n = #bytes - #bytes % 2
  if n < #bytes then bytes = ssub(bytes, 1, n) end
  surrogate = false
  local text = sgsub(bytes, '..', Units)
  if not surrogate then return text end
  local i, k = 1, 0
  while i <= n do
    local c = sunpack('<I2', bytes, i)
    i = i + 2
    if c >= 0xD800 and c <= 0xDBFF and i <= n then
      local low = sunpack('<I2', bytes, i)
      if low >= 0xDC00 and low <= 0xDFFF then
        c = 0x10000 + ((c - 0xD800) << 10) + (low - 0xDC00)
        i = i + 2
      else
        c = 0xFFFD
      end
    elseif c >= 0xD800 and c <= 0xDFFF then
      c = 0xFFFD
    end
    k = k + 1
    pieces[k] = encode(c)
  end
  return tconcat(pieces, '', 1, k)
end
P.utf8_of = utf8_of

-- A call's state: the struct memo, element reads spent, options.
local function context(opts)
  opts = opts or {}
  local elements = opts.elements or DefaultElements
  if mtype(elements) ~= 'integer' or elements < 1 then elements = DefaultElements end
  return {memo = opts.memo or {}, spent = 0, elements = mmin(elements, MaxElements), truncated = false,
          nonzero = opts.nonzero and true or nil}
end
P.context = context

-- Bytes the decoder reads through pointers (arrays, strings, sets); nil once the call's budget is spent.
local function read(ctx, a, n)
  if n == 0 then return '' end
  if ctx.spent + n > MaxReadBytes then
    ctx.truncated = true
    return nil, 'element reads pass 16 MiB in one call'
  end
  local ok, bytes = pcall(mem.read, a, n)
  if not ok then return nil, tostring(bytes) end
  ctx.spent = ctx.spent + n
  return bytes
end
P.read = read

local function object_row(r)
  local i = ue.info(r)
  return {ref = r, name = i.name, class = i.class_name}
end
P.object_row = object_row

-- A null pointer is false, not nil: a nil would drop the field from its
-- table (and leave a hole in an array), so it would read as no field at all.
-- lean (a proxy's read, which makes each object a proxy): {ref, lean =
-- address}, with no name or class read.
local function pointer(address, lean)
  if address == 0 then return false end
  local r = ue.object(address)
  if r and lean then return {ref = r, lean = address} end
  if r then return object_row(r) end
  return {address = address}
end

local function weak(index, serial)
  if index == 0 and serial == 0 then return false end
  local r
  if P.serials == nil then P.serials = ue.layout().shape.item_serial >= 0 end
  if P.serials then r = ue.ref(index, serial) else r = ue.ref(index) end
  if r then return object_row(r) end
  return {index = index, serial = serial, gone = true}
end
P.weak = weak

-- An enum value's name (ue.enum, kept for the call), or nil.
function P.enum_name(enum, value, ctx)
  local memo = ctx.memo
  local key = 'enum ' .. tostring(enum)
  local names = memo[key]
  if names == nil then
    local ok, rows = pcall(ue.enum, enum)
    names = {}
    for _, row in ipairs(ok and rows or {}) do names[row.value] = row.name end
    memo[key] = names
  end
  return names[value]
end

local function name_of(index, number)
  return ue.name(index, number) or ('#' .. index)
end

local decode

-- A lone FName member (a gameplay tag): the struct is that name.
local function lone_name(members)
  return #members == 1 and members[1].type == 'NameProperty' and members[1]
end

-- A tag container: every member an array of lone-name structs; the first array.
local function tag_list(members, ctx)
  if #members == 0 then return nil end
  for _, m in ipairs(members) do
    if m.type ~= 'ArrayProperty' or not m.inner or m.inner.type ~= 'StructProperty' or not m.inner.struct then return nil end
    local fine, inner = pcall(P.members, m.inner.struct, ctx.memo)
    if not fine or not lone_name(inner) then return nil end
  end
  return members[1]
end

local function array(prop, bytes, ctx, depth, from, limit)
  local data, count, capacity = sunpack('<i8i4i4', bytes)
  local inner = prop.inner
  local out = {count = count, address = data ~= 0 and data or nil}
  if count < 0 or capacity < count or not inner or inner.elem_size <= 0 or (count > 0 and data == 0) then
    out.rows_error = 'not a valid array header, or its element type is unknown'
    ctx.truncated = true
    return out
  end
  from = mmin(from or 0, count)
  local shown = mmin(limit or ctx.elements, count - from)
  local rows = {}
  if shown > 0 then
    local size = inner.elem_size
    local all, why = read(ctx, data + from * size, shown * size)
    if not all then
      out.rows_error = why
      ctx.truncated = true
      return out
    end
    for i = 0, shown - 1 do
      rows[i + 1] = decode(inner, ssub(all, i * size + 1, (i + 1) * size), ctx, depth + 1, 0, data + (from + i) * size)
    end
  end
  out.rows = rows
  if from > 0 then out.from = from end
  if from + shown < count then
    out.truncated = true
    out.next = from + shown
  end
  return out
end

-- An FScriptDelegate at pos: {object (a weak pointer as weak reads it), fn (the function's name)}, false
-- when unbound.
local MaxInvocations = 4096
local function delegate(bytes, pos)
  local index, serial, name, number = sunpack('<i4i4i4i4', bytes, pos)
  if index == 0 and serial == 0 and name == 0 then return false end
  return {object = weak(index, serial), fn = name_of(name, number)}
end

-- A multicast delegate's invocation list (a TArray of FScriptDelegate): {count, bound, truncated?}.
local function invocation_list(bytes, ctx)
  local data, count, capacity = sunpack('<i8i4i4', bytes)
  if count == 0 then return {count = 0, bound = {}} end
  if count < 0 or capacity < count or data == 0 or count > MaxInvocations then
    ctx.truncated = true
    return {count = count, error = 'not a valid invocation list'}
  end
  local shown = mmin(count, ctx.elements)
  local all, why = read(ctx, data, shown * 16)
  if not all then
    ctx.truncated = true
    return {count = count, error = why}
  end
  local out = {count = count, bound = {}}
  for i = 1, shown do out.bound[i] = delegate(all, (i - 1) * 16 + 1) end
  if shown < count then out.truncated = true end
  return out
end

-- P.sparse_slots(bytes, off [, opts]): the TSparseArray heading a set or map
-- (at off in bytes, 0-based: Data, Num, Max; the TBitArray's 4 inline words,
-- secondary, NumBits, MaxBits; FirstFreeIndex, NumFreeIndices), checked, and
-- its allocated slots in order. opts: max (Num's cap, default 1 << 20),
-- read(address, n) for the secondary allocation bits (bytes, or nil and why;
-- default mem.read), from and count (keep only the allocated slots numbered
-- from + 1 to from + count), step(h) (called every 256 bit words and slots;
-- h holds bits_at and bits once read). Returns h = {data, num, first_free,
-- live, bits_at?, bits?, slots}, or nil and why.
local SparseHeader = '<i8i4i4I4I4I4I4i8i4i4i4i4'
local NoOptions = {}
local function read_raw(a, n)
  local ok, got = pcall(mem.read, a, n)
  if ok then return got end
  return nil, tostring(got)
end
function P.sparse_slots(bytes, off, opts)
  opts = opts or NoOptions
  if #bytes < off + 0x38 then return nil, 'too small for a set header' end
  local data, num, max, b0, b1, b2, b3, secondary, numBits, maxBits, firstFree, numFree =
    sunpack(SparseHeader, bytes, off + 1)
  if num < 0 or max < num or num > (opts.max or (1 << 20)) or numFree < 0 or numFree > num or numBits ~= num or
     maxBits < numBits or (num > 0 and data == 0) or (secondary == 0 and numBits > 128) then
    return nil, sformat('not a valid set header (num %d, max %d, bits %d of %d, free %d)', num, max, numBits, maxBits,
                        numFree)
  end
  local live, step = num - numFree, opts.step
  local h = {data = data, num = num, first_free = firstFree, live = live}
  local words, bits = (num + 31) // 32, {b0, b1, b2, b3}
  if secondary ~= 0 and words > 0 then
    local raw, why = (opts.read or read_raw)(secondary, words * 4)
    if not raw then return nil, 'its allocation bits are unreadable: ' .. tostring(why) end
    h.bits_at, h.bits = secondary, raw
    for w = 1, words do
      bits[w] = sunpack('<I4', raw, (w - 1) * 4 + 1)
      if step and (w & 255) == 0 then step(h) end
    end
  end
  local from = mmin(opts.from or 0, live)
  local last = from + mmin(opts.count or live, live - from)
  local slots, occupied = {}, 0
  for slot = 0, num - 1 do
    if ((bits[slot // 32 + 1] or 0) >> (slot % 32)) & 1 == 1 then
      occupied = occupied + 1
      if occupied > from and occupied <= last then slots[#slots + 1] = slot end
    end
    if step and (slot & 255) == 255 then step(h) end
  end
  if occupied ~= live then
    return nil, sformat('its allocation bits (%d set) disagree with the free count (%d live)', occupied, live)
  end
  h.slots = slots
  return h
end

-- A set or map: its sparse header's allocated slots, then their elements.
local function container(prop, bytes, ctx, depth, from, limit)
  local map = prop.type == 'MapProperty'
  local function refused(why)
    ctx.truncated = true
    local out = hex(bytes)
    out.container_error = why
    return out
  end
  local h, why = P.sparse_slots(bytes, 0, {
    read = function(a, n) return read(ctx, a, n) end, from = from, count = limit or ctx.elements})
  if not h then return refused(why) end
  local data, slots, occupied, shown = h.data, h.slots, h.live, #h.slots
  from = mmin(from or 0, occupied)
  if not prop.stride then
    -- The header still counts the elements; only their layout is unknown.
    ctx.truncated = true
    return {count = occupied, rows = {}, truncated = occupied > 0,
            rows_error = 'the element layout is unknown: the property gave no valid set or map layout'}
  end
  local out, rows = {count = occupied}, {}
  if shown > 0 then
    local stride, last = prop.stride, slots[shown]
    local all, why = read(ctx, data, (last + 1) * stride)
    if not all then
      out.rows_error = why
      ctx.truncated = true
      return out
    end
    local key, value = prop.inner, prop.value
    for i = 1, shown do
      local at = slots[i] * stride
      local k = decode(key, ssub(all, at + 1, at + key.elem_size), ctx, depth + 1, 0, data + at)
      if map then
        rows[#rows + 1] = {key = k, value = decode(value, ssub(all, at + prop.value_offset + 1, at + prop.value_offset + value.elem_size),
                                                   ctx, depth + 1, 0, data + at + prop.value_offset)}
      else
        rows[#rows + 1] = k
      end
    end
  end
  out.rows = rows
  if from > 0 then out.from = from end
  if from + shown < occupied then
    out.truncated = true
    out.next = from + shown
  end
  return out
end

local function fstring(bytes, ctx)
  local data, count, capacity = sunpack('<i8i4i4', bytes)
  if data == 0 or count <= 1 then return '' end
  if count < 0 or count > capacity then return {error = 'not a valid string header'} end
  local chars = mmin(count - 1, MaxStringChars)
  local raw, why = read(ctx, data, chars * 2)
  if not raw then
    ctx.truncated = true
    return {error = 'the text is unreadable: ' .. why}
  end
  -- The text ends at its first NUL, as the engine's TCHAR* use of it does.
  local from = 1
  while true do
    local z = sfind(raw, '\0\0', from, true)
    if not z then break end
    if z % 2 == 1 then
      raw = ssub(raw, 1, z - 1)
      break
    end
    from = z + 1
  end
  if chars < count - 1 then ctx.truncated = true end
  return utf8_of(raw)
end


local function struct_value(prop, bytes, ctx, depth, nest, at)
  local t = prop.struct
  if not t or nest >= MaxStructs then return hex(bytes) end
  -- A struct whose properties cannot be read is this member's error, not the whole object's.
  local fine, members = pcall(P.members, t, ctx.memo)
  if not fine then return {error = tostring(members)} end
  if #members == 0 then
    -- FKeyHandleMap (a curve's key handles) holds a TMap the engine does not
    -- reflect: its element count from the set header, as the native console shows it.
    if #bytes >= 0x38 and ue.info(t).name == 'KeyHandleMap' then
      local _, num, max, _, _, _, _, secondary, numBits, maxBits, _, numFree = sunpack('<i8i4i4I4I4I4I4i8i4i4i4i4', bytes)
      if num >= 0 and max >= num and numFree >= 0 and numFree <= num and numBits == num and maxBits >= numBits then
        return {count = num - numFree}
      end
    end
    return hex(bytes)
  end
  local lone = lone_name(members)
  if lone then
    if lone.offset + 8 > #bytes then return nil end
    return decode(lone, ssub(bytes, lone.offset + 1, lone.offset + 8), ctx, depth, nest + 1, at and at + lone.offset)
  end
  local tags = tag_list(members, ctx)
  if tags then
    if tags.offset + 16 > #bytes then return nil end
    local list = array(tags, ssub(bytes, tags.offset + 1, tags.offset + 16), ctx, depth + 1)
    return list.rows or list
  end
  local out = {}
  for _, m in ipairs(members) do
    local key = m.name
    if out[key] ~= nil then key = key .. '@' .. m.offset end
    if m.size > 0 and m.offset + m.size <= #bytes then
      local v = decode(m, ssub(bytes, m.offset + 1, m.offset + m.size), ctx, depth, nest + 1, at and at + m.offset)
      if v ~= nil and not (ctx.nonzero and zero(v)) then out[key] = v end
    end
  end
  return readable(out, members)
end

-- An FInstancedStruct: the struct type, then a pointer to its memory.
local function instanced(bytes, ctx, depth, nest)
  local t, data = sunpack('<i8i8', bytes)
  if t == 0 then return false end
  local r = ue.object(t)
  local out = {struct = r and object_row(r) or {address = t}}
  if not r or data == 0 or nest >= MaxStructs then return out end
  local fine, members = pcall(P.members, r, ctx.memo)
  if not fine then
    out.value = {error = tostring(members)}
    return out
  end
  local size = 0
  for _, m in ipairs(members) do size = mmax(size, m.offset + m.size) end
  if size == 0 or size > 0x10000 then return out end
  local raw = read(ctx, data, size)
  if not raw then
    ctx.truncated = true
    return out
  end
  out.value = struct_value({struct = r}, raw, ctx, depth, nest + 1, data)
  return out
end

-- One value from its bytes: depth counts arrays above it, nest structs.
decode = function(prop, bytes, ctx, depth, nest, at)
  depth, nest = depth or 0, nest or 0
  local t, n = prop.type, #bytes
  if n == 0 then return nil end
  if prop.dim and prop.dim > 1 and prop.elem_size and n == prop.elem_size * prop.dim then
    local one = {type = t, elem_size = prop.elem_size, size = prop.elem_size, dim = 1, mask = prop.mask, struct = prop.struct,
                 inner = prop.inner, value = prop.value, stride = prop.stride, value_offset = prop.value_offset,
                 class = prop.class, enum = prop.enum}
    local list = {}
    for i = 0, prop.dim - 1 do
      list[i + 1] = decode(one, ssub(bytes, i * prop.elem_size + 1, (i + 1) * prop.elem_size), ctx, depth, nest,
                           at and at + i * prop.elem_size)
    end
    return list
  end
  if t == 'BoolProperty' then
    local mask = prop.mask
    if not mask or mask == 0 then mask = 0xFF end
    return (sbyte(bytes, 1) & mask) ~= 0
  end
  local scalar = Scalars[t]
  if scalar then
    if n ~= scalar[2] then return hex(bytes) end
    local v = sunpack(scalar[1], bytes)
    if t == 'UInt64Property' and v < 0 then
      -- Past a Lua integer: its decimal digits as text (unsigned division by 10).
      local q = (v >> 1) // 5
      return sformat('%d%d', q, v - q * 10)
    end
    return v
  end
  if t == 'ByteProperty' or t == 'EnumProperty' then
    -- Through the underlying property (signed when it is), named by the enum when it has one.
    local v
    if prop.inner and prop.inner.type ~= 'EnumProperty' and n == prop.inner.elem_size then
      v = decode(prop.inner, bytes, ctx, depth, nest)
    elseif Unsigned[n] then
      v = (sunpack(Unsigned[n], bytes))
    end
    if mtype(v) ~= 'integer' then return hex(bytes) end
    local name = prop.enum and P.enum_name(prop.enum, v, ctx)
    if name then return {value = v, name = name} end
    return v
  end
  if (Pointers[t] and n == 8) or (t == 'InterfaceProperty' and n == 16) then
    return pointer((sunpack('<i8', bytes)), ctx.lean)
  end
  if t == 'WeakObjectProperty' and n == 8 then return weak(sunpack('<i4i4', bytes)) end
  if t == 'NameProperty' and n == 8 then return name_of(sunpack('<i4i4', bytes)) end
  if t == 'StrProperty' and n == 16 then return fstring(bytes, ctx) end
  if t == 'TextProperty' then
    -- Through the engine (ue.text), at the value's address: a localized
    -- text keeps no inline string.
    if not at then return {text = false, error = 'not read from memory: ue.text reads an FText where it lives'} end
    local ok, text = pcall(ue.text, at)
    if ok then return text end
    return {text = false, error = tostring(text)}
  end
  if t == 'DelegateProperty' and n == 16 then return delegate(bytes, 1) end
  if (t == 'MulticastInlineDelegateProperty' or t == 'MulticastDelegateProperty') and n == 16 then
    return invocation_list(bytes, ctx)
  end
  if t == 'MulticastSparseDelegateProperty' and n >= 1 then
    return {sparse = true, bound = sbyte(bytes, 1) ~= 0}
  end
  if (t == 'SoftObjectProperty' or t == 'SoftClassProperty') and (n == 40 or n == 48) then return P.soft(bytes, ctx, prop) end
  if t == 'ArrayProperty' and n == 16 then
    if depth >= MaxDepth then return {count = (sunpack('<i4', bytes, 9)), truncated = true} end
    return array(prop, bytes, ctx, depth)
  end
  if (t == 'SetProperty' or t == 'MapProperty') and depth < MaxDepth then return container(prop, bytes, ctx, depth) end
  if t == 'StructProperty' then
    if prop.struct and n == 16 and ue.info(prop.struct).name == 'InstancedStruct' then
      return instanced(bytes, ctx, depth, nest)
    end
    return struct_value(prop, bytes, ctx, depth, nest, at)
  end
  return hex(bytes)
end
P.decode = decode

local DecodeOptions = {'elements', 'nonzero', 'at'}
function U.decode(prop, bytes, opts)
  check.options(opts, DecodeOptions, 'unreal.decode')
  return P.one_value(function() return decode(prop, bytes, context(opts), 0, 0, opts and opts.at) end)
end

local function value_at(prop, at, holder, base, ctx)
  if prop.native then
    local bytes = holder and ue.read(holder, at - base, prop.size) or mem.read(at, prop.size)
    if prop.index ~= nil then return P.native_value(prop.native, bytes, 1, 0) end
    return P.native_value(prop.native, bytes, 1)
  end
  local bytes
  if holder then bytes = ue.read(holder, at - base, prop.size) else bytes = mem.read(at, prop.size) end
  return decode(prop, bytes, ctx, 0, 0, at)
end

P.value_at = value_at

-- The value at path on x, resolved and decoded on one tick (a fresh
-- context each run, so a run again counts its reads from zero).
local function path_value(x, path, memo, opts)
  local ctx = context(opts)
  ctx.memo = memo or ctx.memo
  local prop, at, holder, base = P.resolve(x, path, ctx.memo)
  return value_at(prop, at, holder, base, ctx)
end

function P.get_one(x, path, memo, opts)
  return P.one_value(path_value, x, path, memo, opts)
end

-- A zero value of any kind: nil, false, 0, empty text, an empty array, set
-- or map, raw bytes that are all zero (a delegate, an unknown type) and a
-- struct whose members are all zero.
function zero(v, depth)
  if v == nil or v == false or v == 0 or v == '' then return true end
  if type(v) ~= 'table' then return false end
  if v.count == 0 or Zeroed[v] then return true end
  if v.count ~= nil or v.hex ~= nil or (depth or 0) >= 8 then return next(v) == nil end
  for _, item in pairs(v) do
    if not zero(item, (depth or 0) + 1) then return false end
  end
  return true
end

-- A function object (Function, DelegateFunction, ...), or nil.
function P.function_of(x)
  local r = U.ref(x)
  local class = ue.info(r).class_name
  if class and smatch(class, 'Function$') then return r end
end

-- A function's signature and entry: the SDK dump's function row plus its
-- owner, each param with out / ret (CPF_OutParm without CPF_ConstParm, CPF_ReturnParm).
local OutParm, ConstParm, ReturnParm = 0x100, 0x2, 0x400
function P.function_info(fn)
  local info = ue.info(fn)
  local row = P.function_row(fn, info.name)
  if info.outer then row.owner = ue.info(info.outer).name end
  for _, p in ipairs(row.params) do
    if (p.flags & ReturnParm) ~= 0 then p.ret = true
    elseif (p.flags & OutParm) ~= 0 and (p.flags & ConstParm) == 0 then p.out = true end
  end
  return row
end

local every_field, page_of  -- below

-- unreal.get(x [, path or {paths}] [, opts]).
local GetOptions = {'elements', 'nonzero'}
function U.get(x, path, opts)
  P.enter()
  if type(path) == 'table' and path[1] == nil then path, opts = nil, path end
  check.options(opts, GetOptions, 'unreal.get')
  if path == nil then
    local fn = P.function_of(x)
    if fn then return P.function_info(fn) end
  end
  -- x to its ref first: a name's lookup may walk the object table (and
  -- yield), so it runs before the value, never inside it.
  local memo = {}
  x = P.instance(x)
  if type(path) == 'string' then return P.one_value(path_value, x, path, memo, opts) end
  if type(path) == 'table' then
    local out = {}
    for _, p in ipairs(path) do
      local ok, v = pcall(P.get_one, x, p, memo, opts)
      if ok then out[p] = v else out[p] = {error = tostring(v)} end
    end
    return out
  end
  local r = x
  local out, members = P.one_value(every_field, r, memo, opts)
  -- A DataTable's rows sit in its RowMap, no reflected field: say where they are.
  if P.table_rows_note then
    local note = P.table_rows_note(r)
    if note and out.RowMap == nil then out.RowMap = note end
  end
  return readable(out, members)
end

-- Every field of r: the object's bytes once, each field decoded from them;
-- then its member list.
function every_field(r, memo, opts)
  local ctx = context(opts)
  ctx.memo = memo
  local t = U.type(r)
  local members = P.members(t, ctx.memo)
  local size = 0
  for _, m in ipairs(members) do size = mmax(size, m.offset + m.size) end
  local bytes = ue.read(r, 0, size)
  local base = ue.info(r).address
  local out = {}
  local nonzero = ctx.nonzero
  for _, m in ipairs(members) do
    local key = m.name
    if out[key] ~= nil then key = key .. '@' .. m.offset end
    if m.size > 0 then
      local v = decode(m, ssub(bytes, m.offset + 1, m.offset + m.size), ctx, 0, 0, base + m.offset)
      if not (nonzero and zero(v)) and v ~= nil then out[key] = v end
    end
  end
  for _, row in ipairs(P.native_members(t, ctx.memo)) do
    local key = row.name
    if out[key] ~= nil then key = key .. '@' .. row.offset end
    local shown = {native = true, offset = row.offset, type = row.type, stale = row.stale, refused = row.refused}
    if not row.refused then
      local ok, v = pcall(function() return P.native_value(row, ue.read(r, row.offset, row.size), 1) end)
      if ok then shown.value = v else shown.error = tostring(v) end
    end
    out[key] = shown
  end
  return out, members
end

-- unreal.entries(x, path [, first [, n [, opts]]]): {count, rows, next?} of the array, set or map at path;
-- n counts its own rows only, opts.elements the rows of each container nested in them.
local EntriesOptions = {'elements', 'nonzero'}
function U.entries(x, path, first, n, opts)
  P.enter()
  check.options(opts, EntriesOptions, 'unreal.entries')
  if n ~= nil and (mtype(n) ~= 'integer' or n < 1) then error('unreal.entries: n is a row count from 1', 2) end
  x = P.instance(x)  -- before the value: a name's lookup may yield
  local rows, kind = P.one_value(page_of, x, path, first or 0, mmin(n or MaxElements, MaxElements), opts)
  if not rows then error(sformat('unreal.entries: %s is %s, no array, set or map', path, kind), 2) end
  return rows
end

-- One page of the array, set or map at path, read on one tick; nil and its
-- type for anything else.
function page_of(x, path, first, limit, opts)
  local ctx = context(opts)
  local prop, at, holder, base = P.resolve(x, path, ctx.memo)
  local bytes
  if holder then bytes = ue.read(holder, at - base, prop.size) else bytes = mem.read(at, prop.size) end
  if prop.type == 'ArrayProperty' then return array(prop, bytes, ctx, 0, first, limit) end
  if prop.type == 'SetProperty' or prop.type == 'MapProperty' then return container(prop, bytes, ctx, 0, first, limit) end
  return nil, prop.type
end

-- unreal.array_bytes(x, path): every element of an array as one string of
-- bytes (count elements of size bytes each, in order), then count and size:
-- one read for a whole array (8 MiB at most), to unpack with string.unpack
-- at the offsets unreal.field gives. The path resolves first (may yield);
-- the header and the elements are then read on one tick.
function U.array_bytes(x, path)
  P.enter()
  local ctx = context()
  local ok, prop = pcall(P.resolve, x, path, ctx.memo)
  if not ok then error(prop, 2) end
  if prop.type ~= 'ArrayProperty' or not prop.inner or prop.inner.elem_size <= 0 then
    error(sformat('unreal.array_bytes: %s is %s, no array', tostring(path), tostring(prop.type)), 2)
  end
  local done, bytes, count, size = pcall(P.atomic, function()
    local now, at, holder, base = P.resolve(x, path, ctx.memo)
    local header = holder and ue.read(holder, at - base, 16) or mem.read(at, 16)
    local data, num, max = sunpack('<i8i4i4', header)
    local each = now.inner.elem_size
    if num < 0 or max < num or (num > 0 and data == 0) then
      error(sformat('unreal.array_bytes: %s does not hold a valid array header', path), 0)
    end
    if num * each > MaxArrayBytes then
      rl.limit(sformat('unreal.array_bytes: %s holds %d elements of %d bytes, past its 8 MiB (one string under the '
                       .. "session's soft memory cap); page it with unreal.entries", path, num, each), 0)
    end
    return num > 0 and mem.read(data, num * each) or '', num, each
  end)
  if not done then error(bytes, 2) end
  return bytes, count, size
end
