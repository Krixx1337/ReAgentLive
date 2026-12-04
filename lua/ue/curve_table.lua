-- curve_table.lua: a CurveTable's curves, a page of rows in the map's order,
-- each curve's keys read by reflection.
-- args: x (the table: a ref, its text or an exact name), first (the first
--   row, default 0), n (rows, default 32, at most 256), match (optional:
--   only rows whose name holds this text, any case)
-- returns: {table, curve, count, matched?, rows = {{name, row = {curve,
--   keys = {{time, value, interp?, arrive?, leave?}}, interp?, default?,
--   pre_extrap, post_extrap}}}, next (the next first; nil at the end)}:
--   a SimpleCurve's interp is the curve's, a RichCurve's each key's
--   (tangents on cubic keys); curve is the rows' curve struct ("mixed" when
--   they differ); a row that reads as neither holds {error}
-- example: lua_read{file = 'lua/ue/curve_table.lua', args = {'CT_Spread', 0, 32, 'rich'}}
-- needs: ue
-- The RowMap (TMap<FName, FRealCurve*>, no reflected field) sits after
-- UObject and the curve owner interface's table pointer: it is looked for
-- there (UObject's size + 8, then UObject's size) and taken only where
-- unreal.rows' map checks hold (P.read_map). The curve struct is the one
-- whose Keys array header holds and whose keys read, never a mode byte.
local x, first, n, match = ...
local U, P = unreal, unreal._
local function refuse(why, ...) error('curve_table: ' .. string.format(why, ...), 0) end
first, n = first or 0, n or 32
if math.type(first) ~= 'integer' or first < 0 then refuse('first is a row index from 0') end
if math.type(n) ~= 'integer' or n < 1 or n > 256 then refuse('n is 1 to 256 rows') end
if match ~= nil and type(match) ~= 'string' then refuse('match is text') end

local MaxKeys = 1 << 16
local FltMax = 3.4028234663852886e38
local Floats = {[4] = '<f', [8] = '<d'}

P.enter(P.Margin)
P.wait_game()
local r
if type(x) == 'string' and not x:find('^ue:') then
  r = P.by_name(x, 'table', function(hit) return not P.is_struct(hit) and P.class_in_chain(hit, 'CurveTable') ~= nil end)
  if not r then refuse('no CurveTable named %s', x) end
  P.breathe()
else
  r = U.ref(x)
end
local ct = P.class_in_chain(r, 'CurveTable')
if not ct then refuse('%s is a %s, not a CurveTable', ue.info(r).name, ue.info(r).class_name or '?') end
local memo = {}

-- A member of struct t by name (raw, or the host's display name).
local function member(t, name)
  for _, m in ipairs(P.members(t, memo)) do
    if m.name == name or (P.names_map and U.display(m.name) == name) then return m end
  end
end

-- One curve struct's reflected layout, or nil when the struct or its Keys array is missing.
local function curve_layout(name)
  local ok, s = pcall(U.struct, name)
  if not ok then return nil end
  local keys = member(s, 'Keys')
  local key = keys and keys.inner and keys.inner.struct
  if not key or keys.type ~= 'ArrayProperty' or keys.size ~= 16 then return nil end
  local time, value = member(key, 'Time'), member(key, 'Value')
  if not time or not value then return nil end
  local _, size = ue.super(s)
  return {name = name, size = size, keys = keys, key_size = keys.inner.elem_size, time = time, value = value,
          interp = member(s, 'InterpMode'), key_interp = member(key, 'InterpMode'),
          arrive = member(key, 'ArriveTangent'), leave = member(key, 'LeaveTangent'),
          default = member(s, 'DefaultValue'), pre = member(s, 'PreInfinityExtrap'),
          post = member(s, 'PostInfinityExtrap')}
end

local function float_at(bytes, m, base)
  local f = m and Floats[m.size]
  if not f or base + m.offset + m.size > #bytes then return nil end
  return (string.unpack(f, bytes, base + m.offset + 1))
end
local function enum_at(bytes, m, base, ctx)
  if not m or m.size ~= 1 or base + m.offset + 1 > #bytes then return nil end
  local v = string.byte(bytes, base + m.offset + 1)
  return m.enum and P.enum_name(m.enum, v, ctx) or v
end

-- The curve at pointer read as layout c: its row, or nil and why the layout does not hold there.
local function curve_as(c, pointer, ctx)
  local ok, bytes = pcall(mem.read, pointer, c.size)
  if not ok then return nil, 'the curve is unreadable: ' .. tostring(bytes) end
  local data, num, max = string.unpack('<i8i4i4', bytes, c.keys.offset + 1)
  if num < 0 or max < num or num > MaxKeys or (num > 0 and data == 0) or (data ~= 0 and not mem.readable(data, 1)) then
    return nil, string.format('no Keys array at +0x%x (count %d of %d, data 0x%x)', c.keys.offset, num, max, data)
  end
  local keys_bytes = ''
  if num > 0 then
    local fine, got = pcall(mem.read, data, num * c.key_size)
    if not fine then return nil, 'its keys are unreadable: ' .. tostring(got) end
    keys_bytes = got
  end
  local interp = enum_at(bytes, c.interp, 0, ctx)
  if c.interp and math.type(interp) == 'integer' and interp > 7 then
    return nil, string.format('InterpMode %d is no interpolation mode', interp)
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

local layouts = {}
for _, name in ipairs{'SimpleCurve', 'RichCurve'} do
  local c = curve_layout(name)
  if c then layouts[#layouts + 1] = c end
end
if #layouts == 0 then refuse('no SimpleCurve or RichCurve struct with Keys is loaded') end

-- The RowMap: after UObject and the interface's table pointer.
local object, depth = ct, 0
while object and ue.info(object).name ~= 'Object' and depth < 64 do object, depth = ue.super(object), depth + 1 end
if not object then refuse('%s has no Object in its class chain', ue.info(r).name) end
local _, after_object = ue.super(object)
local bytes, map, whys = ue.layout().reflection.map_bytes, nil, {}
for _, at in ipairs{after_object + 8, after_object} do
  local ok, got = pcall(P.read_map, r, at, bytes, memo, at, ue.read(r, at, 8))
  if ok then map = got break end
  whys[#whys + 1] = string.format('+0x%x: %s', at, tostring(got))
end
if not map then refuse('no RowMap where a CurveTable keeps it (%s)', table.concat(whys, '; ')) end

local stride = 24   -- FName, the curve pointer, HashNextId and HashIndex
local cache, picked = {}, {}
local function still()
  P.map_still(map)
  cache.chunk = nil
end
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
first = math.min(first, listed)
local shown = math.min(n, listed - first)
local ctx = P.context{memo = memo}
local rows, curve = {}, nil
for i = first + 1, first + shown do
  if i > first + 1 and P.breathe() then still() end
  local pick = match ~= nil and picked[i]
  local name, pointer, raw = P.map_element(map, pick and pick.slot or map.slots[i], stride, cache)
  if pick and raw ~= pick.raw then refuse('the table changed between ticks (a matched slot differs); read it again') end
  local row = curve_row(layouts, pointer, ctx)
  if row.curve then curve = (curve == nil or curve == row.curve) and row.curve or 'mixed' end
  rows[#rows + 1] = {name = name, row = row}
end
return {table = r, curve = curve, count = count, matched = match ~= nil and listed or nil, rows = rows,
        next = first + shown < listed and first + shown or nil}
