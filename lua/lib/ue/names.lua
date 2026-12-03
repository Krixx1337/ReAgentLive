-- names.lua: a host's display names and native members for the ue library
-- (unreal.*). Both are optional; a host that supplies neither changes
-- nothing here.
-- Display names: a host's map from raw names to display names, which the
--   agent loads from its names file (mods/<exe>/names.txt) into its dict
--   `names` at its first session; each session's library turns it on when
--   held (P.names_use, which a chunk may also call with another dict's id).
--   Every function that shows, compares, searches or looks up a name goes through
--   the functions below, so a display name works wherever a raw one does:
--   unreal.display(raw): the display name a raw one has everywhere, else raw;
--   unreal.raw(name): the raw name a display name stands for everywhere, else
--     name (any case, a trailing '?' optional);
--   an entry naming an owner, a type or a size applies only to a member that
--   matches them (P.display_member, P.find_member, P.find_field). A blueprint member
--   (Name_<n>_<32 hex>) also answers to Name there, with or without a map,
--   when no other member has that short name. Values keep raw names
--   (pairs gives raw keys); decoded structs also read by display name, text
--   searches match display names, and "did you mean" suggests them. With no
--   map, P.names_map is nil and each function returns its input; a loop tests
--   P.names_map once, not per name.
-- Native members: names for state reflection does not list, from the
--   host's file (each chunk call's prelude sets them; tick mods have none): unreal.fields rows and unreal.get (every field, or a path
--   ending at one) show each on the class chain declaring the fields around
--   it as {native = true, ...}; one overlapping a reflected field or past
--   the class size shows refused (why) and no value; stale: labelled under
--   another build of the process image.
-- unreal.native_line(x, offset, 'type Name'): checks a new native member
--   on x's class chain (raises when it overlaps a reflected field or ends
--   past the class size; type one typed-layout field, a trailing ? on Name
--   when unconfirmed) and returns {line, owner, offset, type, name,
--   timestamp}: append line to the host's native members file yourself.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem, rl, native = ue, mem, rl, native
local type, ipairs, next, pcall, error, tonumber, select = type, ipairs, next, pcall, error, tonumber, select
local sformat, slower, ssub, sfind, smatch, sgmatch, sbyte =
  string.format, string.lower, string.sub, string.find, string.match, string.gmatch, string.byte
local tsort = table.sort
local dict_size, dict_get, dict_keys, dict_search = rl.dict_size, rl.dict_get, rl.dict_keys, rl.dict_search

local function bare(name)
  name = slower(name)
  if sfind(name, '%?$') then name = ssub(name, 1, -2) end
  return name
end

-- The map in use: its agent dict id, or nil (no map: every name is its own).
P.names_map = P.names_map
-- Lookups already made against it, by raw name, by bare display name and by search text.
local Memo = 8192          -- names kept per table, then it starts over
local memo = {raw = {}, display = {}, search = {}, n = 0, id = nil}

-- The map id in use (nil: none). Raises when the agent holds no dict of that id.
P.NamesMissing = 'names map not held: '
function P.names_use(id)
  if id ~= nil and not dict_size then
    error('unreal: this agent has no rl.dict_load, which display names need: build it again and inject it', 0)
  end
  if id ~= nil and not dict_size(id) then error(P.NamesMissing .. id, 0) end
  P.names_map = id
  if memo.id ~= id then memo = {raw = {}, display = {}, search = {}, n = 0, id = id} end
  check.display = id and U.display or nil
end

local function remember(t, key, value)
  if memo.n >= Memo then
    memo.raw, memo.display, memo.search, memo.n = {}, {}, {}, 0
    t = nil
  end
  memo.n = memo.n + 1
  if t then t[key] = value end
  return value
end

-- An entry from a dict row: {raw, name, owners?, type?, size?}; extra: 'owner owner\ttype\tsize'.
local function entry(raw, name, extra)
  local e = {raw = raw, name = name}
  if extra then
    local owners, kind, size = smatch(extra, '^([^\t]*)\t([^\t]*)\t([^\t]*)$')
    if owners and owners ~= '' then
      e.owners = {}
      for owner in sgmatch(owners, '%S+') do e.owners[#e.owners + 1] = owner end
    end
    if kind and kind ~= '' then e.type = kind end
    if size and size ~= '' then e.size = tonumber(size) end
    e.guarded = e.owners ~= nil or e.type ~= nil or e.size ~= nil
  end
  return e
end

-- Groups of n values from a lookup's results, as lists.
local function groups(n, ...)
  local out, count = {}, select('#', ...)
  for i = 1, count, n do out[#out + 1] = {select(i, ...)} end
  return out
end

-- The entries naming raw (a list, maybe empty).
local function by_raw(raw)
  local found = memo.raw[raw]
  if found then return found end
  found = {}
  for _, row in ipairs(groups(2, dict_get(P.names_map, raw))) do found[#found + 1] = entry(raw, row[1], row[2] or nil) end
  return remember(memo.raw, raw, found)
end

-- The entries whose display name is name (any case, a trailing '?' optional).
local function by_display(name)
  local key = bare(name)
  local found = memo.display[key]
  if found then return found end
  found = {}
  for _, probe in ipairs{key, key .. '?'} do
    for _, row in ipairs(groups(3, dict_keys(P.names_map, probe))) do
      found[#found + 1] = entry(row[1], row[2], row[3] or nil)
    end
  end
  return remember(memo.display, key, found)
end

-- Whether entry e names member p ({name, owner?, type?, size?}).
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

-- unreal.display(raw): the display name the host's map gives raw everywhere, else raw (any value but text: as is).
function U.display(raw)
  if not P.names_map or type(raw) ~= 'string' then return raw end
  for _, e in ipairs(by_raw(raw)) do
    if not e.guarded then return e.name end
  end
  return raw
end

-- unreal.raw(name): the raw name a display name stands for everywhere, else name.
function U.raw(name)
  if not P.names_map or type(name) ~= 'string' then return name end
  for _, e in ipairs(by_display(name)) do
    if not e.guarded then return e.raw end
  end
  return name
end

-- The display name of member p ({name, owner?, type?, size?}): a plain entry's, or one whose owner, type and
-- size match; nil when none.
function P.display_member(p)
  if not P.names_map then return nil end
  for _, e in ipairs(by_raw(p.name)) do
    if fits(e, p) then return e.name end
  end
end

-- A blueprint member's name is Name_<index>_<32 hex digits>; its short name is Name.
local GuidTail = '^(.-)_%d+_' .. string.rep('%x', 32) .. '$'
function P.short_name(name)
  return smatch(name, GuidTail) or name
end

-- The one name of names (a list of text) whose short name is want (any case) and that has a suffix, or nil;
-- two such names raise "ambiguous want: a, b" (only those).
-- Rows of a list as names: key names the field holding it (nil: the list holds the names). A name without the
-- suffix is rejected by one byte compare, so a list with none costs about nothing.
local function pick(list, want, key)
  local lower, hits, rows = nil, nil, nil
  for _, item in ipairs(list) do
    local name = key and item[key] or item
    if #name >= 36 and sbyte(name, #name - 32) == 95 then   -- '_' before the 32 hex digits
      local short = smatch(name, GuidTail)
      if short then
        lower = lower or slower(want)
        if slower(short) == lower then
          hits, rows = hits or {}, rows or {}
          hits[#hits + 1], rows[#rows + 1] = name, item
        end
      end
    end
  end
  if hits and #hits > 1 then
    tsort(hits)
    error(sformat('ambiguous %s: %s', want, table.concat(hits, ', ')), 0)
  end
  return hits and hits[1], rows and rows[1]
end

function P.short_pick(names, want) return (pick(names, want)) end

-- Member m of members as a message names it: its display name, else its short name when no other member has
-- that short name (any case; a path takes it), else its raw name.
function P.member_label(m, members)
  local shown = P.display_member(m)
  if shown then return shown end
  local short = P.short_name(m.name)
  if short == m.name then return short end
  local lower = slower(short)
  for _, o in ipairs(members) do
    if o ~= m and slower(P.short_name(o.name)) == lower then return m.name end
  end
  return short
end

-- The member of list whose display name is want, or nil (an identity with no map).
function P.find_member(list, want)
  if not P.names_map or type(want) ~= 'string' then return nil end
  for _, e in ipairs(by_display(want)) do
    for _, p in ipairs(list) do
      if fits(e, p) then return p end
    end
  end
end

-- The member of struct or class list (rows with a name) that want stands for, or nil: a display name the
-- host's names give, else a blueprint member's short name (P.short_name). An exact or any-case name is the
-- caller's first step. Two members with one short name raise (P.short_pick).
function P.find_field(list, want)
  if type(want) ~= 'string' then return nil end
  local shown = P.find_member(list, want)
  if shown then return shown end
  local _, member = pick(list, want, 'name')
  return member
end

-- The raw names a display name stands for: everywhere (a class, an object), or with any, whatever owner, type
-- or size it names (a name constant, a function by name); nil when none.
function P.raw_names(want, any)
  if not P.names_map or type(want) ~= 'string' then return nil end
  local out
  for _, e in ipairs(by_display(want)) do
    if any or not e.guarded then
      out = out or {}
      out[#out + 1] = e.raw
    end
  end
  return out
end

-- A text search over display names: {[raw] = {entry, ...}} for the entries whose display name holds text (any
-- case), and whether the agent cut them at its row cap; nil with no map. Kept per text.
P.SearchMax = 4096
function P.names_holding(text)
  if not P.names_map or type(text) ~= 'string' or text == '' then return nil end
  local key = slower(text)
  local found = memo.search[key]
  if found then return found[1], found[2] end
  local rows, more = dict_search(P.names_map, key, P.SearchMax)
  local set = {}
  for _, row in ipairs(rows) do
    local list = set[row[1]]
    if not list then list = {} set[row[1]] = list end
    list[#list + 1] = entry(row[1], row[2], row[3])
  end
  remember(memo.search, key, {set, more})
  return set, more
end

-- Whether member p's display name holds text (lower case), from P.names_holding's set.
function P.member_holds(set, p)
  local list = set[p.name]
  if not list then return false end
  for _, e in ipairs(list) do
    if fits(e, p) then return true end
  end
  return false
end

-- t with each text key that is a member's display name (and no member's raw name) under that member's raw
-- name: a table of arguments or struct members given by display name. t itself with no map or nothing to
-- change; members: {name, owner?, type?, size?}.
function P.raw_keys(t, members)
  if type(t) ~= 'table' then return t end
  local out
  for key, value in next, t do
    if type(key) == 'string' then
      local own = false
      for _, m in ipairs(members) do
        if m.name == key then own = true break end
      end
      local m = not own and P.find_field(members, key)
      if m and t[m.name] == nil then
        if not out then
          out = {}
          for k, v in next, t do out[k] = v end
        end
        out[key], out[m.name] = nil, value
      end
    end
  end
  return out or t
end

-- Native members: the host file's lines as a chunk call's prelude sends them, replaced each call.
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
  for _, raw in ipairs(P.raw_names(owner) or {}) do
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

-- unreal.native_line below: the object's class chain checked, its owner (the struct declaring the
-- reflected field before the offset, else the first one), the parsed field and the image's timestamp.
function U.native_line(x, offset, text)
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
  local out = {owner = owner and owner.owner or ue.info(t).name, offset = offset,
               type = field.array and sformat('%s[%d]', field.type, field.count) or field.type,
               name = field.name, timestamp = P.image_stamp() or 0}
  out.line = sformat('%s 0x%x %s %s %08x', out.owner, offset, out.type, out.name, out.timestamp)
  return out
end

-- The agent's names (the dict the agent loads from its names file), on whenever held. A client whose host
-- has names off turns them off again after this (P.names_use(nil), its NAMES_OFF).
P.NamesId = 'names'
if dict_size and dict_size(P.NamesId) then P.names_use(P.NamesId) end
