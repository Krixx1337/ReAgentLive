-- tables.lua: data tables for the ue library (unreal.*).
-- unreal.rows(x [, {first, n, fields, nonzero, match, elements}]): as the
--   scans, the rows list first, then next (nil at the end), then {table,
--   row_struct, count, matched?} of a DataTable: rows {name, row} decoded by
--   its RowStruct, n (32, at most 256) from first; refuses a RowMap not at
--   the stock layout (local rows, next, info = unreal.rows(t, {...})).
--   A CurveTable's curves: the script lua/ue/curve_table.lua.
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
-- (P.table_rows_note): its row count and how to read the rows.
-- P.read_map and P.map_element check and read such a map for
-- curve_table.lua.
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
local HashSizeAt = 0x48  -- TSet: the sparse array (0x38), the hash allocator (inline id, pointer), HashSize

local function refuse(why, ...)
  error('unreal.rows: ' .. sformat(why, ...), 0)
end
local function not_stock(why, ...)
  refuse('RowMap is not the stock TMap<FName, pointer> where the layout puts it: ' .. why, ...)
end

-- The class named name in r's class chain (DataTable, CurveTable), or nil.
function P.class_in_chain(r, name)
  local t, depth = ue.info(r).class, 0
  while t and depth < 64 do
    if ue.info(t).name == name then return t end
    t, depth = ue.super(t), depth + 1
  end
end
local class_in_chain = P.class_in_chain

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

-- The map's checked shape: {data, slots (occupied, in order), hash}; raises
-- naming the check that failed. rs_at, rs_raw: a pointer P.map_still rechecks.
function P.read_map(r, at, bytes, memo, rs_at, rs_raw)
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
  local map = {hash = sunpack('<i4', raw, HashSizeAt + 1), holder = r, at = at, bytes = bytes, raw = raw,
               rs_at = rs_at, rs_raw = rs_raw}
  local h, why = P.sparse_slots(raw, 0, {max = MaxSlots, step = function(h)
    if P.breathe() then
      map.bits_at, map.bits = h.bits_at, h.bits
      P.map_still(map)
    end
  end})
  if not h then not_stock('%s', why) end
  -- The free list ends in INDEX_NONE: no free slot, no first free index.
  local free, first_free = h.num - h.live, h.first_free
  if (free == 0 and first_free ~= -1) or (free > 0 and (first_free < 0 or first_free >= h.num)) then
    not_stock('the free list does not hold (first free %d with %d free)', first_free, free)
  end
  if map.hash < 0 or (map.hash & (map.hash - 1)) ~= 0 or (h.live > 0 and map.hash == 0) then
    not_stock('the hash size %d is not a power of two', map.hash)
  end
  map.data, map.bits_at, map.bits, map.slots = h.data, h.bits_at, h.bits, h.slots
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

-- The map's element in slot: name, pointer, its bytes, read a chunk at a time
-- (cache: a table per walk; clear cache.chunk after a yield); a key that is
-- not a pooled name or a hash index out of range is a wrong layout.
function P.map_element(map, slot, stride, cache)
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
-- row count, or why the map could not be checked, and how to read the rows.
-- nil for an object that is no table.
local CurveRead = "curves: lua_read{file = 'lua/ue/curve_table.lua', args = {table, first, n, match}}"
function P.table_rows_note(r)
  if class_in_chain(r, 'CurveTable') then return {native = true, read = CurveRead} end
  local dt = class_in_chain(r, 'DataTable')
  if not dt then return nil end
  local out = {native = true, read = 'rows: unreal.rows(table, {first, n, fields, match}) in lua_read'}
  local ok, got = pcall(function()
    local l = ue.layout()
    local prop = row_struct_prop(dt)
    local rs_raw = ue.read(r, prop.offset, 8)
    return #P.read_map(r, prop.offset + l.reflection.row_map_after_row_struct, l.reflection.map_bytes, {}, prop.offset,
                     rs_raw).slots
  end)
  if ok then out.count = got else out.error = tostring(got) end
  return out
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
  local r
  if type(x) == 'string' and not sfind(x, '^ue:') then
    -- An exact name: the first object so named that is a table (its package
    -- usually shares the name).
    local near = {}
    r = P.by_name(x, 'table', function(hit)
      return not P.is_struct(hit) and (class_in_chain(hit, 'DataTable') ~= nil or class_in_chain(hit, 'CurveTable') ~= nil)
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
  local dt = class_in_chain(r, 'DataTable')
  if not dt then
    if class_in_chain(r, 'CurveTable') then refuse('%s is a CurveTable: %s', info.name, CurveRead) end
    refuse('%s is a %s, not a DataTable', info.name, info.class_name or '?')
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
  local map = P.read_map(r, prop.offset + after, bytes, memo, prop.offset, rs_raw)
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
      local name, _, raw = P.map_element(map, slot, stride, cache)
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
    local name, row, raw = P.map_element(map, slot, stride, cache)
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
