-- names.lua: a host's readable names and native members for the ue library
-- (unreal.*). The client sends the part of the host's names map a call
-- mentions and the whole native members file ahead of the call (its
-- prelude); a host that supplies neither changes nothing here.
-- Readable names: a path step, a field or function on a proxy, unreal.refs'
--   name and fn,
--   unreal.field's name, a function name to call, a class filter
--   (unreal.find{class}, each) and an exact object name take a readable
--   name where reflection holds the raw one; an entry naming an owner, a
--   type or a size applies only to a member that matches them.
-- Native members: names for state reflection does not list, from the
--   host's file: unreal.fields rows and unreal.get (every field, or a path
--   ending at one) show each on the class chain declaring the fields around
--   it as {native = true, ...}; one overlapping a reflected field or past
--   the class size shows refused (why) and no value; stale: labelled under
--   another build of the process image.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem, rl, native = ue, mem, rl, native
local type, ipairs, pcall, error = type, ipairs, pcall, error
local sformat, slower, ssub, sfind = string.format, string.lower, string.sub, string.find
local tsort = table.sort

-- Readable name (lower case, no trailing '?') -> {{raw, owners?, type?, size?}}; kept for the session.
P.aliases = P.aliases or {}
-- Raw name -> {{name (readable, lower case), raw, owners?, type?, size?}}: the same entries the other way.
P.readables = P.readables or {}

local function bare(name)
  name = slower(name)
  if sfind(name, '%?$') then name = ssub(name, 1, -2) end
  return name
end

-- The prelude's rows: {readable, raw, owners (a list) or false, type or false, size or false}.
function P.names_add(rows)
  for _, row in ipairs(rows) do
    local key = bare(row[1])
    local list = P.aliases[key]
    if not list then list = {} P.aliases[key] = list end
    local seen = false
    for _, e in ipairs(list) do
      if e.raw == row[2] and e.type == (row[4] or nil) and e.size == (row[5] or nil) then seen = true break end
    end
    if not seen then
      local e = {raw = row[2], owners = row[3] or nil, type = row[4] or nil, size = row[5] or nil, name = key}
      list[#list + 1] = e
      local back = P.readables[e.raw]
      if not back then back = {} P.readables[e.raw] = back end
      back[#back + 1] = e
    end
  end
end

-- Whether alias entry e names member p ({name, owner?, type?, size?}).
local function fits(e, p)
  if p.name ~= e.raw then return false end
  if e.type and p.type ~= e.type then return false end
  if e.size and p.size ~= e.size then return false end
  if e.owners then
    for _, owner in ipairs(e.owners) do
      if owner == p.owner then return true end
    end
    return false
  end
  return true
end

-- The member of list a readable name names, or nil.
function P.alias_find(list, want)
  local entries = type(want) == 'string' and P.aliases[bare(want)]
  if not entries then return nil end
  for _, e in ipairs(entries) do
    for _, p in ipairs(list) do
      if fits(e, p) then return p end
    end
  end
end

-- The readable names (lower case) the call's prelude gives member p ({name, owner?, type?, size?}), or nil.
function P.readables_of(p)
  local entries = P.readables[p.name]
  if not entries then return nil end
  local out
  for _, e in ipairs(entries) do
    if fits(e, p) then
      out = out or {}
      out[#out + 1] = e.name
    end
  end
  return out
end

-- The raw names a readable one stands for whatever the owner (class and object names), or nil.
function P.alias_raws(want)
  local entries = type(want) == 'string' and P.aliases[bare(want)]
  if not entries then return nil end
  local out = {}
  for _, e in ipairs(entries) do
    if not e.owners and not e.type and not e.size then out[#out + 1] = e.raw end
  end
  return #out > 0 and out or nil
end

-- Every raw name a readable one stands for, whatever owner, type or size it names (a name constant, a
-- function by name), or nil.
function P.alias_any(want)
  local entries = type(want) == 'string' and P.aliases[bare(want)]
  if not entries then return nil end
  local out = {}
  for _, e in ipairs(entries) do out[#out + 1] = e.raw end
  return #out > 0 and out or nil
end

-- Native members: the host file's lines as the prelude sends them, replaced each call.
P.natives = P.natives or {}

-- rows: {owner, offset, type text, name, timestamp, line}; a later row for the same owner and offset replaces
-- an earlier one; a malformed one is kept with its problem.
function P.natives_set(rows)
  local list, at = {}, {}
  for _, row in ipairs(rows) do
    local owner, offset, kind, name, stamp, line = row[1], row[2], row[3], row[4], row[5], row[6]
    local field, why = native.parse_field(kind .. ' ' .. name)
    if field and not field.type then field, why = nil, 'a member is a type, not a pad' end
    local m = {owner = owner, offset = offset, kind = kind, name = name, stamp = stamp, line = line,
               field = field, problem = why}
    if field then m.size = field.size end
    local key = owner .. '\n' .. offset
    if at[key] then list[at[key]] = m else list[#list + 1] = m at[key] = #list end
  end
  P.natives = list
end

-- The process image's PE timestamp, read once a tick.
local stamp_seen = {tick = -1}
function P.image_stamp()
  local tick = rl.tick()
  if stamp_seen.tick ~= tick then
    local m = mem.modules()[1]
    local value = false
    if m and mem.readable(m.base + 0x3c, 4) then
      local pe = m.base + mem.i32(m.base + 0x3c)
      if mem.readable(pe + 8, 4) then value = mem.u32(pe + 8) end
    end
    stamp_seen.tick, stamp_seen.value = tick, value
  end
  return stamp_seen.value or nil
end

-- Whether an owner text names a struct of the chain (its name, or a readable name of it).
local function owner_in(owner, chain)
  if chain[owner] then return owner end
  for _, raw in ipairs(P.alias_raws(owner) or {}) do
    if chain[raw] then return raw end
  end
end

-- A member checked against the struct t: why it is refused (nil when shown).
local function problem(m, reflected, size)
  if m.problem then return m.problem end
  local first, last = m.offset, m.offset + m.size
  for _, p in ipairs(reflected) do
    if p.size and p.size > 0 and p.offset < last and p.offset + p.size > first then
      return sformat('overlaps reflected %s:%s at 0x%x', p.owner, p.name, p.offset)
    end
  end
  if size and last > size then return sformat('ends at 0x%x, past the class size 0x%x', last, size) end
end

-- The native members on t's class chain, by offset: {name, owner, offset, size, type, native = true,
-- unconfirmed?, stale?, refused?} rows, each with its parsed field (m).
function P.native_members(t, memo)
  if #P.natives == 0 then return {} end
  local chain, size, r, depth = {}, nil, t, 0
  while r and depth < 64 do
    chain[ue.info(r).name] = true
    local ok, up, own = pcall(ue.super, r)
    if depth == 0 and ok then size = own end
    r = ok and up or nil
    depth = depth + 1
  end
  local out, reflected, now = {}, nil, nil
  for _, m in ipairs(P.natives) do
    local owner = owner_in(m.owner, chain)
    if owner then
      reflected = reflected or P.members(t, memo)
      now = now or P.image_stamp() or false
      local row = {name = m.name, owner = owner, offset = m.offset, size = m.size or 0, type = m.kind,
                   native = true, m = m}
      if sfind(m.name, '%?$') then row.unconfirmed = true end
      if now and m.stamp ~= now then row.stale = true end
      row.refused = problem(m, reflected, size)
      out[#out + 1] = row
    end
  end
  tsort(out, function(a, b) return a.offset < b.offset end)
  return out
end

-- The native member a path step names (its name, the trailing '?' optional), or nil.
function P.native_member(t, name, memo)
  if #P.natives == 0 then return nil end
  local want = bare(name)
  for _, row in ipairs(P.native_members(t, memo)) do
    if bare(row.name) == want then return row end
  end
end

-- A native member's value from bytes holding it at pos (1-based); index: one element of an [n] member.
function P.native_value(row, bytes, pos, index)
  local field = row.m.field
  if index == nil then return native.field_value(field, bytes, pos) end
  local one = {type = field.type, count = 1}
  return native.field_value(one, bytes, pos + index * (field.size // field.count))
end

-- Where a new member line goes: the object's class chain checked, its owner (the struct declaring the
-- reflected field before the offset, else the first one), the parsed field and the image's timestamp.
-- Raises when the member overlaps a reflected field or ends past the class size.
function P.native_place(x, offset, text)
  if math.type(offset) ~= 'integer' or offset < 0 then error('native member: offset is an integer, 0 or more', 0) end
  local field, why = native.parse_field(text)
  if not field then error('native member: ' .. why, 0) end
  if not field.type then error('native member: a member is a type, not a pad', 0) end
  if not field.name then error('native member: give a name after the type (f64[3] Start)', 0) end
  local t = U.type(x)
  local reflected = P.members(t)
  local _, size = ue.super(t)
  local m = {offset = offset, size = field.size}
  local refused = problem(m, reflected, size)
  if refused then error('native member: ' .. refused, 0) end
  local owner
  for _, p in ipairs(reflected) do
    if p.offset <= offset and (not owner or p.offset >= owner.offset) then owner = p end
  end
  if not owner then
    for _, p in ipairs(reflected) do
      if not owner or p.offset < owner.offset then owner = p end
    end
  end
  return {owner = owner and owner.owner or ue.info(t).name, offset = offset,
          type = field.array and sformat('%s[%d]', field.type, field.count) or field.type,
          name = field.name, timestamp = P.image_stamp() or 0}
end
