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
local sformat, sunpack, sbyte, schar, ssub, slower, smatch, sgmatch, srep =
  string.format, string.unpack, string.byte, string.char, string.sub, string.lower, string.match, string.gmatch,
  string.rep
local tconcat, tinsert = table.concat, table.insert

local MaxDepth = 3        -- arrays inside arrays
local MaxStructs = 6      -- structs inside structs (a widget style's brush colors sit five deep)
local MaxElements = 256
local DefaultElements = 16
local MaxStringChars = 4096
local MaxReadBytes = 16 << 20  -- element reads in one call

-- Scalar types: their unpack format and size.
local Scalars = {
  Int8Property = {'<i1', 1}, Int16Property = {'<i2', 2}, IntProperty = {'<i4', 4}, Int64Property = {'<i8', 8},
  UInt16Property = {'<I2', 2}, UInt32Property = {'<I4', 4}, UInt64Property = {'<i8', 8},
  FloatProperty = {'<f', 4}, DoubleProperty = {'<d', 8},
}
local Unsigned = {[1] = '<I1', [2] = '<I2', [4] = '<I4', [8] = '<i8'}
local Pointers = {ObjectProperty = true, ClassProperty = true, ObjectPtrProperty = true, ClassPtrProperty = true}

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
      local p = type(key) == 'string' and P.find_member(members, key)
      if p then return rawget(tbl, p.name) end
    end}
    Readable[members] = mt
  end
  return setmetatable(out, mt)
end

-- A live read can yield while decoding Lua-owned copies. Before following
-- a pointer from an older copy, check its source. After another yield,
-- check the root and every active source, from the outermost inwards.
local function invalid(ctx, why)
  ctx.invalid = why
  error(why, 0)
end

local function source_still(ctx, at, bytes)
  local ok, current = pcall(mem.read, at, #bytes)
  if not ok or current ~= bytes then
    invalid(ctx, sformat('unreal: the value at 0x%x changed between ticks; read it again', at))
  end
end

local function ref_still(ctx, ref)
  local ok, why = pcall(ue.info, ref)
  if not ok then invalid(ctx, why) end
end

local function resume(ctx)
  local ok, why = pcall(ctx.validate)
  if not ok then invalid(ctx, why) end
  for _, source in ipairs(ctx.sources) do
    if source.ref then ref_still(ctx, source.ref)
    else source_still(ctx, source.at, source.bytes) end
  end
  ctx.crossed = true
end

local function checkpoint(ctx)
  if ctx.validate and P.breathe() then resume(ctx) end
end

function P.live_value(ctx, validate)
  ctx.validate, ctx.sources, ctx.crossed, ctx.invalid = validate, {}, nil, nil
end

local function source_at(ctx, at, bytes)
  if ctx.crossed and at then source_still(ctx, at, bytes) end
end

local function keep_source(ctx, at, bytes)
  if ctx.sources and at then
    source_at(ctx, at, bytes)
    ctx.sources[#ctx.sources + 1] = {at = at, bytes = bytes}
  end
end

local function keep_ref(ctx, ref)
  if ctx.sources and ref then
    if ctx.crossed then ref_still(ctx, ref) end
    ctx.sources[#ctx.sources + 1] = {ref = ref}
  end
end

function P.release_sources(ctx, mark)
  if ctx.sources then
    for i = #ctx.sources, mark + 1, -1 do ctx.sources[i] = nil end
  end
  -- A stale source invalidates the live read even if a caller catches a
  -- regular decode error to display it under one of the requested paths.
  if ctx.invalid then error(ctx.invalid, 0) end
end

local function hex(bytes, ctx)
  local shown = {}
  for i = 1, mmin(#bytes, 16) do shown[i] = sformat('%02x', sbyte(bytes, i)) end
  local text = tconcat(shown, ' ')
  local out = {hex = text, byte_count = #bytes, truncated = #bytes > 16}
  if ctx and ctx.validate and #bytes > 4096 then
    for first = 1, #bytes, 4096 do
      if string.find(ssub(bytes, first, first + 4095), '[^\0]') then return out end
      checkpoint(ctx)
    end
    Zeroed[out] = true
  elseif not string.find(bytes, '[^\0]') then Zeroed[out] = true end
  return out
end

-- UTF-16LE to UTF-8 (lone surrogates become U+FFFD).
local function utf8_of(bytes, ctx)
  local out, n, i = {}, #bytes - #bytes % 2, 1
  local check_at = 256
  while i <= n do
    if ctx and i >= check_at then
      checkpoint(ctx)
      check_at = i + 256
    end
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
    if c < 0x80 then out[#out + 1] = schar(c)
    elseif c < 0x800 then out[#out + 1] = schar(0xC0 | (c >> 6), 0x80 | (c & 0x3F))
    elseif c < 0x10000 then out[#out + 1] = schar(0xE0 | (c >> 12), 0x80 | ((c >> 6) & 0x3F), 0x80 | (c & 0x3F))
    else out[#out + 1] = schar(0xF0 | (c >> 18), 0x80 | ((c >> 12) & 0x3F), 0x80 | ((c >> 6) & 0x3F), 0x80 | (c & 0x3F)) end
  end
  return tconcat(out)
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

local function object_row(r)
  local i = ue.info(r)
  return {ref = r, name = i.name, class = i.class_name}
end
P.object_row = object_row

-- A null pointer is false, not nil: a nil would drop the field from its
-- table (and leave a hole in an array), so it would read as no field at all.
local function pointer(address)
  if address == 0 then return false end
  local r = ue.object(address)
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

local function array(prop, bytes, ctx, depth, from, limit, at)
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
    local mark = ctx.sources and #ctx.sources or 0
    keep_source(ctx, at, bytes)
    local size = inner.elem_size
    local all, why = read(ctx, data + from * size, shown * size)
    if not all then
      P.release_sources(ctx, mark)
      out.rows_error = why
      ctx.truncated = true
      return out
    end
    for i = 0, shown - 1 do
      rows[i + 1] = decode(inner, ssub(all, i * size + 1, (i + 1) * size), ctx, depth + 1, 0, data + (from + i) * size)
    end
    P.release_sources(ctx, mark)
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
local function invocation_list(bytes, ctx, at)
  local data, count, capacity = sunpack('<i8i4i4', bytes)
  if count == 0 then return {count = 0, bound = {}} end
  if count < 0 or capacity < count or data == 0 or count > MaxInvocations then
    ctx.truncated = true
    return {count = count, error = 'not a valid invocation list'}
  end
  local shown = mmin(count, ctx.elements)
  local mark = ctx.sources and #ctx.sources or 0
  keep_source(ctx, at, bytes)
  local all, why = read(ctx, data, shown * 16)
  P.release_sources(ctx, mark)
  if not all then
    ctx.truncated = true
    return {count = count, error = why}
  end
  local out = {count = count, bound = {}}
  for i = 1, shown do out.bound[i] = delegate(all, (i - 1) * 16 + 1) end
  if shown < count then out.truncated = true end
  return out
end

-- A set's or map's sparse header: {data, num, max, bits[4], secondary, numBits, maxBits, firstFree, numFree}.
local function container(prop, bytes, ctx, depth, from, limit, address)
  local map = prop.type == 'MapProperty'
  local mark = ctx.sources and #ctx.sources or 0
  local function refused(why)
    P.release_sources(ctx, mark)
    ctx.truncated = true
    local out = hex(bytes, ctx)
    out.container_error = why
    return out
  end
  if #bytes < 0x38 then return refused('too small for a set header') end
  local data, num, max, b0, b1, b2, b3, secondary, numBits, maxBits, firstFree, numFree =
    sunpack('<i8i4i4I4I4I4I4i8i4i4i4i4', bytes)
  if num < 0 or max < num or num > (1 << 20) or numFree < 0 or numFree > num or numBits ~= num or maxBits < numBits or
     (num > 0 and data == 0) or (secondary == 0 and numBits > 128) then
    return refused('not a valid set header')
  end
  keep_source(ctx, address, bytes)
  local words = (num + 31) // 32
  local bits = {b0, b1, b2, b3}
  if secondary ~= 0 and words > 0 then
    local raw, why = read(ctx, secondary, words * 4)
    if not raw then return refused('allocation bits unreadable: ' .. why) end
    keep_source(ctx, secondary, raw)
    for w = 1, words do
      bits[w] = sunpack('<I4', raw, (w - 1) * 4 + 1)
      if (w & 255) == 0 then checkpoint(ctx) end
    end
  end
  local slots, occupied, count = {}, 0, num - numFree
  from = mmin(from or 0, count)
  local shown = mmin(limit or ctx.elements, count - from)
  for slot = 0, num - 1 do
    if ((bits[slot // 32 + 1] or 0) >> (slot % 32)) & 1 == 1 then
      occupied = occupied + 1
      if occupied > from and occupied <= from + shown then slots[#slots + 1] = slot end
    end
    if (slot & 255) == 255 then checkpoint(ctx) end
  end
  if occupied ~= count then return refused('allocation bits disagree with the free count') end
  if not prop.stride then
    -- The header still counts the elements; only their layout is unknown.
    P.release_sources(ctx, mark)
    ctx.truncated = true
    return {count = occupied, rows = {}, truncated = occupied > 0,
            rows_error = 'the element layout is unknown: the property gave no valid set or map layout'}
  end
  local out, rows = {count = occupied}, {}
  if shown > 0 then
    local stride, last = prop.stride, slots[shown]
    local all, why = read(ctx, data, (last + 1) * stride)
    if not all then
      P.release_sources(ctx, mark)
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
  P.release_sources(ctx, mark)
  out.rows = rows
  if from > 0 then out.from = from end
  if from + shown < occupied then
    out.truncated = true
    out.next = from + shown
  end
  return out
end

local function fstring(bytes, ctx, at)
  local data, count, capacity = sunpack('<i8i4i4', bytes)
  if data == 0 or count <= 1 then return '' end
  if count < 0 or count > capacity then return {error = 'not a valid string header'} end
  local chars = mmin(count - 1, MaxStringChars)
  source_at(ctx, at, bytes)
  local raw, why = read(ctx, data, chars * 2)
  if not raw then
    ctx.truncated = true
    return {error = 'the text is unreadable: ' .. why}
  end
  -- The text ends at its first NUL, as the engine's TCHAR* use of it does.
  for i = 1, #raw - 1, 2 do
    if sbyte(raw, i) == 0 and sbyte(raw, i + 1) == 0 then
      raw = ssub(raw, 1, i - 1)
      break
    end
    if (i & 255) == 255 then checkpoint(ctx) end
  end
  if chars < count - 1 then ctx.truncated = true end
  return utf8_of(raw, ctx)
end

-- FSoftObjectPath's layout, read from its own script struct once a session:
-- the asset as a TopLevelAssetPath (PackageName, AssetName, UE 5.1 on) or one
-- FName (AssetPathName, UE 5.0), then SubPathString; nil when it cannot be
-- read (the field groups off, no such struct).
local function soft_path_layout()
  local cached = P.soft_path
  if cached ~= nil then
    if cached == false or pcall(ue.info, cached.ref) then return cached or nil end
  end
  local layout = false
  local ok, found = pcall(U.find, {name = 'SoftObjectPath', exact = true, max = 8})
  for _, hit in ipairs(ok and found or {}) do
    local okm, members = pcall(P.members, hit.ref)
    local sized, _, size = pcall(ue.super, hit.ref)
    if okm and sized and size then
      local l = {ref = hit.ref, size = size}
      for _, m in ipairs(members) do
        if m.name == 'AssetPath' and m.struct then
          for _, inner in ipairs(P.members(m.struct)) do
            if inner.name == 'PackageName' then l.package = m.offset + inner.offset end
            if inner.name == 'AssetName' then l.asset = m.offset + inner.offset end
          end
        elseif m.name == 'AssetPathName' then
          l.package = m.offset
        elseif m.name == 'SubPathString' then
          l.sub = m.offset
        end
      end
      if l.package and l.sub then
        layout = l
        break
      end
    end
  end
  P.soft_path = layout
  return layout or nil
end
-- For a proxy's warm-up: the first lookup walks the object table, so it runs
-- before P.atomic, never inside a read.
P.soft_layout = soft_path_layout

-- FSoftObjectPtr: a weak pointer, then (after a tag on some engines) the
-- FSoftObjectPath at the end of the value. Its member offsets come from the
-- engine's own SoftObjectPath struct; without it, the 5.1 layout (40 bytes,
-- or 48 with a tag) is assumed.
local function soft(bytes, ctx, at, prop)
  local function text(offset)
    local index, number = sunpack('<i4i4', bytes, offset + 1)
    local n = ue.name(index, number)
    return (n and n ~= 'None') and n or ''
  end
  local tick = ctx.validate and rl.tick()
  local l = soft_path_layout()
  if tick and rl.tick() ~= tick then resume(ctx) end
  source_at(ctx, at, bytes)
  local path_at, package, asset, sub
  if l and l.size <= #bytes - 8 then
    path_at = #bytes - l.size
    package, asset, sub = path_at + l.package, l.asset and path_at + l.asset, path_at + l.sub
  else
    path_at = #bytes == 48 and 16 or 8
    package, asset, sub = path_at, path_at + 8, path_at + 16
  end
  local path = text(package)
  local a = asset and text(asset) or ''
  if a ~= '' then path = path == '' and a or (path .. '.' .. a) end
  local subpath
  local data, count = sunpack('<i8i4', bytes, sub + 1)
  if data ~= 0 and count > 1 and count <= 1024 then
    local raw = read(ctx, data, (count - 1) * 2)
    if raw then
      subpath = utf8_of(raw, ctx)
      path = path .. ':' .. subpath
    end
  end
  if path == '' then return false end
  source_at(ctx, at, bytes)
  local index, serial = sunpack('<i4i4', bytes)
  local object = weak(index, serial)
  if not object or object.gone then return {path = path} end
  local why = P.soft_mismatch(object.ref, path, subpath, prop)
  if why then return {path = path, mismatch = why} end
  return {path = path, object = object}
end

-- Why a soft pointer's resolved object is not the one its path names (its
-- weak part is a cache: a stale or reused index can name another object),
-- or nil: the object's name is the path's last name, its outermost outer
-- the package, and its class the property's (a soft object property).
local function last_name(text)
  return smatch(text, '([^%.:]+)$') or text
end
function P.soft_mismatch(r, path, subpath, prop)
  local info = ue.info(r)
  local main = subpath and ssub(path, 1, #path - #subpath - 1) or path
  local want = last_name(subpath or main)
  local package = smatch(main, '^([^%.]+)%.') or main
  local function says(what)
    return sformat('its weak part names %s (%s), not %s: %s; find the loaded one by path (unreal.find{name = %q, '
                   .. 'exact = true}) or treat it as not loaded', info.name, info.class_name or '?', path, what, want)
  end
  if info.name ~= want then return says('another name') end
  local up, outermost = info.outer, nil
  for _ = 1, 32 do
    if not up then break end
    outermost = up
    up = ue.info(up).outer
  end
  if not subpath and outermost and ssub(package, 1, 1) == '/' then
    -- A package's name is its whole path, or its last part with path_name beside it.
    local top = ue.info(outermost)
    if top.name ~= package and top.path_name ~= package and
       not (top.path_name == nil and top.name == smatch(package, '([^/]+)$')) then
      return says('another package')
    end
  end
  if prop and prop.type == 'SoftObjectProperty' and prop.class and not U.derives(r, ue.info(prop.class).name) then
    return says('not a ' .. ue.info(prop.class).name)
  end
end

local function struct_value(prop, bytes, ctx, depth, nest, at)
  local t = prop.struct
  if not t or nest >= MaxStructs then return hex(bytes, ctx) end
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
    return hex(bytes, ctx)
  end
  local lone = lone_name(members)
  if lone then
    if lone.offset + 8 > #bytes then return nil end
    return decode(lone, ssub(bytes, lone.offset + 1, lone.offset + 8), ctx, depth, nest + 1, at and at + lone.offset)
  end
  local tags = tag_list(members, ctx)
  if tags then
    if tags.offset + 16 > #bytes then return nil end
    local list = array(tags, ssub(bytes, tags.offset + 1, tags.offset + 16), ctx, depth + 1, nil, nil,
                       at and at + tags.offset)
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
local function instanced(bytes, ctx, depth, nest, at)
  local mark = ctx.sources and #ctx.sources or 0
  source_at(ctx, at, bytes)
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
  keep_source(ctx, at, bytes)
  keep_ref(ctx, r)
  out.value = struct_value({struct = r}, raw, ctx, depth, nest + 1, data)
  P.release_sources(ctx, mark)
  return out
end

-- One value from its bytes: depth counts arrays above it, nest structs.
decode = function(prop, bytes, ctx, depth, nest, at)
  depth, nest = depth or 0, nest or 0
  local t, n = prop.type, #bytes
  if n == 0 then return nil end
  if ctx.validate then
    ctx.steps = (ctx.steps or 0) + 1
    if (ctx.steps & 7) == 0 or t == 'TextProperty' or (ctx.steps == 1 and t == 'StructProperty') then checkpoint(ctx) end
  end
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
    if n ~= scalar[2] then return hex(bytes, ctx) end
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
    if mtype(v) ~= 'integer' then return hex(bytes, ctx) end
    local name = prop.enum and P.enum_name(prop.enum, v, ctx)
    if name then return {value = v, name = name} end
    return v
  end
  if (Pointers[t] and n == 8) or (t == 'InterfaceProperty' and n == 16) then
    source_at(ctx, at, bytes)
    return pointer((sunpack('<i8', bytes)))
  end
  if t == 'WeakObjectProperty' and n == 8 then
    source_at(ctx, at, bytes)
    return weak(sunpack('<i4i4', bytes))
  end
  if t == 'NameProperty' and n == 8 then return name_of(sunpack('<i4i4', bytes)) end
  if t == 'StrProperty' and n == 16 then return fstring(bytes, ctx, at) end
  if t == 'TextProperty' then
    -- Through the engine (ue.text), at the value's address, in this step: a
    -- localized text keeps no inline string, and bytes kept across a yield
    -- could name text data freed since.
    if not at then return {text = false, error = 'not read from memory: ue.text reads an FText where it lives'} end
    source_at(ctx, at, bytes)
    local ok, text = pcall(ue.text, at)
    if ok then return text end
    return {text = false, error = tostring(text)}
  end
  if t == 'DelegateProperty' and n == 16 then
    source_at(ctx, at, bytes)
    return delegate(bytes, 1)
  end
  if (t == 'MulticastInlineDelegateProperty' or t == 'MulticastDelegateProperty') and n == 16 then
    return invocation_list(bytes, ctx, at)
  end
  if t == 'MulticastSparseDelegateProperty' and n >= 1 then
    return {sparse = true, bound = sbyte(bytes, 1) ~= 0}
  end
  if (t == 'SoftObjectProperty' or t == 'SoftClassProperty') and (n == 40 or n == 48) then return soft(bytes, ctx, at, prop) end
  if t == 'ArrayProperty' and n == 16 then
    if depth >= MaxDepth then return {count = (sunpack('<i4', bytes, 9)), truncated = true} end
    return array(prop, bytes, ctx, depth, nil, nil, at)
  end
  if (t == 'SetProperty' or t == 'MapProperty') and depth < MaxDepth then return container(prop, bytes, ctx, depth, nil, nil, at) end
  if t == 'StructProperty' then
    local mark = ctx.sources and #ctx.sources or 0
    keep_ref(ctx, prop.struct)
    local out
    if prop.struct and n == 16 and ue.info(prop.struct).name == 'InstancedStruct' then
      out = instanced(bytes, ctx, depth, nest, at)
    else
      out = struct_value(prop, bytes, ctx, depth, nest, at)
    end
    P.release_sources(ctx, mark)
    return out
  end
  return hex(bytes, ctx)
end
P.decode = decode

local DecodeOptions = {'elements', 'nonzero', 'at'}
function U.decode(prop, bytes, opts)
  check.options(opts, DecodeOptions, 'unreal.decode')
  return decode(prop, bytes, context(opts), 0, 0, opts and opts.at)
end

-- A path's steps: {name, index?} each; 'A.B[2].C'.
local function steps_of(path)
  local out = {}
  for part in sgmatch(path, '[^%.]+') do
    local name, index = smatch(part, '^([^%[]+)%[(%d+)%]$')
    if name then out[#out + 1] = {name = name, index = tonumber(index)}
    else out[#out + 1] = {name = part} end
  end
  if #out == 0 then error('unreal.get: an empty path', 3) end
  return out
end

-- A class's default object as get's error names it: its path name and
-- address, the text a next get takes (Default__<Class> when its pointer
-- does not read); nil when info is no class.
local function default_object_text(info)
  local ok, is_class = pcall(function() return info.class and U.derives(info.class, 'Class') end)
  if not (ok and is_class) then return nil end
  local okd, text = pcall(function()
    local at = ue.layout().reflection.default_object
    local cdo = at and mem.ptr(info.address + at)
    local d = cdo and ue.object(cdo)
    return d and sformat('%s (0x%x)', P.path(ue.info(d)), cdo)
  end)
  return okd and text or ('Default__' .. info.name)
end

-- Values live in instances: a class or struct object holds its type, not
-- values of its fields, so get refuses it with where to look instead (a
-- class: its default object's path too, for the next get).
function P.instance(x)
  local r = U.ref(x)
  if P.function_of(r) then
    error(sformat('unreal.get: %s is a Function, holding no field values: unreal.get with no path gives its '
                  .. 'flags, exec and params', ue.info(r).name), 3)
  end
  if P.is_struct(r) then
    local info = ue.info(r)
    local cdo = default_object_text(info)
    error(sformat("unreal.get: %s is a %s, not an instance: its values live in its instances (unreal.find{class = '%s'})%s",
                  info.name, info.class_name or 'struct', info.name,
                  cdo and (' or its default object ' .. cdo) or ''), 3)
  end
  return r
end

-- Where a path leads: the property, the address of its value, and the
-- object that holds it with its address (for a checked read when the value
-- lies in an object's own memory; nil once an array element is reached).
local function live_object(ctx, r)
  P.live_value(ctx, function() ue.info(r) end)
end

function P.resolve(x, path, memo, ctx)
  local r = P.instance(x)
  if ctx then live_object(ctx, r) end
  local base = ue.info(r).address
  return P.resolve_at(U.type(r), base, path, memo, r, base, ctx)
end

-- The same from a value of struct t at address base (a data table's row):
-- holder and holder_base name the object holding it, nil for memory no
-- object owns.
function P.resolve_at(t, base, path, memo, holder, holder_base, ctx)
  local prop
  local steps = steps_of(path)
  local i = 0
  while i < #steps do
    i = i + 1
    local step = steps[i]
    if ctx then keep_ref(ctx, t) end
    -- An FInstancedStruct: on into its payload ('value' names it, as get shows it).
    if ue.info(t).name == 'InstancedStruct' and not P.member(t, step.name, memo) then
      local bytes = mem.read(base, 16)
      if ctx then keep_source(ctx, base, bytes) end
      local kind, data = sunpack('<i8i8', bytes)
      local payload = kind ~= 0 and ue.object(kind)
      if not payload or data == 0 then error('unreal.get: the InstancedStruct before ' .. step.name .. ' is empty', 3) end
      t, base, holder = payload, data, nil
      if step.name == 'value' and not step.index then
        if i == #steps then
          -- The payload itself: a struct of the payload's type at its memory.
          local size = 0
          for _, m in ipairs(P.members(t, memo)) do size = mmax(size, m.offset + m.size) end
          if size == 0 then error('unreal.get: the InstancedStruct holds ' .. ue.info(t).name .. ', no fields', 3) end
          return {type = 'StructProperty', struct = t, size = size, elem_size = size, dim = 1}, base, nil, nil
        end
        i = i + 1
        step = steps[i]
      end
      if ctx then keep_ref(ctx, t) end
    end
    local found, known = P.member(t, step.name, memo)
    if not found then
      local row = P.native_member(t, step.name, memo)
      if row then return P.native_step(row, step, i == #steps, base, holder, holder_base) end
    end
    if not found then
      error(sformat('unreal.get: no field %s in %s%s (fields by class: %s)', step.name, ue.info(t).name,
                    check.hint(step.name, P.member_names(t, memo)), known), 3)
    end
    prop = found
    local at = base + prop.offset
    if step.index then
      if prop.type == 'ArrayProperty' then
        local bytes = mem.read(at, 12)
        if ctx then keep_source(ctx, at, bytes) end
        local data, count = sunpack('<i8i4', bytes)
        if step.index >= count then error(sformat('unreal.get: %s has %d elements', step.name, count), 3) end
        prop = prop.inner
        at = data + step.index * prop.elem_size
      elseif prop.dim > 1 then
        if step.index >= prop.dim then error(sformat('unreal.get: %s has %d elements', step.name, prop.dim), 3) end
        local one = {}
        for k, v in pairs(prop) do one[k] = v end
        one.dim, one.size = 1, prop.elem_size
        at = at + step.index * prop.elem_size
        prop = one
      else
        error(sformat('unreal.get: %s is no array (%s)', step.name, prop.type), 3)
      end
      holder = nil
    end
    if i < #steps then
      if prop.type == 'StructProperty' and prop.struct then
        base, t = at, prop.struct
      elseif Pointers[prop.type] or prop.type == 'WeakObjectProperty' then
        local target
        if prop.type == 'WeakObjectProperty' then
          local bytes = mem.read(at, 8)
          if ctx then keep_source(ctx, at, bytes) end
          local w = weak(sunpack('<i4i4', bytes))
          target = w and w.ref
        else
          local bytes = mem.read(at, 8)
          if ctx then keep_source(ctx, at, bytes) end
          local p = sunpack('<i8', bytes)
          target = p ~= 0 and ue.object(p)
        end
        if not target then error(sformat('unreal.get: %s is null or names no object', step.name), 3) end
        if ctx then keep_ref(ctx, target) end
        base, t, holder = ue.info(target).address, U.type(target), target
        holder_base = base
      else
        error(sformat('unreal.get: %s is %s: nothing below it', step.name, prop.type), 3)
      end
    end
    if i == #steps then return prop, at, holder, holder_base end
  end
end

-- A path ending at a host-named native member: a prop standing for it (one element with an index).
function P.native_step(row, step, last, base, holder, holder_base)
  if row.refused then error(sformat('unreal.get: native member %s is refused: %s', row.name, row.refused), 4) end
  if not last then error(sformat('unreal.get: %s is a native member: nothing below it', row.name), 4) end
  local field, index = row.m.field, step.index
  local size = field.size
  if index ~= nil then
    if not field.array then error(sformat('unreal.get: native member %s is no array', row.name), 4) end
    if index >= field.count then error(sformat('unreal.get: %s has %d elements', row.name, field.count), 4) end
    size = field.size // field.count
  end
  local at = base + row.offset + (index or 0) * size
  return {native = row, index = index, size = size}, at, holder, holder_base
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

function P.get_one(x, path, memo, opts)
  local ctx = context(opts)
  ctx.memo = memo or ctx.memo
  local prop, at, holder, base = P.resolve(x, path, ctx.memo, ctx)
  return value_at(prop, at, holder, base, ctx)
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
  local ctx = context(opts)
  P.instance(x)
  if type(path) == 'string' then
    local prop, at, holder, base = P.resolve(x, path, ctx.memo, ctx)
    return value_at(prop, at, holder, base, ctx)
  end
  if type(path) == 'table' then
    local out = {}
    for _, p in ipairs(path) do
      local ok, v = pcall(P.get_one, x, p, ctx.memo, opts)
      if ok then out[p] = v else out[p] = {error = tostring(v)} end
    end
    return out
  end
  -- Every field: the object's bytes once, each field decoded from them.
  local r = U.ref(x)
  live_object(ctx, r)
  local t = U.type(r)
  keep_ref(ctx, t)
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
  -- A DataTable's rows sit in its RowMap, no reflected field: say where they are.
  if P.table_rows_note then
    local note = P.table_rows_note(r)
    if note and out.RowMap == nil then out.RowMap = note end
  end
  return readable(out, members)
end

-- unreal.entries(x, path [, first [, n [, opts]]]): {count, rows, next?} of the array, set or map at path;
-- n counts its own rows only, opts.elements the rows of each container nested in them.
local EntriesOptions = {'elements', 'nonzero'}
function U.entries(x, path, first, n, opts)
  P.enter()
  check.options(opts, EntriesOptions, 'unreal.entries')
  if n ~= nil and (mtype(n) ~= 'integer' or n < 1) then error('unreal.entries: n is a row count from 1', 2) end
  local ctx = context(opts)
  local prop, at, holder, base = P.resolve(x, path, ctx.memo, ctx)
  local bytes
  if holder then bytes = ue.read(holder, at - base, prop.size) else bytes = mem.read(at, prop.size) end
  local limit = mmin(n or MaxElements, MaxElements)
  if prop.type == 'ArrayProperty' then return array(prop, bytes, ctx, 0, first or 0, limit, at) end
  if prop.type == 'SetProperty' or prop.type == 'MapProperty' then return container(prop, bytes, ctx, 0, first or 0, limit, at) end
  error(sformat('unreal.entries: %s is %s, no array, set or map', path, prop.type), 2)
end
