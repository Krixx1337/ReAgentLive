-- tables.lua: data tables for the ue library (unreal.*).
-- unreal.rows(x [, {first, n, fields, nonzero, match, elements}]):
--   {table, row_struct, count, matched?, rows, next?} of a DataTable, rows
--   {name, row} decoded by its RowStruct, n (32, at most 256) from first;
--   refuses a RowMap not at the stock layout.
-- Rows are in the map's order; match (name text, any case) filters
-- before paging. count is the total row count; matched is the filtered count.
-- next is the first of the following page; with fields, row is {path =
-- value} (a failed path {error}). By name it takes the first object so
-- named that is a DataTable (its package shares the name). Decoding a row
-- can span ticks. On resume the table, RowStruct, map and active row slot
-- must hold, as must the sources of any resumed native reads.
-- RowMap, a TMap<FName, uint8*>, is no reflected property: it lies
-- row_map_after_row_struct bytes after the reflected RowStruct pointer
-- (ue.layout().reflection, the module's layout.h), and before any row is
-- read each call checks that a map is there: no reflected field overlaps
-- it, the class is big enough, the set header holds (counts, allocation
-- bits, the free list, a power-of-two hash), and each key read is a pooled
-- name with its hash index in range. A wrong layout raises with the check
-- that failed instead of decoding other memory as rows.
-- unreal.get with no path shows a table's RowMap as {native, count, read}
-- (P.table_rows_note): its row count and how to read the rows.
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
local sformat, sunpack, sfind = string.format, string.unpack, string.find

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
  refuse('RowMap is not the stock TMap<FName, uint8*> after RowStruct: ' .. why, ...)
end

-- The DataTable class in r's class chain, or nil.
local function table_class(r)
  local t, depth = ue.info(r).class, 0
  while t and depth < 64 do
    if ue.info(t).name == 'DataTable' then return t end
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
      local mark = #ctx.sources
      local ok, v = pcall(function()
        local prop, at, holder, base = P.resolve_at(rs, pointer, path, ctx.memo, nil, nil, ctx)
        return P.value_at(prop, at, holder, base, ctx)
      end)
      P.release_sources(ctx, mark)
      -- As each: a chosen path stays when zero; nonzero prunes inside it.
      if ok then out[path] = v else out[path] = {error = tostring(v)} end
    end
    return out
  end
  local ok, bytes = pcall(mem.read, pointer, size)
  if not ok then return {error = 'the row is unreadable: ' .. tostring(bytes)} end
  return P.decode({type = 'StructProperty', struct = rs, size = size}, bytes, ctx, 0, 0, pointer)
end

-- What unreal.get shows for a DataTable's RowMap (no reflected field): the
-- row count, or why the map could not be checked, and how to read the rows.
-- nil for an object that is no DataTable.
function P.table_rows_note(r)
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
    r = P.by_name(x, 'table', function(hit) return not P.is_struct(hit) and table_class(hit) ~= nil end, near)
    if not r then refuse('no DataTable named %s%s', x, check.hint(x, near)) end
    P.breathe()
  else
    r = U.ref(x)
  end
  local info = ue.info(r)
  if P.is_struct(r) then
    refuse("%s is a class or struct: its rows live in its instances (unreal.find{class = 'DataTable'})", info.name)
  end
  dt = dt or table_class(r)
  if not dt then refuse('%s is a %s, not a DataTable', info.name, info.class_name or '?') end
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
  local ctx = P.context{elements = opts.elements, nonzero = opts.nonzero, memo = memo}
  local rows = {}
  for i = first + 1, first + shown do
    if i > first + 1 and P.breathe() then still() end
    local pick = match ~= nil and picked[i]
    local slot = pick and pick.slot or map.slots[i]
    local name, row, raw = element(map, slot, stride, cache)
    if pick and raw ~= pick.raw then refuse('the table changed between ticks (a matched slot differs); read it again') end
    P.live_value(ctx, function()
      still()
      if mem.read(map.data + slot * stride, stride) ~= raw then
        refuse('the table changed between ticks (its active row slot differs); read it again')
      end
    end)
    rows[#rows + 1] = {name = name, row = row_value(rs, size, row, ctx, paths)}
  end
  local out = {table = r, row_struct = ue.info(rs).name, count = count, rows = rows}
  if match ~= nil then out.matched = listed end
  if first + shown < listed then out.next = first + shown end
  return out
end
