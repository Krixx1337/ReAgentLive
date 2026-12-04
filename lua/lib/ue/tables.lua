-- tables.lua: data and curve tables for the ue library (unreal.*).
-- unreal.rows(x [, {first, n, fields, nonzero, match, elements}]): as the
--   scans, the rows list first, then next (nil at the end), then {table,
--   row_struct, count, matched?} of a DataTable: rows {name, row} decoded by
--   its RowStruct, n (32, at most 256) from first; refuses a RowMap not at
--   the stock layout (local rows, next, info = unreal.rows(t, {...})).
--   Of a CurveTable: info {table, curve, count, matched?}, each row
--   {name, row = {curve, keys = {{time, value, interp?, arrive?, leave?}},
--   interp?, default?, pre_extrap, post_extrap}}: a SimpleCurve's interp is
--   the curve's, a RichCurve's each key's (tangents on cubic keys); curve
--   is the rows' curve struct ("mixed" when they differ). No fields.
-- Rows are in the map's order; match (name text, any case) filters
-- before paging. count is the total row count; matched is the filtered count.
-- next is the first of the following page; with fields, row is {path =
-- value} (a failed path {error}). By name it takes the first object so
-- named that is a DataTable (its package shares the name). A page spans
-- ticks between rows; each row reads whole on one tick. After a yield the
-- table, RowStruct and map must still hold, and a matched slot still
-- name its row.
-- RowMap, a TMap<FName, uint8*>, is no reflected property: it lies
-- row_map_after_row_struct bytes after the reflected RowStruct pointer
-- (ue.layout().reflection, the module's layout.h), and before any row is
-- read each call checks that a map is there: no reflected field overlaps
-- it, the class is big enough, the set header holds (counts, allocation
-- bits, the free list, a power-of-two hash), and each key read is a pooled
-- name with its hash index in range. A wrong layout raises with the check
-- that failed instead of decoding other memory as rows.
-- unreal.get with no path shows a table's RowMap as {native, count, read}
-- (P.table_rows_note): its row count and how to read the rows; a curve
-- table's also holds its first rows.
-- A CurveTable's RowMap (TMap<FName, FRealCurve*>, no reflected field) sits
-- after UObject and the curve owner interface's table pointer: the map is
-- looked for there (UObject's size + 8, then UObject's size) and taken only
-- where the same checks hold. Each curve is read by reflection (SimpleCurve
-- and RichCurve: Keys, InterpMode, DefaultValue, the extrapolations; the key
-- structs' Time, Value, InterpMode, tangents): the one whose Keys array
-- header holds and whose keys read is the row's type, never a mode byte.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem = ue, mem
local type, ipairs, pcall, error, tostring = type, ipairs, pcall, error, tostring
local mtype, mmin = math.type, math.min
local sformat, sunpack, sfind, sbyte = string.format, string.unpack, string.find, string.byte

local DefaultRows, MaxRows = 32, 256
local MaxSlots = 1 << 20
local MaxRowBytes = 1 << 20
local ChunkSlots = 1024  -- map elements read at once
local Header = '<i8i4i4I4I4I4I4i8i4i4i4i4'  -- TSparseArray: Data, Num, Max; TBitArray: 4 inline words, secondary, NumBits, MaxBits; FirstFreeIndex, NumFreeIndices
local HashSizeAt = 0x48  -- TSet: the sparse array (0x38), the hash allocator (inline id, pointer), HashSize

local function refuse(why, ...)
  error('unreal.rows: ' .. sformat(why, ...), 0)
end
local function not_stock(why, ...)
  refuse('RowMap is not the stock TMap<FName, pointer> where the layout puts it: ' .. why, ...)
end

-- The DataTable class in r's class chain, or nil.
local function table_class(r)
  local t, depth = ue.info(r).class, 0
  while t and depth < 64 do
    if ue.info(t).name == 'DataTable' then return t end
    t, depth = ue.super(t), depth + 1
  end
end

-- The CurveTable class in r's class chain, or nil.
local function curve_class(r)
  local t, depth = ue.info(r).class, 0
  while t and depth < 64 do
    if ue.info(t).name == 'CurveTable' then return t end
    t, depth = ue.super(t), depth + 1
  end
end

-- DataTable's RowStruct property: by name, or (names renamed) the one
-- object property of the class that points to ScriptStruct.
local function row_struct_prop(dt)
  local pointers, named = {}, nil
  for _, p in ipairs(ue.props(dt)) do
    if (p.type == 'ObjectProperty' or p.type == 'ObjectPtrProperty') and p.size == 8 and p.class and
       ue.info(p.class).name == 'ScriptStruct' then
      pointers[#pointers + 1] = p
      if p.name == 'RowStruct' then named = p end
    end
  end
  if named then return named end
  if #pointers == 1 then return pointers[1] end
  refuse('DataTable has %d object properties of class ScriptStruct, so none is known as RowStruct', #pointers)
end

-- The map's checked shape: {data, slots (occupied, in order), hash}.
local function read_map(r, at, bytes, memo, rs_at, rs_raw)
  for _, m in ipairs(P.members(U.type(r), memo)) do
    if m.size > 0 and m.offset < at + bytes and m.offset + m.size > at then
      not_stock('the reflected field %s (%s.%s at 0x%x) lies where it would be (0x%x)', m.name, m.owner, m.name, m.offset, at)
    end
  end
  local _, class_size = ue.super(U.type(r))
  if not class_size or class_size < at + bytes then
    not_stock('the class is 0x%x bytes, too small for it at 0x%x', class_size or 0, at)
  end
  local raw = ue.read(r, at, bytes)
  local data, num, max, b0, b1, b2, b3, secondary, numBits, maxBits, firstFree, numFree = sunpack(Header, raw)
  local hash = sunpack('<i4', raw, HashSizeAt + 1)
  if num < 0 or max < num or num > MaxSlots or numFree < 0 or numFree > num or numBits ~= num or maxBits < numBits or
     (num > 0 and data == 0) or (secondary == 0 and numBits > 128) then
    not_stock('not a valid set header (num %d, max %d, bits %d of %d, free %d)', num, max, numBits, maxBits, numFree)
  end
  -- The free list ends in INDEX_NONE: no free slot, no first free index.
  if (numFree == 0 and firstFree ~= -1) or (numFree > 0 and (firstFree < 0 or firstFree >= num)) then
    not_stock('the free list does not hold (first free %d with %d free)', firstFree, numFree)
  end
  local live = num - numFree
  if hash < 0 or (hash & (hash - 1)) ~= 0 or (live > 0 and hash == 0) then
    not_stock('the hash size %d is not a power of two', hash)
  end
  local map = {data = data, hash = hash, holder = r, at = at, bytes = bytes, raw = raw,
               rs_at = rs_at, rs_raw = rs_raw}
  local words = (num + 31) // 32
  local bits = {b0, b1, b2, b3}
  if secondary ~= 0 and words > 0 then
    local ok, got = pcall(mem.read, secondary, words * 4)
    if not ok then not_stock('its allocation bits are unreadable: %s', tostring(got)) end
    map.bits_at, map.bits = secondary, got
    for w = 1, words do
      bits[w] = sunpack('<I4', got, (w - 1) * 4 + 1)
      if (w & 255) == 0 and P.breathe() then P.map_still(map) end
    end
  end
  local slots = {}
  for slot = 0, num - 1 do
    if ((bits[slot // 32 + 1] or 0) >> (slot % 32)) & 1 == 1 then slots[#slots + 1] = slot end
    if (slot & 255) == 255 and P.breathe() then P.map_still(map) end
  end
  if #slots ~= live then not_stock('its allocation bits (%d set) disagree with the free count (%d live)', #slots, live) end
  map.slots = slots
  return map
end

-- After a yield: the table is still the object it was (its ref raises
-- stale_ref otherwise) and the map header and allocation bits still hold.
-- Check an active slot separately, since replacing a value need not change
-- the map header.
function P.map_still(map)
  if ue.read(map.holder, map.at, map.bytes) ~= map.raw or
     ue.read(map.holder, map.rs_at, 8) ~= map.rs_raw or
     (map.bits_at and mem.read(map.bits_at, #map.bits) ~= map.bits) then
    refuse('the table changed between ticks (its RowMap or RowStruct differs); read it again')
  end
end

-- The map's element in slot: {name, pointer}, read a chunk at a time; a
-- key that is not a pooled name or a hash index out of range is a wrong layout.
local function element(map, slot, stride, cache)
  local chunk = slot // ChunkSlots
  if cache.chunk ~= chunk then
    local first = chunk * ChunkSlots
    local last = mmin(first + ChunkSlots, map.slots[#map.slots] + 1)
    local ok, got = pcall(mem.read, map.data + first * stride, (last - first) * stride)
    if not ok then not_stock('its elements are unreadable: %s', tostring(got)) end
    cache.chunk, cache.bytes = chunk, got
  end
  local at = (slot - chunk * ChunkSlots) * stride + 1
  local index, number, pointer, _, hash_index = sunpack('<i4i4i8i4i4', cache.bytes, at)
  local name = ue.name(index, number)
  if not name then not_stock('the key in slot %d (name index %d) is not a pooled name', slot, index) end
  if hash_index < 0 or hash_index >= map.hash then
    not_stock('the key %s in slot %d has hash index %d of %d', name, slot, hash_index, map.hash)
  end
  return name, pointer, string.sub(cache.bytes, at, at + stride - 1)
end

local function row_value(rs, size, pointer, ctx, paths)
  if pointer == 0 then return {error = 'null row'} end
  if paths then
    local out = {}
    for _, path in ipairs(paths) do
      local ok, v = pcall(function()
        local prop, at, holder, base = P.resolve_at(rs, pointer, path, ctx.memo, nil, nil)
        return P.value_at(prop, at, holder, base, ctx)
      end)
      if not ok and v == P.NeedSoft then error(v, 0) end  -- for P.one_value: the whole row again
      -- As each: a chosen path stays when zero; nonzero prunes inside it.
      if ok then out[path] = v else out[path] = {error = tostring(v)} end
    end
    return out
  end
  local ok, bytes = pcall(mem.read, pointer, size)
  if not ok then return {error = 'the row is unreadable: ' .. tostring(bytes)} end
  return P.decode({type = 'StructProperty', struct = rs, size = size}, bytes, ctx, 0, 0, pointer)
end

-- What unreal.get shows for a table's RowMap (no reflected field): the
-- row count, or why the map could not be checked, and how to read the rows;
-- a curve table's first rows too. nil for an object that is no table.
local NoteRows = 16
function P.table_rows_note(r)
  if curve_class(r) then
    local out = {native = true, read = 'rows: unreal.rows(table, {first, n, match}) in lua_read'}
    local ok, got, next_first, info = pcall(U.rows, r, {n = NoteRows})
    if ok then
      out.count, out.curve, out.rows, out.next = info.count, info.curve, got, next_first
    else
      out.error = tostring(got)
    end
    return out
  end
  local dt = table_class(r)
  if not dt then return nil end
  local out = {native = true, read = 'rows: unreal.rows(table, {first, n, fields, match}) in lua_read'}
  local ok, got = pcall(function()
    local l = ue.layout()
    local prop = row_struct_prop(dt)
    local rs_raw = ue.read(r, prop.offset, 8)
    return #read_map(r, prop.offset + l.reflection.row_map_after_row_struct, l.reflection.map_bytes, {}, prop.offset,
                     rs_raw).slots
  end)
  if ok then out.count = got else out.error = tostring(got) end
  return out
end

-- ---- curve tables ----

local MaxKeys = 1 << 16
local FltMax = 3.4028234663852886e38

-- A member of struct t by name (raw, or the host's display name).
local function member(t, name, memo)
  for _, m in ipairs(P.members(t, memo)) do
    if m.name == name or (P.names_map and U.display(m.name) == name) then return m end
  end
end

-- One curve struct's reflected layout: {name, size, keys, key (struct), key_size, time, value, interp?
-- (SimpleCurve's), key_interp?, arrive?, leave? (RichCurveKey's), default?, pre?, post?}; nil when the struct
-- or its Keys array is missing. Structs are found once per library load.
local function curve_layout(name, memo)
  P.curve_structs = P.curve_structs or {}
  local s = P.curve_structs[name]
  if s == nil or not pcall(ue.info, s) then
    local ok, got = pcall(U.struct, name)
    s = ok and got or false
    P.curve_structs[name] = s
  end
  if not s then return nil end
  local keys = member(s, 'Keys', memo)
  local key = keys and keys.inner and keys.inner.struct
  if not key or keys.type ~= 'ArrayProperty' or keys.size ~= 16 then return nil end
  local time, value = member(key, 'Time', memo), member(key, 'Value', memo)
  if not time or not value then return nil end
  local _, size = ue.super(s)
  return {name = name, size = size, keys = keys, key = key, key_size = keys.inner.elem_size, time = time,
          value = value, interp = member(s, 'InterpMode', memo), key_interp = member(key, 'InterpMode', memo),
          arrive = member(key, 'ArriveTangent', memo), leave = member(key, 'LeaveTangent', memo),
          default = member(s, 'DefaultValue', memo), pre = member(s, 'PreInfinityExtrap', memo),
          post = member(s, 'PostInfinityExtrap', memo)}
end

local Floats = {[4] = '<f', [8] = '<d'}
local function float_at(bytes, m, base)
  local f = m and Floats[m.size]
  if not f or base + m.offset + m.size > #bytes then return nil end
  return (sunpack(f, bytes, base + m.offset + 1))
end
local function enum_at(bytes, m, base, ctx)
  if not m or m.size ~= 1 or base + m.offset + 1 > #bytes then return nil end
  local v = sbyte(bytes, base + m.offset + 1)
  return m.enum and P.enum_name(m.enum, v, ctx) or v
end

-- The curve at pointer read as layout c: its row, or nil and why the layout does not hold there.
local function curve_as(c, pointer, ctx)
  local ok, bytes = pcall(mem.read, pointer, c.size)
  if not ok then return nil, 'the curve is unreadable: ' .. tostring(bytes) end
  local data, num, max = sunpack('<i8i4i4', bytes, c.keys.offset + 1)
  if num < 0 or max < num or num > MaxKeys or (num > 0 and data == 0) or (data ~= 0 and not mem.readable(data, 1)) then
    return nil, sformat('no Keys array at +0x%x (count %d of %d, data 0x%x)', c.keys.offset, num, max, data)
  end
  local keys_bytes = ''
  if num > 0 then
    local fine, got = pcall(mem.read, data, num * c.key_size)
    if not fine then return nil, 'its keys are unreadable: ' .. tostring(got) end
    keys_bytes = got
  end
  local interp = enum_at(bytes, c.interp, 0, ctx)
  if c.interp and mtype(interp) == 'integer' and interp > 7 then
    return nil, sformat('InterpMode %d is no interpolation mode', interp)
  end
  local keys = {}
  for i = 0, num - 1 do
    local base = i * c.key_size
    local key = {time = float_at(keys_bytes, c.time, base), value = float_at(keys_bytes, c.value, base)}
    if c.key_interp then
      key.interp = enum_at(keys_bytes, c.key_interp, base, ctx)
      if key.interp == 'RCIM_Cubic' or key.interp == 2 then
        key.arrive, key.leave = float_at(keys_bytes, c.arrive, base), float_at(keys_bytes, c.leave, base)
      end
    end
    keys[i + 1] = key
  end
  local row = {curve = c.name, keys = keys, interp = interp, pre_extrap = enum_at(bytes, c.pre, 0, ctx),
               post_extrap = enum_at(bytes, c.post, 0, ctx)}
  local default = float_at(bytes, c.default, 0)
  if default and default < FltMax then row.default = default end  -- FLT_MAX: no default
  return row
end

-- A curve row: the one layout (SimpleCurve, RichCurve) that holds at pointer.
local function curve_row(layouts, pointer, ctx)
  if pointer == 0 then return {error = 'null curve'} end
  local found, whys = nil, {}
  for _, c in ipairs(layouts) do
    local row, why = curve_as(c, pointer, ctx)
    if row and found then return {error = 'both SimpleCurve and RichCurve layouts hold; read it with unreal.decode'} end
    if row then found = row else whys[#whys + 1] = c.name .. ': ' .. why end
  end
  return found or {error = 'no curve layout holds: ' .. table.concat(whys, '; ')}
end

-- A CurveTable's RowMap: after UObject and the interface's table pointer, checked as a DataTable's is.
local function curve_map(r, ct, memo)
  local object, depth = ct, 0
  while object and ue.info(object).name ~= 'Object' and depth < 64 do object, depth = ue.super(object), depth + 1 end
  if not object then refuse('%s has no Object in its class chain', ue.info(r).name) end
  local _, base = ue.super(object)
  local bytes = ue.layout().reflection.map_bytes
  local whys = {}
  for _, at in ipairs{base + 8, base} do
    local ok, map = pcall(function() return read_map(r, at, bytes, memo, at, ue.read(r, at, 8)) end)
    if ok then return map end
    whys[#whys + 1] = sformat('+0x%x: %s', at, tostring(map))
  end
  refuse('no RowMap where a CurveTable keeps it (%s)', table.concat(whys, '; '))
end

local function curve_rows(r, ct, opts, first, n)
  if opts.fields ~= nil then refuse('fields: a CurveTable row is a curve (its keys), no struct to pick from') end
  local memo = {}
  local layouts = {}
  for _, name in ipairs{'SimpleCurve', 'RichCurve'} do
    local c = curve_layout(name, memo)
    if c then layouts[#layouts + 1] = c end
  end
  if #layouts == 0 then refuse('no SimpleCurve or RichCurve struct with Keys is loaded') end
  local map = curve_map(r, ct, memo)
  local stride = 24
  local cache, picked = {}, {}
  local function still()
    P.map_still(map)
    cache.chunk = nil
  end
  local match = opts.match
  if match ~= nil then
    for i, slot in ipairs(map.slots) do
      if (i & 7) == 0 and P.breathe() then still() end
      local name, _, raw = element(map, slot, stride, cache)
      if P.contains(name, match) or (P.names_map and P.contains(U.display(name), match)) then
        picked[#picked + 1] = {slot = slot, raw = raw}
      end
    end
  end
  local count = #map.slots
  local listed = match ~= nil and #picked or count
  first = mmin(first, listed)
  local shown = mmin(n, listed - first)
  local ctx = P.context{memo = memo}
  local rows, curve = {}, nil
  for i = first + 1, first + shown do
    if i > first + 1 and P.breathe() then still() end
    local pick = match ~= nil and picked[i]
    local slot = pick and pick.slot or map.slots[i]
    local name, pointer, raw = element(map, slot, stride, cache)
    if pick and raw ~= pick.raw then refuse('the table changed between ticks (a matched slot differs); read it again') end
    local row = curve_row(layouts, pointer, ctx)
    if row.curve then curve = (curve == nil or curve == row.curve) and row.curve or 'mixed' end
    rows[#rows + 1] = {name = name, row = row}
  end
  local info = {table = r, curve = curve, count = count}
  if match ~= nil then info.matched = listed end
  return P.rows_page(rows, first + shown < listed and first + shown or nil, info)
end

-- What unreal.rows returns: the rows list (marked), next, info.
local RowsUsage = 'take next and info as its next values (local rows, next, info = unreal.rows(t, {...}))'
function P.rows_page(rows, next_first, info)
  return check.rows(rows, 'unreal.rows', RowsUsage), next_first, info
end

local RowsOptions = {'first', 'n', 'fields', 'nonzero', 'match', 'elements'}
function U.rows(x, opts)
  opts = check.options(opts, RowsOptions, 'unreal.rows') or {}
  local first, n = opts.first or 0, opts.n or DefaultRows
  if mtype(first) ~= 'integer' or first < 0 then refuse('first is a row index from 0') end
  if mtype(n) ~= 'integer' or n < 1 or n > MaxRows then refuse('n is 1 to %d rows', MaxRows) end
  local paths = opts.fields
  if paths ~= nil and (type(paths) ~= 'table' or #paths == 0) then refuse('fields is a list of member paths') end
  P.enter(P.Margin)
  P.wait_game()
  local r, dt
  if type(x) == 'string' and not sfind(x, '^ue:') then
    -- An exact name: the first object so named that is a table (its package
    -- usually shares the name).
    local near = {}
    r = P.by_name(x, 'table', function(hit)
      return not P.is_struct(hit) and (table_class(hit) ~= nil or curve_class(hit) ~= nil)
    end, near)
    if not r then refuse('no DataTable or CurveTable named %s%s', x, check.hint(x, near)) end
    P.breathe()
  else
    r = U.ref(x)
  end
  local info = ue.info(r)
  if P.is_struct(r) then
    refuse("%s is a class or struct: its rows live in its instances (unreal.find{class = 'DataTable'})", info.name)
  end
  dt = dt or table_class(r)
  if not dt then
    local ct = curve_class(r)
    if ct then return curve_rows(r, ct, opts, first, n) end
    refuse('%s is a %s, not a DataTable or CurveTable', info.name, info.class_name or '?')
  end
  local l = ue.layout()
  local name_bytes = l.object.number - l.object.name + 4
  if name_bytes ~= 8 then refuse('FName is %d bytes here; the map layout is known for 8-byte names only', name_bytes) end
  local stride = name_bytes + 8 + 8  -- the pair, then HashNextId and HashIndex
  local prop = row_struct_prop(dt)
  local after, bytes = l.reflection.row_map_after_row_struct, l.reflection.map_bytes
  local memo = {}
  local rs_raw = ue.read(r, prop.offset, 8)
  local pointer = sunpack('<i8', rs_raw)
  local map = read_map(r, prop.offset + after, bytes, memo, prop.offset, rs_raw)
  if pointer == 0 then refuse('%s has no RowStruct (null)', info.name) end
  local rs = ue.object(pointer)
  if not rs or not P.is_struct(rs) then refuse('RowStruct of %s (0x%x) is no struct', info.name, pointer) end
  local _, size = ue.super(rs)
  if not size or size <= 0 or size > MaxRowBytes then refuse('RowStruct %s has no usable size', ue.info(rs).name) end

  -- The rows in map order, matched by name text first when asked.
  local cache, picked = {}, {}
  local function still()
    P.map_still(map)
    local _, current_size = ue.super(rs)
    if current_size ~= size then refuse('the table changed between ticks (its RowStruct size differs); read it again') end
    cache.chunk = nil
  end
  local match = opts.match
  if match ~= nil then
    for i, slot in ipairs(map.slots) do
      if (i & 7) == 0 and P.breathe() then still() end
      local name, _, raw = element(map, slot, stride, cache)
      if P.contains(name, match) or (P.names_map and P.contains(U.display(name), match)) then
        picked[#picked + 1] = {slot = slot, raw = raw}
      end
    end
  end
  local count = #map.slots
  local listed = match ~= nil and #picked or count
  first = mmin(first, listed)
  local shown = mmin(n, listed - first)
  -- One row, its slot and value read on one tick; run again by P.one_value
  -- (after a yield between its runs) it checks the table first.
  local ctx = P.context{elements = opts.elements, nonzero = opts.nonzero, memo = memo}
  local at_tick
  local function read_row(slot, pick)
    if rl.tick() ~= at_tick then still() end
    local name, row, raw = element(map, slot, stride, cache)
    if pick and raw ~= pick.raw then refuse('the table changed between ticks (a matched slot differs); read it again') end
    return {name = name, row = row_value(rs, size, row, ctx, paths)}
  end
  local rows = {}
  for i = first + 1, first + shown do
    if i > first + 1 and P.breathe() then still() end
    at_tick = rl.tick()
    local pick = match ~= nil and picked[i]
    rows[#rows + 1] = P.one_value(read_row, pick and pick.slot or map.slots[i], pick)
  end
  local info = {table = r, row_struct = ue.info(rs).name, count = count}
  if match ~= nil then info.matched = listed end
  return P.rows_page(rows, first + shown < listed and first + shown or nil, info)
end
