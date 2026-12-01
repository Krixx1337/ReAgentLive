-- native.lua: native objects over mem.* (game-free; any host, core only),
-- as the native console reads them: no op of their own.
-- native.module(a): the module holding a: {name, base, rva, section, code}
--   (code: the section is executable), or nil;
-- native.vtable(x [, {n, offset}]): the table at x (x is the table when its
--   first entry is code, else an object whose qword at offset, 0, points to
--   one): {addr, table_addr, entries = {{slot, addr, module, rva}}, stop}
--   (stop: 'count' after n, 'not code' or 'unreadable'); n up to 512;
-- native.rtti(x): the MSVC run-time type information of an object or a table:
--   {name, decorated, offset (the part's offset in the whole object), bases =
--   {{name, decorated}}, locator_addr}, or nil and why;
-- native.parts(x [, bytes]): the tables inside an object's first bytes (512):
--   rows {offsets, table_addr, name} (name from its rtti when it has some);
-- native.string(a [, {wide, max}]): the C string at a (UTF-16 with wide), and
--   whether a NUL ended it;
-- native.chain(base, offsets): base, then for each offset the pointer read
--   there plus the offset; the last address (not read), or nil and {at, addr,
--   why} for the hop that broke.
-- Example: return native.vtable(obj, {n = 8}).entries
-- needs: (none)
local N = native or {}
native = N
local check = check
check.namespace(N, 'native')

local mem, rl = mem, rl
local type, ipairs, error, pcall, tostring, tonumber = type, ipairs, error, pcall, tostring, tonumber
local mtype, mmin = math.type, math.min
local sunpack, ssub, sfind, sgmatch, sformat = string.unpack, string.sub, string.find, string.gmatch, string.format
local tinsert, tconcat = table.insert, table.concat

local MaxSlots, MaxParts, MaxName, MaxBases = 512, 64, 512, 64

-- The module list and section tables, read once a tick.
local seen = {tick = -1}
local function modules()
  local tick = rl.tick()
  if seen.tick ~= tick then
    seen.tick, seen.list, seen.sections = tick, mem.modules(), {}
  end
  return seen.list
end
local function sections_of(m)
  local s = seen.sections[m.base]
  if s == nil then
    local ok, t = pcall(mem.sections, m.base)
    s = ok and t.sections or false
    seen.sections[m.base] = s
  end
  return s or nil
end

local function address(x, op)
  if mtype(x) ~= 'integer' then
    if type(x) == 'string' and sfind(x, '^0[xX]%x+$') then return tonumber(ssub(x, 3), 16) end
    error(sformat('%s: an address (an integer, or "0x..." text), not %s', op, tostring(x)), 3)
  end
  return x
end

function N.module(a)
  if mtype(a) ~= 'integer' or a <= 0 then return nil end
  for _, m in ipairs(modules()) do
    if a >= m.base and a - m.base < m.size then
      local out = {name = m.name, base = m.base, rva = a - m.base, code = false}
      for _, s in ipairs(sections_of(m) or {}) do
        if a >= s.addr and a - s.addr < s.size then
          out.section, out.code = s.name, s.executable == true
          break
        end
      end
      return out
    end
  end
  return nil
end

local function code(a)
  local m = N.module(a)
  return m ~= nil and m.code
end

local function qword(a)
  if not mem.readable(a, 8) then return nil end
  return mem.u64(a)
end

-- The table x names: x itself when its first entry is code, else the qword at x + offset.
local function table_of(x, offset)
  local first = qword(x + offset)
  if not first then return nil, sformat('0x%x is unreadable', x + offset) end
  if offset == 0 and code(first) then return x end
  if N.module(first) then return first end
  return nil, sformat('the qword at 0x%x (0x%x) points into no module', x + offset, first)
end

local VtableOptions = {'n', 'offset'}
function N.vtable(x, opts)
  x = address(x, 'native.vtable')
  opts = check.options(opts, VtableOptions, 'native.vtable') or {}
  local n, offset = opts.n or MaxSlots, opts.offset or 0
  if mtype(n) ~= 'integer' or n < 1 or n > MaxSlots then error('native.vtable: n is 1 to ' .. MaxSlots, 2) end
  local t, why = table_of(x, offset)
  if not t then return {addr = x, error = why} end
  local out = {addr = x, table_addr = t, entries = {}, stop = 'count'}
  for slot = 0, n - 1 do
    local entry = qword(t + slot * 8)
    if not entry then out.stop = 'unreadable' break end
    local m = N.module(entry)
    if not (m and m.code) then out.stop, out.stop_value = 'not code', entry break end
    out.entries[#out.entries + 1] = {slot = slot, addr = entry, module = m.name, rva = m.rva}
  end
  return out
end

-- ".?AVEnemy@Game@@" as "Game::Enemy"; templates and other forms stay decorated.
local function undecorate(d)
  local prefix = ssub(d, 1, 4)
  if (prefix ~= '.?AV' and prefix ~= '.?AU') or ssub(d, -2) ~= '@@' then return d end
  local body = ssub(d, 5, -3)
  if body == '' or sfind(body, '[?$]') then return d end
  local parts = {}
  for part in sgmatch(body .. '@', '([^@]*)@') do
    if part == '' then return d end
    tinsert(parts, 1, part)
  end
  return tconcat(parts, '::')
end

local function type_name(m, rva)
  if rva <= 0 or rva >= m.size then return nil end
  local text = mem.cstr(m.base + rva + 16, MaxName)
  if ssub(text, 1, 3) ~= '.?A' then return nil end
  return text
end

function N.rtti(x)
  x = address(x, 'native.rtti')
  local t, why = table_of(x, 0)
  if not t then return nil, why end
  local locator = qword(t - 8)
  if not locator then return nil, 'the slot before the table is unreadable' end
  local m = N.module(locator)
  if not m or not mem.readable(locator, 24) then
    return nil, 'no run-time type information: the slot before the table points into no module'
  end
  local module = {base = m.base, size = 0}
  for _, l in ipairs(modules()) do if l.base == m.base then module.size = l.size end end
  local signature, offset, _, descriptor, hierarchy, self = sunpack('<I4I4I4i4i4i4', mem.read(locator, 24))
  if signature ~= 1 or self <= 0 or m.base + self ~= locator then
    return nil, 'no run-time type information: the slot before the table holds no locator'
  end
  local decorated = type_name(module, descriptor)
  if not decorated then return nil, "the locator's type descriptor holds no type name" end
  local out = {name = undecorate(decorated), decorated = decorated, offset = offset, bases = {}, locator_addr = locator}
  if hierarchy > 0 and hierarchy < module.size and mem.readable(m.base + hierarchy, 16) then
    local _, _, count, array = sunpack('<I4I4I4i4', mem.read(m.base + hierarchy, 16))
    if count >= 2 and array > 0 and array < module.size then
      local shown = mmin(count - 1, MaxBases)
      out.capped = count - 1 > MaxBases or nil
      for i = 1, shown do  -- the list starts with the class itself
        local at = m.base + array + 4 * i
        if mem.readable(at, 4) then
          local base = mem.i32(at)
          if base > 0 and base < module.size and mem.readable(m.base + base, 4) then
            local name = type_name(module, mem.i32(m.base + base))
            if name then out.bases[#out.bases + 1] = {name = undecorate(name), decorated = name} end
          end
        end
      end
    end
  end
  return out
end

function N.parts(x, bytes)
  x = address(x, 'native.parts')
  bytes = bytes or 512
  if mtype(bytes) ~= 'integer' or bytes < 8 or bytes > 4096 then error('native.parts: bytes is 8 to 4096', 2) end
  bytes = bytes - bytes % 8
  local rows, index = {}, {}
  for at = 0, bytes - 8, 8 do
    local value = qword(x + at)
    if not value then break end  -- past the object's readable end
    local m = value ~= 0 and N.module(value)
    if m and not m.code then
      local row = index[value]
      if row then
        row.offsets[#row.offsets + 1] = at
      elseif #rows < MaxParts and code(qword(value) or 0) then
        local info = N.rtti(value)
        row = {offsets = {at}, table_addr = value, name = info and info.name or nil}
        index[value] = row
        rows[#rows + 1] = row
      end
    end
  end
  return rows
end

local StringOptions = {'wide', 'max'}
function N.string(a, opts)
  a = address(a, 'native.string')
  opts = check.options(opts, StringOptions, 'native.string') or {}
  if opts.wide then return mem.wstr(a, opts.max) end
  return mem.cstr(a, opts.max)
end

function N.chain(base, offsets)
  local a = address(base, 'native.chain')
  if type(offsets) ~= 'table' then error('native.chain: offsets is a list of integers', 2) end
  for i, offset in ipairs(offsets) do
    if mtype(offset) ~= 'integer' then error(sformat('native.chain: offset %d is not an integer', i), 2) end
    local p = qword(a)
    if not p then return nil, {at = i, addr = a, why = 'unreadable'} end
    if p == 0 then return nil, {at = i, addr = a, why = 'null'} end
    a = p + offset
  end
  return a
end
