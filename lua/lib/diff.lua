-- diff.lua: value and memory diffing for reversing (game-free; any host).
-- diff.values(before, after [, {max}]): recursively compares two Lua values
--   or tables (such as two unreal.get snapshots) and returns {path, before,
--   after} rows (at most max, default 200) and whether more differed;
-- diff.snap(addr [, n]): captures n bytes (default 256, max 65536) at addr
--   (an integer, "0x..." text, or a UE object ref or proxy when ue is loaded):
--   {address, n, bytes, tick};
-- diff.mem(snap [, after_or_opts]): re-reads snap.address (or compares against a
--   second snap) and returns changed byte spans {offset, address, size, before,
--   after, word_offset?, i32?, f32?, i64?, f64?} (at most max, default 200)
--   and whether more differed.
-- Example: S = diff.snap(addr, 0x200) -- act -- return diff.mem(S)
-- needs: (none)
local D = diff or {}
diff = D
local check = check
check.namespace(D, 'diff')

local mem, rl, ue = mem, rl, ue
local type, pairs, ipairs, next, error, tostring, tonumber, pcall, rawget, getmetatable =
  type, pairs, ipairs, next, error, tostring, tonumber, pcall, rawget, getmetatable
local mtype = math.type
local sbyte, sformat, sfind, ssub, sunpack = string.byte, string.format, string.find, string.sub, string.unpack
local tsort, tconcat = table.sort, table.concat

local MaxDepth = 16
local DefaultMax = 200
local DefaultSnapBytes = 256
local MaxSnapBytes = 65536

local function is_list(t)
  local n = #t
  if n == 0 then return next(t) == nil end
  local count = 0
  for k in pairs(t) do
    if mtype(k) ~= 'integer' or k < 1 or k > n then return false end
    count = count + 1
  end
  return count == n
end

local function key_order(a, b)
  local ta, tb = type(a), type(b)
  if ta ~= tb then return ta < tb end
  if ta == 'number' or ta == 'string' then return a < b end
  return tostring(a) < tostring(b)
end

local function step_path(base, k, list)
  if list then return base == '' and ('[' .. (k - 1) .. ']') or (base .. '[' .. (k - 1) .. ']') end
  local ks = tostring(k)
  return base == '' and ks or (base .. '.' .. ks)
end

local function same_leaf(a, b)
  if a == b then return true end
  if type(a) == 'number' and type(b) == 'number' and a ~= a and b ~= b then return true end
  if type(a) == 'userdata' and type(b) == 'userdata' then return tostring(a) == tostring(b) end
  return false
end

local MaxOption = {'max'}
function D.values(before, after, opts)
  opts = check.options(opts, MaxOption, 'diff.values') or {}
  local limit = opts.max or DefaultMax
  if mtype(limit) ~= 'integer' or limit < 1 then error('diff.values: max is a positive integer', 2) end
  local rows, more = {}, false
  local function push(path, a, b)
    if #rows >= limit then
      more = true
      return
    end
    rows[#rows + 1] = {path = path == '' and '<root>' or path, before = a, after = b}
  end
  local function walk(path, a, b, depth)
    if more or same_leaf(a, b) then return end
    if type(a) ~= 'table' or type(b) ~= 'table' or depth >= MaxDepth then
      push(path, a, b)
      return
    end
    local la, lb = is_list(a), is_list(b)
    if la and lb then
      local n = #a > #b and #a or #b
      for i = 1, n do
        if more then return end
        walk(step_path(path, i, true), a[i], b[i], depth + 1)
      end
      return
    end
    local seen, keys = {}, {}
    for k in pairs(a) do seen[k] = true keys[#keys + 1] = k end
    for k in pairs(b) do if not seen[k] then keys[#keys + 1] = k end end
    tsort(keys, key_order)
    for _, k in ipairs(keys) do
      if more then return end
      walk(step_path(path, k, false), a[k], b[k], depth + 1)
    end
  end
  walk('', before, after, 0)
  return rows, more
end

local function resolve_snap(x, n)
  if type(x) == 'userdata' and ue and ue.info then
    local info = ue.info(x)
    if n == nil and ue.super and info.class then
      local ok, _, size = pcall(ue.super, info.class)
      if ok and mtype(size) == 'integer' and size > 0 then n = size < MaxSnapBytes and size or MaxSnapBytes end
    end
    return info.address, n or DefaultSnapBytes
  end
  -- A row holding a ref, or a proxy (unreal.obj), which reads no ref field.
  local meta = type(x) == 'table' and getmetatable(x)
  if type(x) == 'table' and (rawget(x, 'ref') ~= nil or (meta and meta.__proxy)) and ue and ue.info and unreal
     and unreal.ref then
    return resolve_snap(unreal.ref(x), n)
  end
  local addr = x
  if type(addr) == 'string' and sfind(addr, '^0[xX]%x+$') then addr = tonumber(ssub(addr, 3), 16) end
  if mtype(addr) ~= 'integer' or addr <= 0 then
    error('diff.snap: give an address (integer or "0x..." text) or a UE object ref', 3)
  end
  return addr, n or DefaultSnapBytes
end

function D.snap(addr, n)
  local a, size = resolve_snap(addr, n)
  if mtype(size) ~= 'integer' or size < 1 or size > MaxSnapBytes then
    error('diff.snap: n is 1 to ' .. MaxSnapBytes .. ' bytes', 2)
  end
  return {address = a, n = size, bytes = mem.read(a, size), tick = rl.tick()}
end

local function hex_bytes(s, first, last)
  local parts = {}
  for i = first, last do parts[#parts + 1] = sformat('%02x', sbyte(s, i)) end
  return tconcat(parts, ' ')
end

local function finite(v)
  return v == v and v ~= math.huge and v ~= -math.huge
end

function D.mem(snap, opts)
  if type(snap) ~= 'table' or mtype(snap.address) ~= 'integer' or type(snap.bytes) ~= 'string' then
    error('diff.mem: give a snapshot from diff.snap(addr, n)', 2)
  end
  local after_bytes, limit
  if type(opts) == 'table' and type(opts.bytes) == 'string' then
    after_bytes, limit = opts.bytes, DefaultMax
  else
    opts = check.options(opts, MaxOption, 'diff.mem') or {}
    limit = opts.max or DefaultMax
    if mtype(limit) ~= 'integer' or limit < 1 then error('diff.mem: max is a positive integer', 2) end
    after_bytes = mem.read(snap.address, #snap.bytes)
  end
  local a, b = snap.bytes, after_bytes
  local n = #a < #b and #a or #b
  local rows, more = {}, false
  local i = 1
  while i <= n do
    if sbyte(a, i) ~= sbyte(b, i) then
      local start = i
      while i < n and sbyte(a, i + 1) ~= sbyte(b, i + 1) do i = i + 1 end
      if #rows >= limit then
        more = true
        break
      end
      local off, size = start - 1, i - start + 1
      local row = {
        offset = off,
        address = snap.address + off,
        size = size,
        before = hex_bytes(a, start, i),
        after = hex_bytes(b, start, i),
      }
      local w4 = off & ~3
      if w4 + 4 <= n and off + size <= w4 + 4 then
        if w4 ~= off then row.word_offset = w4 end
        row.i32 = {(sunpack('<i4', a, w4 + 1)), (sunpack('<i4', b, w4 + 1))}
        local fa, fb = (sunpack('<f', a, w4 + 1)), (sunpack('<f', b, w4 + 1))
        if finite(fa) and finite(fb) then row.f32 = {fa, fb} end
      end
      local w8 = off & ~7
      if w8 + 8 <= n and off + size <= w8 + 8 and size > 4 then
        if w8 ~= off then row.word_offset = w8 end
        row.i64 = {(sunpack('<i8', a, w8 + 1)), (sunpack('<i8', b, w8 + 1))}
        local da, db = (sunpack('<d', a, w8 + 1)), (sunpack('<d', b, w8 + 1))
        if finite(da) and finite(db) then row.f64 = {da, db} end
      end
      rows[#rows + 1] = row
    end
    i = i + 1
  end
  return rows, more
end
