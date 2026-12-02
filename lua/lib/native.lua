-- native.lua: native objects over mem.* (game-free; any host, core only),
-- as the native console reads them: no op of their own.
-- Every address input takes an integer, "0x..." text, or an object ref, its
-- text (ue:Class@0x...#i) or a result row holding one: the object's own address.
-- native.module(a): the module holding a: {name, base, rva, section, code}
--   (code: the section is executable), or nil;
-- native.vtable(x [, {n, offset}]): the table at x (x is the table when its
--   first entry is code, else an object whose qword at offset, 0, points to
--   one): {address, table_addr, entries = {{slot, address, module, rva}}, stop}
--   (stop: 'count' after n, 'not code' or 'unreadable'); n up to 512;
-- native.rtti(x): the MSVC run-time type information of an object or a table:
--   {name, decorated, offset (the part's offset in the whole object), bases =
--   {{name, decorated}}, locator_addr}, or nil and why;
-- native.parts(x [, bytes]): the tables inside an object's first bytes (512):
--   rows {offsets, table_addr, name} (name from its rtti when it has some);
-- native.string(a [, {wide, max}]): the C string at a (UTF-16 with wide), and
--   whether a NUL ended it;
-- native.chain(base, offsets): base, then for each offset the pointer read
--   there plus the offset; the last address (not read), or nil and {at, address,
--   why} for the hop that broke;
-- native.layout(text): a typed layout ('u8 phase, pad 3, f32 duration,
--   f64[3] start': fields in memory order, each a type (i8 u8 i16 u16 i32
--   u32 i64 u64 f32 f64 ptr) with an optional [n] count and an optional name
--   (a trailing '?' for an unconfirmed one), or pad n for a gap) as {size,
--   fields = {{type, count, array?, name?, offset, size}}} (a pad has no
--   type); raises naming the bad field;
-- native.decode(a, layout): the layout's bytes at a decoded (layout: its
--   text or native.layout's table): {name = value}, an unnamed field under
--   its offset ('+0x10'), an [n] field as a list, a u64 past 2^63 as its
--   decimal text; native.unpack(bytes, layout) decodes bytes already read
--   (ue.read, mem.read);
-- native.peek(a [, {n, regions, classify}]): what n (8, at most 64) qwords
--   at a hold, a row each {address, offset, kind}: module (ptr, module, rva,
--   section, code), heap (ptr, region {type, protect, alloc_addr}; kind
--   mapped or image for such a region), value (hex; i32 and f32 pairs, f64,
--   a float false where implausible) or unreadable; {address, where, rows,
--   note?}. Each new region costs a tick (16 at most); regions false: none;
--   classify(rows, values): the host's own kinds first (unreal.peek).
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
    -- An object ref, its printed text, or a result row holding one, stands for the object's address.
    if type(x) == 'table' and x.ref ~= nil then x = x.ref
    elseif type(x) == 'table' and mtype(x.address) == 'integer' then return x.address end   -- a row with an address
    if type(x) == 'string' and sfind(x, '^0[xX]%x+$') then return tonumber(ssub(x, 3), 16) end
    if type(x) == 'string' and ue and ue.ref and sfind(x, '^ue:[^@%s]*@0[xX]%x+#%d') then
      local ok, r = pcall(ue.ref, x)
      if not ok then error(sformat('%s: %s', op, tostring(r)), 3) end
      x = r
    end
    if type(x) == 'userdata' and ue and ue.info then
      local ok, info = pcall(ue.info, x)
      if ok and info then return info.address end
    end
    error(sformat('%s: an address (an integer, "0x..." text, an object ref or its text), not %s', op, tostring(x)), 3)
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
  if not t then return {address = x, error = why} end
  local out = {address = x, table_addr = t, entries = {}, stop = 'count'}
  for slot = 0, n - 1 do
    local entry = qword(t + slot * 8)
    if not entry then out.stop = 'unreadable' break end
    local m = N.module(entry)
    if not (m and m.code) then out.stop, out.stop_value = 'not code', entry break end
    out.entries[#out.entries + 1] = {slot = slot, address = entry, module = m.name, rva = m.rva}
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
    if not p then return nil, {at = i, address = a, why = 'unreadable'} end
    if p == 0 then return nil, {at = i, address = a, why = 'null'} end
    a = p + offset
  end
  return a
end

-- Typed layouts: element types, their unpack format and size.
local Elements = {
  i8 = {'<i1', 1}, u8 = {'<I1', 1}, i16 = {'<i2', 2}, u16 = {'<I2', 2}, i32 = {'<i4', 4}, u32 = {'<I4', 4},
  i64 = {'<i8', 8}, u64 = {'<i8', 8}, f32 = {'<f', 4}, f64 = {'<d', 8}, ptr = {'<i8', 8},
}
local ElementNames = 'i8 u8 i16 u16 i32 u32 i64 u64 f32 f64 ptr'
local MaxLayout = 64 << 10   -- bytes one layout covers, at most
N.MaxLayout = MaxLayout

-- A layout name: letters, digits and _, not starting with a digit, an optional trailing '?'.
local function valid_name(name)
  local bare = sfind(name, '%?$') and ssub(name, 1, -2) or name
  return sfind(bare, '^[%a_][%w_]*$') ~= nil
end

-- "type[n] name" (count and name optional) or "pad n": a field, or nil and why.
local function parse_field(text)
  local words = {}
  for word in sgmatch(text, '%S+') do words[#words + 1] = word end
  if words[1] == 'pad' then
    local n = #words == 2 and tonumber(words[2]) or nil
    if mtype(n) ~= 'integer' or n < 1 or n > MaxLayout then return nil, 'pad takes a byte count: pad <n>' end
    return {count = n, size = n}
  end
  if #words == 0 then return nil, 'empty' end
  if #words > 2 then return nil, sformat("one name per field: '%s'", text) end
  local kind, count, array = words[1], 1, nil
  local base, n = string.match(kind, '^([%w_]+)%[([^%]]*)%]$')
  if base then
    count = tonumber(n)
    if mtype(count) ~= 'integer' or count < 1 or count > MaxLayout then
      return nil, sformat("bad count in '%s': type[n], n 1..%d", kind, MaxLayout)
    end
    kind, array = base, true
  end
  local element = Elements[kind]
  if not element then return nil, sformat("unknown type '%s' (%s)", kind, ElementNames) end
  local name = words[2]
  if name and not valid_name(name) then return nil, sformat("bad name '%s'", name) end
  return {type = kind, count = count, array = array, name = name, size = element[2] * count}
end
N.parse_field = parse_field

function N.layout(text)
  if type(text) ~= 'string' then error('native.layout: give layout text (u8 phase, pad 3, f32 duration)', 2) end
  local out, size, index, names = {fields = {}}, 0, 0, {}
  for part in sgmatch(text .. ',', '([^,]*),') do
    index = index + 1
    local field, why = parse_field(part)
    if not field then error(sformat('native.layout: field %d: %s', index, why), 2) end
    field.offset = size
    size = size + field.size
    if size > MaxLayout then error(sformat('native.layout: larger than %d bytes', MaxLayout), 2) end
    if field.name then
      local key = sfind(field.name, '%?$') and ssub(field.name, 1, -2) or field.name
      if names[key] then error(sformat("native.layout: name '%s' twice", field.name), 2) end
      names[key] = true
    end
    out.fields[#out.fields + 1] = field
  end
  out.size = size
  return out
end

-- One element of a field type from bytes at pos.
local function element(kind, bytes, pos)
  local v = sunpack(Elements[kind][1], bytes, pos)
  if kind == 'u64' and v < 0 then
    local q = (v >> 1) // 5   -- past a Lua integer: its decimal digits as text (unsigned division by 10)
    return sformat('%d%d', q, v - q * 10)
  end
  return v
end

-- A field's value from bytes at pos (1-based): one element, or a list for [n].
function N.field_value(field, bytes, pos)
  local step = Elements[field.type][2]
  if not field.array then return element(field.type, bytes, pos) end
  local out = {}
  for i = 1, field.count do out[i] = element(field.type, bytes, pos + (i - 1) * step) end
  return out
end

local function layout_of(layout, op)
  if type(layout) == 'string' then
    local ok, parsed = pcall(N.layout, layout)
    if not ok then error(sformat('%s: %s', op, parsed), 3) end
    return parsed
  end
  if type(layout) ~= 'table' or mtype(layout.size) ~= 'integer' or type(layout.fields) ~= 'table' then
    error(op .. ': layout is its text or native.layout(text)', 3)
  end
  return layout
end

local function unpack_layout(bytes, layout)
  local out = {}
  for _, f in ipairs(layout.fields) do
    if f.type then out[f.name or sformat('+0x%x', f.offset)] = N.field_value(f, bytes, f.offset + 1) end
  end
  return out
end

function N.unpack(bytes, layout)
  layout = layout_of(layout, 'native.unpack')
  if type(bytes) ~= 'string' or #bytes < layout.size then
    error(sformat('native.unpack: the layout is %d bytes, the bytes %s', layout.size,
                  type(bytes) == 'string' and tostring(#bytes) or 'missing'), 2)
  end
  return unpack_layout(bytes, layout)
end

function N.decode(a, layout)
  a = address(a, 'native.decode')
  layout = layout_of(layout, 'native.decode')
  return unpack_layout(mem.read(a, layout.size), layout)
end

-- peek: what a few qwords hold.
local PeekMax, PeekRegions = 64, 16
local PeekOptions = {'n:count', 'regions:boolean', 'classify:function'}
N.PeekMax = PeekMax

-- User-mode and past the null page: worth a readability check.
local function pointer_shaped(v) return v >= 0x10000 and v < 0x7fffffff0000 end
N.pointer_shaped = pointer_shaped

-- A float a field plausibly holds: zero, or a finite magnitude in 1e-6..1e9.
local function plausible(x)
  if x ~= x then return false end
  local m = x < 0 and -x or x
  return x == 0 or (m >= 1e-6 and m <= 1e9)
end

local function value_row(row, v)
  row.kind, row.hex = 'value', sformat('0x%x', v)
  if v == 0 then return end
  local bytes = string.pack('<i8', v)
  local lo, hi = sunpack('<i4i4', bytes)
  local f1, f2 = sunpack('<ff', bytes)
  local d = sunpack('<d', bytes)
  row.i32 = {lo, hi}
  row.f32 = {plausible(f1) and f1 or false, plausible(f2) and f2 or false}
  if d ~= 0 and plausible(d) then row.f64 = d end
end

local function qwords(a, n)
  local values = {}
  local ok, whole = pcall(mem.read, a, n * 8)
  for i = 1, n do
    if ok then
      values[i] = sunpack('<i8', whole, (i - 1) * 8 + 1)
    elseif mem.readable(a + (i - 1) * 8, 8) then
      local got, v = pcall(mem.u64, a + (i - 1) * 8)
      values[i] = got and v or nil
    end
  end
  return values
end

function N.peek(a, opts)
  a = address(a, 'native.peek')
  opts = check.options(opts, PeekOptions, 'native.peek') or {}
  local n = opts.n or 8
  if n > PeekMax then error('native.peek: n is 1 to ' .. PeekMax, 2) end
  local values, rows = qwords(a, n), {}
  for i = 1, n do
    local v, row = values[i], {address = a + (i - 1) * 8, offset = (i - 1) * 8}
    if v == nil then
      row.kind = 'unreadable'
    else
      local m = v ~= 0 and N.module(v)
      if m then
        row.kind, row.ptr, row.module, row.rva, row.section, row.code = 'module', v, m.name, m.rva, m.section, m.code
      elseif pointer_shaped(v) and mem.readable(v, 1) then
        row.kind, row.ptr = 'heap', v
      else
        value_row(row, v)
      end
    end
    rows[i] = row
  end
  if opts.classify then opts.classify(rows, values) end
  local note
  if opts.regions ~= false then
    local seen, asked, left = {}, 0, 0
    for _, row in ipairs(rows) do
      if row.kind == 'heap' then
        local r
        for _, s in ipairs(seen) do
          if row.ptr >= s.base and row.ptr - s.base < s.size then r = s break end
        end
        if not r and asked < PeekRegions then
          asked = asked + 1
          r = mem.region(row.ptr)   -- waits a tick
          if r then seen[#seen + 1] = r end
        elseif not r then
          left = left + 1
        end
        if r then
          row.region = {type = r.type, protect = r.protect, alloc_addr = r.alloc_addr}
          if r.type == 'mapped' or r.type == 'image' then row.kind = r.type end
        end
      end
    end
    if left > 0 then
      note = sformat('%d heap rows have no region: at most %d regions a call (peek fewer qwords)', left, PeekRegions)
    end
  end
  return {address = a, where = N.module(a), rows = rows, note = note}
end
