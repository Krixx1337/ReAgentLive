-- objects.lua: walks of the object table for the ue library (unreal.*).
-- unreal.find{name, class, outer, exact, live, max, first, accept}: objects
--   by name text and/or class (or a parent class), as rows {ref, name,
--   class, outer}, then more (true when max cut them) and a note; first:
--   stop at max rows (more is then nil); accept(ref, info): keep only the
--   objects it returns true for, before max (the rows list comes first: r[1],
--   never r.rows; a text key read on it raises). A name, class or outer may be
--   a path name (/Script/Pkg.Object: the outers' exact names joined by . or
--   :, as describe's path and the SDK dump's path give it);
-- unreal.each{class, fields, outer, live, max, where}: one row per object
--   with the chosen fields' values (also takes get's elements, nonzero);
-- unreal.follow(x, {class, name, owner, getter, index, array}): follow an
--   object/weak/array field on x (preferring pure getter when engine calls
--   are on) and return ref, how (or nil, how);
-- unreal.alive(x): true when the engine still counts x live (not destroyed
--   flags and KismetSystemLibrary.IsValid when calls are on), false when
--   gone or pending kill, nil when unknown; returns alive, why. Cheap for a
--   held ref (a proxy's): the ref and flags every call, the engine call at
--   most every 250 ms per ref (an engine call costs 50-100 us in some
--   games), so an object marked pending kill since reads alive that long;
--   its memory stays until garbage collection, which a stale ref reports;
-- unreal.world(): the current game world, GameEngine's GameViewport's World
--   (a streamed level is a second live World), then {engine, viewport, how};
-- unreal.player_controller(): the first local player's controller (World,
--   OwningGameInstance, LocalPlayers[0]): ref, how or nil, how (the step
--   that failed), as the three below; unreal.pawn(): the controller's Pawn;
--   unreal.game_state(): the world's GameState;
--   unreal.game_mode(): the world's AuthorityGameMode (none on a client);
-- unreal.statics(name): the class's proxy (proxies.lua) for its static
--   functions, S.Fn{Name = value} on its default object (call_pure when Fn
--   is pure or const, else lua_write); nil, how when no class has that name.
-- Every unreal.* call refuses an unknown option key and a missing unreal
-- name, naming the closest (check.lua).
-- The walks run the table in batches of ue.objects and yield when the
-- tick's budget runs low, so a whole-table walk spans ticks (and waits out
-- a loading screen); a chunk calling them is no longer on one tick. An
-- exact name found once is kept per session (a bounded name-to-ref cache);
-- each hit is checked live, and a stale one is dropped and walked again.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, rl = ue, rl
local type, ipairs, pcall, error, tostring, tonumber = type, ipairs, pcall, error, tostring, tonumber
local mtype = math.type
local slower, sfind, smatch, sformat, ssub, sgmatch, srep, spack, sunpack, sbyte =
  string.lower, string.find, string.match, string.format, string.sub, string.gmatch, string.rep, string.pack,
  string.unpack, string.byte
local tconcat = table.concat

local Batch = 1024
-- With a name test the batch is smaller: a name the cache lacks costs a
-- pooled-name read, so each step between budget checks stays short.
local NamedBatch = 256
-- The name cache starts over past this many names: growing a hash table
-- rehashes all of it in one step (1.8 ms at 64k names, unoptimized), which
-- no budget check can split; at this size the dearest rehash stays small.
local NameCacheMax = 4096
local TemplateFlags = 0x10 | 0x20  -- RF_ClassDefaultObject, RF_ArchetypeObject
local NoParents = 'the struct group is off, so a class matched by its own name only (no parent classes)'
local NoClassParents = 'the class group is off, so a class matched by its own name only (no parent classes)'

-- Whether a class (by its slot index) is named want or derives from it; cached per call.
-- state.note says when the parents could not be read.
-- want is a lower-case name, a set of them (a readable name and the raw ones it stands for), or a class's
-- slot (a class given by path).
local function class_matches(index, want, cache, state)
  local known = cache[index]
  if known ~= nil then return known end
  local match, t, depth = false, ue.ref(index), 0
  local by_slot, by_set = mtype(want) == 'integer', type(want) == 'table'
  while t and depth < 64 do
    local info = ue.info(t)
    if (by_slot and info.index == want) or (by_set and want[slower(info.name)])
       or (not by_slot and not by_set and slower(info.name) == want) then
      match = true
      break
    end
    local ok, up = pcall(ue.super, t)
    if not ok then
      local msg = tostring(up)
      if sfind(msg, 'layout check failed', 1, true) or sfind(msg, 'checking the engine layout', 1, true) then
        if sfind(msg, '(class:', 1, true) then
          state.note = NoClassParents
        else
          state.note = NoParents
        end
      end
      break
    end
    t, depth = up, depth + 1
  end
  cache[index] = match
  return match
end

P.class_matches = class_matches
P.TemplateFlags = TemplateFlags

-- A path name (/Script/Pkg.Object, /Game/Dir/Asset.Asset_C, Outer:Sub.Inner;
-- the SDK dump's path, unreal.describe's): its last name and the outer
-- names before it, outermost first; a name holding no '.' or ':' is no
-- path (text, nil). An object's name never holds either.
function P.split_path(text)
  if not sfind(text, '[.:]') then return text, nil end
  local parts = {}
  for part in sgmatch(text, '[^.:]+') do parts[#parts + 1] = part end
  if #parts < 2 or sfind(text, '[.:]$') or sfind(text, '^[.:]') or sfind(text, '[.:][.:]') then
    error('unreal: ' .. text .. ' is no path: names joined by . or : (/Script/Pkg.Object)', 0)
  end
  local last = parts[#parts]
  parts[#parts] = nil
  return last, parts
end

-- Whether an object's outers are the chain's names, innermost last; a
-- chain starting with a package path ('/...') must reach the outermost.
local function chain_matches(info, chain)
  local up = info.outer
  for k = #chain, 1, -1 do
    if not up then return false end
    local o = ue.info(up)
    if o.name ~= chain[k] and o.path_name ~= chain[k] and U.display(o.name) ~= chain[k] then return false end
    up = o.outer
  end
  return up == nil or ssub(chain[1], 1, 1) ~= '/'
end

-- Whether a text names an object by path: a package path or a path name.
local function is_path(text)
  return sfind(text, '[/.:]') ~= nil
end
P.is_path = is_path

-- Whether an outer up the object's chain is the outer ref or has text in its name.
local function outer_matches(info, outer)
  local up, steps = info.outer, 0
  while up and steps < P.MaxOuterSteps do
    if type(outer) == 'string' then
      local o = ue.info(up)
      if P.contains(o.name, outer) or (P.names_map and P.contains(U.display(o.name), outer)) then return true end
      up = o.outer
    else
      if up == outer then return true end
      up = ue.info(up).outer
    end
    steps = steps + 1
  end
  return false
end

-- A name filter over (base text, raw pooled text, number): an object's full
-- name is its base, or base_N for number N + 1. Most objects have number 0,
-- so the base alone decides; the full name is built only for numbered ones
-- whose text could reach into the suffix. exact: the whole name, case
-- sensitive; a text with '/' (a package path) is compared with the raw text.
-- With a host's display names (names.lua) a text also matches by display
-- name: exact, the raw name it stands for; else the raw names whose display
-- name holds it (looked up once, before the walk).
local function name_test(text, exact)
  if not text or text == '' then return nil end
  if exact then
    local raw = U.raw(text)
    local function one(want)
      local stem, n = smatch(want, '^(.*)_(%d+)$')
      n = n and tonumber(n)
      local path = sfind(want, '/', 1, true) ~= nil
      return function(b, pooled, number)
        if number == 0 then return b == want or (path and pooled == want) end
        return stem ~= nil and number == n + 1 and (b == stem or (path and pooled == stem))
      end
    end
    local test = one(text)
    if raw == text then return test end
    local other = one(raw)
    return function(b, pooled, number) return test(b, pooled, number) or other(b, pooled, number) end
  end
  local want = slower(text)
  local spans = sfind(want, '[_%d]') ~= nil
  local shown = P.names_holding(text)   -- {[raw] = entries}, or nil with no map
  return function(b, pooled, number)
    local lower = slower(b)
    if sfind(lower, want, 1, true) then return true end
    if shown and shown[b] then return true end
    return spans and number > 0 and sfind(lower .. '_' .. (number - 1), want, 1, true) ~= nil
  end
end

-- unreal.find{...}: rows {ref, name, class, outer}; at most max (200), then
-- a second value true when there were more, and a third, a note, when a
-- filter could not be applied in full. exact: the whole name, case
-- sensitive, and the walk stops at the first (first does the same for any
-- filter). A step that read a name or a class the call had not seen checks
-- the budget soon, so a slice of uncached names stays inside it. A hit
-- whose slot holds another object than the batch saw (a yield let the
-- game run) is left out.
local function walk(args)
  local name, exact, live, accept = args.name or args[1], args.exact, args.live, args.accept
  local chain
  if name then name, chain = P.split_path(name) end
  local cls = args.class and slower(args.class)
  if cls and is_path(cls) then
    cls = ue.info(P.by_name(args.class, 'struct', function(r) return P.is_struct(r) end)
                  or error('unreal.find: no class at path ' .. args.class, 3)).index
  elseif cls then
    local raws = P.raw_names(args.class)   -- a display class name: it or the raw names it stands for
    if raws then
      local set = {[cls] = true}
      for _, raw in ipairs(raws) do set[slower(raw)] = true end
      cls = set
    end
  end
  local outer = args.outer
  if outer ~= nil and (type(outer) ~= 'string' or is_path(outer)) then outer = U.ref(outer) end
  local max = args.max or (exact and 1) or 200
  local stop = exact or args.first
  if not name and not cls and outer == nil then error('unreal.find: give name, class or outer', 3) end
  if accept ~= nil and type(accept) ~= 'function' then error('unreal.find: accept is a function(ref, info)', 3) end
  local test = name_test(name, exact)
  -- near (internal, exact walks): collects up to 3 names equal to name in another case.
  local near = exact and args.near
  local near_want = near and slower(name)
  local batch = test and NamedBatch or Batch
  local rows, classes, bases, raws, state, cached = {}, {}, {}, {}, {}, 0
  P.enter(P.Margin)
  P.wait_game()
  local from, count = 0, ue.count()
  while from < count do
    local idx, cl, nm, nb, fl, at = ue.objects(from, batch)
    local paid = 0  -- name or class reads since the last budget check
    for i = 1, #idx do
      if paid >= 4 or (i & 7) == 0 then
        P.breathe()
        paid = 0
      end
      local ok = true
      if test then
        local n = nm[i]
        local b = bases[n]
        if b == nil then
          if cached >= NameCacheMax then bases, raws, cached = {}, {}, 0 end
          local raw = ue.name(n)
          b = raw and smatch(raw, '[^/]*$') or false  -- an object's name is the text after the last '/'
          bases[n], raws[n], cached, paid = b, raw or false, cached + 1, paid + 1
        end
        ok = b and test(b, raws[n], nb[i])
        if not ok and near and b and #b == #name and #near < 3 and nb[i] == 0 and slower(b) == near_want
           and b ~= near[1] and b ~= near[2] then
          near[#near + 1] = b
        end
      end
      if ok and live then ok = (fl[i] & TemplateFlags) == 0 end
      if ok and cls then
        local c = cl[i]
        if c >= 0 and classes[c] == nil then paid = paid + 1 end
        ok = c >= 0 and class_matches(c, cls, classes, state)
      end
      if ok then
        local r = ue.ref(idx[i])
        local info = r and ue.info(r)
        if info and info.address == at[i] then
          if chain then ok = chain_matches(info, chain) end
          if ok and outer ~= nil then ok = outer_matches(info, outer) end
          if ok and accept then ok = accept(r, info) end
          if ok then
            if #rows >= max then return rows, true, state.note end
            local row = {ref = r, name = info.name, class = info.class_name}
            if info.outer then row.outer = ue.info(info.outer).name end
            rows[#rows + 1] = row
            if stop and #rows >= max then
              if exact then return rows, false, state.note end
              return rows, nil, state.note
            end
          end
        end
      end
    end
    from = from + batch
    P.breathe()
  end
  return rows, false, state.note
end

local FindOptions = {'name:string', 'class:string', 'outer', 'exact:boolean', 'live:boolean', 'max:count',
                     'first:boolean', 'accept:function'}
function U.find(args)
  if type(args) == 'string' then args = {name = args} end
  local rows, more, note = walk(check.options(args, FindOptions, 'unreal.find') or {})
  return check.rows(rows, 'unreal.find'), more, note
end

-- The name-to-ref cache: what was asked (a kind and the name) to its ref,
-- per session (the library's state lives in it), at most NameRefs entries,
-- then it starts over. A hit is used only while the ref still names its
-- object (ue.info raises stale_ref otherwise) and accept still takes it.
local NameRefs = 256
P.name_refs = P.name_refs or {n = 0, refs = {}}

-- The exact-name index: each object's base name (the text after the last
-- '/') to its slots in table order, built by one walk of the table the
-- first time a session looks a name up, so each later lookup reads a few
-- slots instead of walking the table (about 150 ms of ticks a name in a
-- table of 50,000 objects). Objects made after it are not in it: a miss
-- walks the table as before, and a walk's hit joins it. Every hit is
-- checked live (name and accept), so a reused slot is never taken. Built
-- in a presized table (no rehash: one would hold a tick for milliseconds).
-- It costs about 75 bytes an object of the session's memory, so a table of
-- more than NameIndexMax slots keeps walking instead.
local IndexBatch = 1024
P.NameIndexMax = 100000
local function name_index()
  local index = P.exact_names
  if index ~= nil then return index end
  P.enter(P.Margin)
  P.wait_game()
  local count = ue.count()
  if count > P.NameIndexMax then
    P.exact_names = false
    return false
  end
  local map, texts = table.create(0, count), {}
  local from = 0
  while from < count do
    local idx, _, nm, nb = ue.objects(from, IndexBatch)
    for i = 1, #idx do
      local n = nm[i]
      local text = texts[n]
      if text == nil then
        local raw = ue.name(n)
        text = raw and smatch(raw, '[^/]*$') or false
        texts[n] = text
      end
      if text then
        local key = nb[i] == 0 and text or (text .. '_' .. (nb[i] - 1))
        local slots = map[key]
        if slots == nil then map[key] = idx[i]
        elseif mtype(slots) == 'integer' then map[key] = {slots, idx[i]}
        else slots[#slots + 1] = idx[i] end
      end
      if (i & 63) == 0 then P.breathe() end
    end
    from = from + IndexBatch
    P.breathe()
  end
  index = {map = map}
  P.exact_names = index
  return index
end

-- The first object of the index named text that accept takes, or nil.
local function indexed(text, accept)
  local index = name_index()
  local slots = index and index.map[text]
  if not slots then return nil end
  if mtype(slots) == 'integer' then slots = {slots} end
  for _, slot in ipairs(slots) do
    local r = ue.ref(slot)
    local ok, info = false, nil
    if r then ok, info = pcall(ue.info, r) end
    if ok and info.name == text and (not accept or accept(r, info)) then return r end
  end
  return nil
end

-- The first object named text (exact) that accept(ref, info) takes, or nil;
-- kind names the lookup in the cache. near: a list a miss fills with the
-- names that differ from text only in case (for check.hint).
function P.by_name(text, kind, accept, near)
  local cache = P.name_refs
  local key = kind .. '|' .. text
  local hit = cache.refs[key]
  if hit then
    local ok, info = pcall(ue.info, hit)
    if ok and (not accept or accept(hit, info)) then return hit end
    cache.refs[key] = nil
  end
  local row
  local simple = kind ~= 'path' and not is_path(text) and U.raw(text) == text
  if simple then
    local r = indexed(text, accept)
    if r then row = {ref = r} end
  end
  if not row then
    row = walk{name = text, exact = true, max = 1, accept = accept, near = near}[1]
    local index = P.exact_names
    if row and simple and index then   -- made after the index: it joins it
      local slot, slots = ue.info(row.ref).index, index.map[text]
      if slots == nil then index.map[text] = slot
      elseif mtype(slots) == 'integer' then index.map[text] = {slots, slot}
      else slots[#slots + 1] = slot end
    end
  end
  if not row then return nil end
  if cache.n >= NameRefs then cache.refs, cache.n = {}, 0 end
  cache.refs[key], cache.n = row.ref, cache.n + 1
  return row.ref
end

-- unreal.each{class, fields = {paths}, outer, live (default true), max
-- (default 200), where = function(row) ... end}: rows {ref, name, <path> =
-- value}; a path that fails gives {error = message} in its place, unless it
-- failed the same way on every row of two or more: then it leaves the rows and failed
-- {[path] = message} names it once. More and a note as find returns them,
-- then failed (nil when none).
local EachOptions = {'class:string', 'fields:table', 'outer', 'live:boolean', 'max:count', 'where:function',
                     'elements:count', 'nonzero:boolean'}
function U.each(args)
  args = check.options(args, EachOptions, 'unreal.each') or {}
  if not args.class then error('unreal.each: give class', 2) end
  local live = args.live
  if live == nil then live = true end
  local hits, more, note = U.find{class = args.class, outer = args.outer, live = live, max = args.max or 200}
  local paths, where = args.fields or {}, args.where
  local out, memo = {}, {}
  for _, hit in ipairs(hits) do
    P.breathe()
    local ok, row = pcall(function()
      local r = {ref = hit.ref, name = hit.name}
      for _, path in ipairs(paths) do
        local fine, value = pcall(P.get_one, hit.ref, path, memo, args)
        if fine then r[path] = value else r[path] = {error = tostring(value)} end
      end
      return r
    end)
    if ok and (not where or where(row)) then out[#out + 1] = row end
  end
  local failed
  for _, path in ipairs(#out > 1 and paths or {}) do
    local first = out[1][path]
    local message = type(first) == 'table' and first.error
    for i = 2, #out do
      local v = out[i][path]
      if not message then break end
      if type(v) ~= 'table' or v.error ~= message then message = nil end
    end
    if message then
      failed = failed or {}
      failed[path] = message
      for _, row in ipairs(out) do row[path] = nil end
    end
  end
  return check.rows(out, 'unreal.each'), more, note, failed
end

local function short_err(err)
  local text = tostring(err):match('^[^\n]*') or ''
  for _ = 1, 4 do
    local rest = text:match('^.-%.lua:%d+: (.*)$') or text:match('^%[string "[^"]*"%]:%d+: (.*)$')
    if not rest then break end
    text = rest
  end
  if #text > 160 then text = text:sub(1, 157) .. '...' end
  return text
end

local function calls_on()
  local ok, layout = pcall(ue.layout)
  return ok and layout.calls == true
end

local function ref_of(v)
  return type(v) == 'table' and v.ref and U.ref(v.ref) or nil
end

-- Follow an object/weak/array field on x (by name, else unique type match on
-- owner), preferring pure getter when engine calls are on.
local FollowOptions = {'class', 'name', 'owner', 'getter', 'index', 'array'}
function U.follow(x, opts)
  P.enter()
  if type(opts) ~= 'table' then error('unreal.follow: give {class, name, owner, getter, index, array}', 2) end
  check.options(opts, FollowOptions, 'unreal.follow')
  local r, how
  local p, why = U.field(x, {class = opts.class, name = opts.name, owner = opts.owner, array = opts.array})
  if p then
    local _, is_arr = P.held_class(p)
    local path = is_arr and (p.name .. '[' .. (opts.index or 0) .. ']') or p.name
    local ok, v = pcall(U.get, x, path)
    r = ok and ref_of(v) or nil
    how = why .. (r and '' or (ok and ' (null)' or (': ' .. short_err(v))))
  else
    how = why
  end
  local getter = opts.getter
  if getter then
    if not calls_on() then return r, how .. '; ' .. getter .. ': engine calls off' end
    local ok, out = pcall(U.call_pure, x, getter)
    local g = ok and ref_of(out.ReturnValue) or nil
    if ok then
      if p then how = how .. (g == r and '; ' .. getter .. ' agrees' or '; ' .. getter .. ' differs: its answer kept')
      else how = getter end
      return g, how
    end
    how = how .. '; ' .. getter .. ' failed: ' .. short_err(out)
  end
  return r, how
end

local DestroyedFlags = 0x8000 | 0x10000  -- RF_BeginDestroyed, RF_FinishDestroyed

-- KismetSystemLibrary.IsValid, ready to call: {cdo, fn, size, input offset,
-- return offset}, kept per session and checked live before each use; false
-- when the class or function is missing (nil: not looked up yet).
local function is_valid_call()
  local valid = P.is_valid
  if valid and (not pcall(ue.ref, valid.cdo) or not pcall(ue.ref, valid.fn)) then valid = nil end
  if valid ~= nil then return valid end
  local okc, cls = pcall(U.ref, 'KismetSystemLibrary')
  if okc then
    for _, f in ipairs(U.functions(cls)) do
      if f.name == 'IsValid' and f.owner == 'KismetSystemLibrary' then
        local params = ue.params(f.fn)
        local input, ret
        for _, p in ipairs(params.params) do
          if p.name == 'ReturnValue' then ret = p.offset else input = p.offset end
        end
        local cdo = mem.ptr(ue.info(cls).address + ue.layout().reflection.default_object)
        local d = cdo and ue.object(cdo)
        if d and input and ret then valid = {cdo = d, fn = f.fn, size = params.parms_size, input = input, ret = ret} end
        break
      end
    end
  end
  P.is_valid = valid or false
  return P.is_valid
end

-- What a held ref's last IsValid said, by the ref itself (a proxy keeps
-- one ref for its life): {until_us} while it said live; false for pending
-- kill, which never ends. A fresh ref asks the engine again.
P.AliveRecheckUs = 250000
local alive_seen = setmetatable({}, {__mode = 'k'})

function U.alive(x)
  local okr, ref = pcall(U.ref, x)
  if not okr then return false, 'gone: ' .. short_err(ref) end
  local flags_at = P.flags_at
  if not flags_at then
    flags_at = ue.layout().object.flags
    P.flags_at = flags_at
  end
  local ok, bytes = pcall(ue.read, ref, flags_at, 4)
  if not ok then return false, 'gone: ' .. short_err(bytes) end
  if (sunpack('<I4', bytes) & DestroyedFlags) ~= 0 then return false, 'being destroyed (object flags)' end
  local seen = alive_seen[ref]
  if seen == false then return false, 'pending kill (KismetSystemLibrary.IsValid)' end
  local now = rl.time_us()
  if seen and now < seen then return true, 'KismetSystemLibrary.IsValid (kept)' end
  if not calls_on() then return nil, 'KismetSystemLibrary.IsValid: engine calls off' end
  local valid = is_valid_call()
  if not valid then return nil, 'no KismetSystemLibrary.IsValid' end
  local block = srep('\0', valid.input) .. spack('<i8', ue.info(ref).address)
  block = block .. srep('\0', valid.size - #block)
  local okv, out = pcall(ue.call_pure, valid.cdo, valid.fn, block)
  if not okv then return nil, 'KismetSystemLibrary.IsValid failed: ' .. short_err(out) end
  if sbyte(out, valid.ret + 1) == 0 then
    alive_seen[ref] = false
    return false, 'pending kill (KismetSystemLibrary.IsValid)'
  end
  alive_seen[ref] = now + P.AliveRecheckUs
  return true, 'KismetSystemLibrary.IsValid'
end

-- unreal.world(): the world the game engine's viewport shows. The engine
-- object lives as long as the process, so its ref is kept for the session
-- (checked live on each call).
function U.world()
  P.enter()
  local engine = P.engine_ref
  if engine and not pcall(ue.info, engine) then engine = nil end
  if not engine then
    for _, cls in ipairs{'GameEngine', 'Engine'} do
      local row = walk{class = cls, live = true, max = 1, first = true}[1]
      if row then
        engine = row.ref
        break
      end
    end
    if not engine then error('unreal.world: no live GameEngine or Engine object', 2) end
    P.engine_ref = engine
  end
  local how = {}
  local viewport, world
  viewport, how.viewport = U.follow(engine, {class = 'GameViewportClient', name = 'GameViewport', owner = 'Engine', array = false})
  if viewport then world, how.world = U.follow(viewport, {class = 'World', name = 'World', owner = 'GameViewportClient', array = false}) end
  if not world then
    error('unreal.world: no current world (' .. (how.world or how.viewport) .. '); between levels the viewport has none', 2)
  end
  return world, {engine = engine, viewport = viewport, how = how}
end

-- The object at the end of a chain of object fields from the current world,
-- each step a U.follow (by name, else the unique field of that class on
-- owner): ref, how (each step's), or nil, how.
local function from_world(steps)
  local ok, x = pcall(U.world)
  if not ok then return nil, short_err(x) end
  local hows = {}
  for _, step in ipairs(steps) do
    local fine, r, how = pcall(U.follow, x, step)
    if not fine then
      hows[#hows + 1] = step.name .. ': ' .. short_err(r)
      return nil, tconcat(hows, '; ')
    end
    hows[#hows + 1] = step.name .. ': ' .. tostring(how)
    if not r then return nil, tconcat(hows, '; ') end
    x = r
    P.breathe()   -- a cold step reads type chains: room for the next one, or the next tick
  end
  return x, tconcat(hows, '; ')
end

local ToController = {
  {class = 'GameInstance', name = 'OwningGameInstance', owner = 'World', array = false},
  {class = 'LocalPlayer', name = 'LocalPlayers', owner = 'GameInstance', array = true, index = 0},
  {class = 'PlayerController', name = 'PlayerController', owner = 'Player', array = false},
}
function U.player_controller()
  return from_world(ToController)
end

local ToPawn = {ToController[1], ToController[2], ToController[3],
                {class = 'Pawn', name = 'Pawn', owner = 'Controller', array = false}}
function U.pawn()
  return from_world(ToPawn)
end

local ToGameState = {{class = 'GameStateBase', name = 'GameState', owner = 'World', array = false}}
function U.game_state()
  return from_world(ToGameState)
end

local ToGameMode = {{class = 'GameModeBase', name = 'AuthorityGameMode', owner = 'World', array = false}}
function U.game_mode()
  local r, how = from_world(ToGameMode)
  if not r then how = how .. ' (a client has none: the server runs the game mode)' end
  return r, how
end

-- A class's proxy (proxies.lua), whose functions are its static ones:
-- S.Fn{Name = value} runs Fn on the class's default object as a proxy's
-- call does. The class resolves now, each function on use.
function U.statics(name)
  local cls, near
  if type(name) == 'string' and not sfind(name, '^ue:') then
    near = {}
    cls = P.by_name(name, 'struct', function(r) return P.is_struct(r) end, near)
    if not cls then return nil, 'no class named ' .. name .. P.name_hint(name, near) end
  else
    local ok, r = pcall(U.ref, name)
    if not ok then return nil, short_err(r) end
    cls = r
  end
  local info = ue.info(cls)
  if (info.class_cast & 0x20) == 0 then return nil, info.name .. ' is no class (an instance of ' .. info.class_name .. ')' end
  return P.proxy(cls), 'class ' .. info.name
end
