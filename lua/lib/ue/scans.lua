-- scans.lua: whole-table and whole-pool scans for the ue library (unreal.*),
-- the census, name-find, name-refs, owner, route and exec-entries as loops
-- over ue.objects, ue.names and mem.*. Each compares integers per slot and
-- builds refs for hits only; each yields through the library's breathe, so
-- it spans ticks, waits out ticks off the game thread (a loading screen) and
-- finishes.
-- unreal.census{class, max, samples}: live instances per exact class, most
--   first: rows {class, name, count, samples}, more, {classes, objects,
--   gone, unsampled};
-- unreal.name_find(text [, {max, exact, cursor}]): pooled names holding text
--   (any case), names no object carries too (tags, rows): rows {index,
--   name} and the cursor to go on from (nil at the end);
-- unreal.refs(name [, {max}]): the functions whose bytecode uses that name
--   (EX_NameConst): rows {fn, name, owner, offset, count};
-- unreal.owner(addresses): per address, the object whose memory holds it:
--   rows {address, ref, name, class, offset, size, outer?} or {address,
--   owner = false};
-- unreal.route{target, from, depth, budget, outer}: the shortest chains of
--   reflected object references from the sources to the target;
-- unreal.exec_entries{max}: every native function with its exec entry:
--   rows {exec, name, owner};
-- unreal.field_find{text, type, class, owner, struct, max, after}: the fields
--   classes and structs declare, matching all filters: {rows {owner, name,
--   type, offset, size, class_name?, struct_name?, inner?, value?}, after
--   (pass back for the next page), owners, fields}.
-- unreal.engine_version([image]): the engine's version without signatures
--   (the image's branch text, then the FEngineVersion static naming it;
--   else a full version literal): {status, version?, major?, minor?,
--   patch?, changelist?, licensee?, branch?, branches?, rva?, count?,
--   from? (static or text), how}.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem, rl = ue, mem, rl
local type, ipairs, pairs, error, pcall, tostring = type, ipairs, pairs, error, pcall, tostring
local mtype, mmin, mmax = math.type, math.min, math.max
local sformat, slower, sfind, spack, sunpack, ssub, smatch =
  string.format, string.lower, string.find, string.pack, string.unpack, string.sub, string.match
local tsort = table.sort

local Batch = 1024
local TemplateFlags = 0x10 | 0x20  -- RF_ClassDefaultObject, RF_ArchetypeObject
local FunctionNative = 0x400
local NameConst = '\x21'          -- EX_NameConst, then the name's comparison index
local MaxObjectBytes = 0x10000    -- an owner holds the address within this much

-- The name text of a pooled index, cached for one call (bounded).
local function namer()
  local cache, count = {}, 0
  return function(index)
    local text = cache[index]
    if text == nil then
      if count >= 4096 then cache, count = {}, 0 end
      text = ue.name(index) or false
      cache[index], count = text, count + 1
    end
    return text or nil
  end
end

-- A min-heap of class numbers (positions in keys) by count, at most n kept:
-- the census's top rows without sorting every class in one step.
local function top(counts, keys, n)
  local heap = {}
  local function less(a, b)
    if counts[a] ~= counts[b] then return counts[a] < counts[b] end
    return keys[a] > keys[b]
  end
  local function down(i)
    local size = #heap
    while true do
      local l, r, m = 2 * i, 2 * i + 1, i
      if l <= size and less(heap[l], heap[m]) then m = l end
      if r <= size and less(heap[r], heap[m]) then m = r end
      if m == i then return end
      heap[i], heap[m] = heap[m], heap[i]
      i = m
    end
  end
  for k = 1, #keys do
    if #heap < n then
      heap[#heap + 1] = k
      local i = #heap
      while i > 1 and less(heap[i], heap[i // 2]) do
        heap[i], heap[i // 2] = heap[i // 2], heap[i]
        i = i // 2
      end
    elseif less(heap[1], k) then
      heap[1] = k
      down(1)
    end
    if (k & 63) == 0 then P.breathe() end
  end
  tsort(heap, function(a, b) return less(b, a) end)
  return heap
end

-- The census keeps its samples in one flat array, at most this many
-- integers (two a sample: index and address), about 1 MiB of the session's
-- soft cap: a class first seen after it fills keeps none.
local SampleStore = 65536

-- unreal.census{class, max (200), samples (3)}: live instances (no default
-- or archetype objects) per exact class, most first; a class filter keeps
-- classes that are it or derive from it. Per class it keeps a number, its
-- count, its address and its samples in flat arrays (no table per class),
-- so a game-sized table of tens of thousands of classes stays small. The
-- walk spans ticks: a class or sample whose slot holds another object by
-- the end (a loading screen's garbage collection) is left out, counted in
-- the summary's gone; the summary's unsampled counts the classes that came
-- after the sample store filled.
local CensusOptions = {'class', 'max', 'samples'}
function U.census(args)
  if type(args) == 'string' then args = {class = args} end
  args = check.options(args, CensusOptions, 'unreal.census') or {}
  local want = args.class and slower(args.class)
  local max, keep = args.max or 200, mmax(mmin(args.samples or 3, 16), 0)
  local sampled = keep > 0 and SampleStore // (2 * keep) or 0
  -- number[class index] = its position in keys, counts and where.
  local number, keys, counts, where, store, classes, state = {}, {}, {}, {}, {}, {}, {}
  local objects, gone = 0, 0
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local idx, cl, _, _, fl, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local c = cl[i]
      local cold = want and c >= 0 and classes[c] == nil   -- a class new to this call walks its parents
      if c >= 0 and (fl[i] & TemplateFlags) == 0 and (not want or P.class_matches(c, want, classes, state)) then
        local k = number[c]
        if not k then
          k = #keys + 1
          number[c], keys[k], counts[k] = k, c, 0
          local r = ue.ref(c)
          where[k] = r and ue.info(r).address or false
          if k <= sampled then
            local o = (k - 1) * 2 * keep
            for j = o + 1, o + 2 * keep do store[j] = 0 end
          end
        end
        local n = counts[k] + 1
        counts[k], objects = n, objects + 1
        if n <= keep and k <= sampled then
          local o = (k - 1) * 2 * keep + 2 * n
          store[o - 1], store[o] = idx[i], at[i]
        end
      end
      if cold or (i & 63) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  local rows = {}
  for _, k in ipairs(top(counts, keys, max)) do
    local cls = ue.ref(keys[k])
    if cls and ue.info(cls).address == where[k] then
      local refs = {}
      if k <= sampled then
        local o = (k - 1) * 2 * keep
        for j = 1, mmin(counts[k], keep) do
          local r = ue.ref(store[o + 2 * j - 1])
          if r and ue.info(r).address == store[o + 2 * j] then refs[#refs + 1] = r else gone = gone + 1 end
        end
      end
      rows[#rows + 1] = {class = cls, name = ue.info(cls).name, count = counts[k], samples = refs}
    else
      gone = gone + 1
    end
  end
  local unsampled = keep > 0 and #keys > sampled and #keys - sampled or nil
  return rows, #keys > max, {classes = #keys, objects = objects, gone = gone > 0 and gone or nil,
                             unsampled = unsampled, note = state.note}
end

-- unreal.name_find(text [, {max (64), exact, cursor}]): pooled names, in
-- pool order; the second value is the cursor to pass to go on.
local NameFindOptions = {'max', 'exact', 'cursor'}
function U.name_find(text, args)
  if type(text) ~= 'string' or text == '' then error('unreal.name_find: give the text to look for', 2) end
  args = check.options(args, NameFindOptions, 'unreal.name_find') or {}
  local max, exact = args.max or 64, args.exact
  local want = slower(text)
  local rows, cursor = {}, args.cursor or 0
  P.enter(P.Margin)
  P.wait_game()
  while cursor do
    local idx, txt, nxt = ue.names(cursor, 4096)
    for i = 1, #txt do
      local t = txt[i]
      if (exact and t == text) or (not exact and sfind(slower(t), want, 1, true)) then
        if #rows >= max then return rows, idx[i] end
        rows[#rows + 1] = {index = idx[i], name = t}
      end
      if (i & 255) == 0 then P.breathe() end
    end
    cursor = nxt
    P.breathe()
  end
  return rows, nil
end

-- Whether a class (by slot) is a function class (Function, DelegateFunction, ...); cached per call.
local function function_class(c, cache)
  local known = cache[c]
  if known == nil then
    local r = ue.ref(c)
    known = r and smatch(ue.info(r).name, 'Function$') ~= nil or false
    cache[c] = known
  end
  return known
end

-- The name of the object at address (its outer, say), by its header; cached per call.
local function header_namer(name_of)
  local l = ue.layout()
  local at, cache, count = l.object.name, {}, 0
  return function(address)
    if not address then return nil end
    local text = cache[address]
    if text == nil then
      if count >= 4096 then cache, count = {}, 0 end
      text = mem.readable(address + at, 4) and name_of(mem.i32(address + at)) or false
      cache[address], count = text, count + 1
    end
    return text or nil
  end
end

-- unreal.refs(name [, {max (512)}]): functions whose bytecode holds the
-- name (text, or {index, number}) as an EX_NameConst operand.
local RefsOptions = {'max'}
function U.refs(name, args)
  args = check.options(args, RefsOptions, 'unreal.refs') or {}
  local found = type(name) == 'table' and name or U.name_index(name)
  if not found then error('unreal.refs: the name pool has no name ' .. tostring(name), 2) end
  local pattern = NameConst .. spack('<i4', found.index)
  local max = args.max or 512
  local name_of, classes, rows = namer(), {}, {}
  local outer_name = header_namer(name_of)
  local outer_at = ue.layout().object.outer
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local idx, cl, nm, _, _, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local cold = cl[i] >= 0 and classes[cl[i]] == nil
      if cl[i] >= 0 and function_class(cl[i], classes) then
        -- The slot must still hold the object the batch saw: a yield lets the game free and reuse it.
        local r = ue.ref(idx[i])
        if r and ue.info(r).address ~= at[i] then r = nil end
        local ok, code = false, nil
        if r then ok, code = pcall(ue.script, r) end
        if r and ok and #code > 0 then
          local hit, hits = sfind(code, pattern, 1, true), 0
          local offset = hit
          while hit do
            hits = hits + 1
            hit = sfind(code, pattern, hit + 1, true)
          end
          if hits > 0 then
            if #rows >= max then return rows, true end
            local outer = mem.readable(at[i] + outer_at, 8) and mem.ptr(at[i] + outer_at)
            rows[#rows + 1] = {fn = r, name = name_of(nm[i]), owner = outer_name(outer), offset = offset - 1, count = hits}
          end
        end
        if P.breathe() then outer_name = header_namer(name_of) end
      end
      if (cold or (i & 63) == 0) and P.breathe() then outer_name = header_namer(name_of) end
    end
    first = first + Batch
    if P.breathe() then outer_name = header_namer(name_of) end
  end
  return rows, false
end

-- unreal.exec_entries{max (100000)}: every native function (FUNC_Native: a
-- native exec thunk of its own) with its exec entry, for labelling code.
local ExecOptions = {'max'}
function U.exec_entries(args)
  args = check.options(args, ExecOptions, 'unreal.exec_entries') or {}
  local max = args.max or 100000
  local l = ue.layout()
  local flags_at, exec_at, outer_at = l.reflection.function_flags, l.reflection.exec_function, l.object.outer
  local name_of, classes, rows = namer(), {}, {}
  local outer_name = header_namer(name_of)
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local idx, cl, nm, _, _, at = ue.objects(first, Batch)
    local moved = false  -- a yield inside this batch: check each slot before reading at its address
    for i = 1, #idx do
      local a = at[i]
      if moved then
        local r = ue.ref(idx[i])
        if not r or ue.info(r).address ~= a then a = nil end
      end
      local cold = cl[i] >= 0 and classes[cl[i]] == nil
      if a and cl[i] >= 0 and function_class(cl[i], classes) then
        if mem.readable(a + flags_at, 4) and (mem.u32(a + flags_at) & FunctionNative) ~= 0 and mem.readable(a + exec_at, 8) then
          local exec = mem.u64(a + exec_at)
          if exec ~= 0 then
            if #rows >= max then return rows, true end
            local outer = mem.readable(a + outer_at, 8) and mem.ptr(a + outer_at)
            rows[#rows + 1] = {exec = exec, name = name_of(nm[i]), owner = outer_name(outer)}
          end
        end
      end
      if (cold or (i & 63) == 0) and P.breathe() then
        moved, outer_name = true, header_namer(name_of)
      end
    end
    first = first + Batch
    P.breathe()
  end
  return rows, false
end

-- unreal.owner(addresses): the object whose memory holds each address (the
-- nearest object at or below it, when the address is inside its class's
-- size). Addresses in heap buffers (an array's elements) have no owner.
function U.owner(list)
  if mtype(list) == 'integer' then list = {list} end
  if type(list) ~= 'table' or #list == 0 or #list > 1024 then
    error('unreal.owner: give an address or a list of 1 to 1024 addresses', 2)
  end
  local sorted = {}
  for i, a in ipairs(list) do
    if mtype(a) ~= 'integer' then error('unreal.owner: addresses are integers', 2) end
    sorted[i] = a
  end
  tsort(sorted)
  local best, slot = {}, {}
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local idx, _, _, _, _, at = ue.objects(first, Batch)
    for i = 1, #at do
      local a = at[i]
      -- The first sorted address at or above a.
      local lo, hi = 1, #sorted + 1
      while lo < hi do
        local mid = (lo + hi) // 2
        if sorted[mid] < a then lo = mid + 1 else hi = mid end
      end
      while lo <= #sorted and sorted[lo] - a < MaxObjectBytes do
        if a > (best[lo] or 0) then best[lo], slot[lo] = a, idx[i] end
        lo = lo + 1
      end
      if (i & 63) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  local outer_at = ue.layout().object.outer
  local by = {}
  for i, a in ipairs(sorted) do
    local row = {address = a, owner = false}
    local r = slot[i] and ue.ref(slot[i])
    if r then
      local info = ue.info(r)
      local ok, _, size = pcall(ue.super, info.class)
      if info.address == best[i] and ok and size and a - info.address < size then
        row = {address = a, ref = r, name = info.name, class = info.class_name, offset = a - info.address, size = size}
        if row.offset == outer_at then row.outer = true end
      end
    end
    by[a] = row
  end
  local rows = {}
  for i, a in ipairs(list) do rows[i] = by[a] end
  return rows
end

-- Route: where pointers sit in an object of one class (cached per class),
-- as edges {kind, offset, name, stride?, inner?, value?}: an object field, or
-- an array, set or map whose elements hold pointers at inner offsets.
local Follow = {ObjectProperty = true, ObjectPtrProperty = true, InterfaceProperty = true}
local MaxStructDepth, MaxElements, MaxEdges = 4, 1 << 16, 4096

local function element_pointers(prop, depth, memo)
  if not prop then return {} end
  if Follow[prop.type] then return {0} end
  if prop.type == 'StructProperty' and prop.struct and depth < MaxStructDepth then
    local out = {}
    local ok, members = pcall(P.members, prop.struct, memo)
    if not ok then return out end
    for _, m in ipairs(members) do
      for _, o in ipairs(element_pointers(m, depth + 1, memo)) do
        if m.type ~= 'ArrayProperty' and m.type ~= 'SetProperty' and m.type ~= 'MapProperty' then out[#out + 1] = m.offset + o end
      end
    end
    return out
  end
  return {}
end

local function edges_of(t, base, prefix, depth, out, memo)
  local ok, members = pcall(P.members, t, memo)
  if not ok then return out end
  for _, m in ipairs(members) do
    if #out >= MaxEdges then return out end
    local name, at = prefix .. m.name, base + m.offset
    if Follow[m.type] then
      for k = 0, m.dim - 1 do out[#out + 1] = {kind = 'field', offset = at + k * m.elem_size, name = name} end
    elseif m.type == 'StructProperty' and m.struct and depth < MaxStructDepth then
      edges_of(m.struct, at, name .. '.', depth + 1, out, memo)
    elseif depth == 0 or base > 0 then
      if m.type == 'ArrayProperty' and m.inner then
        local inner = element_pointers(m.inner, 0, memo)
        if #inner > 0 then out[#out + 1] = {kind = 'array', offset = at, name = name, stride = m.inner.elem_size, inner = inner} end
      elseif (m.type == 'SetProperty' or m.type == 'MapProperty') and m.stride then
        local map = m.type == 'MapProperty'
        local inner = element_pointers(map and m.value or m.inner, 0, memo)
        if map then for j, o in ipairs(inner) do inner[j] = o + m.value_offset end end
        if #inner > 0 then out[#out + 1] = {kind = map and 'map' or 'set', offset = at, name = name, stride = m.stride, inner = inner} end
      end
    end
  end
  return out
end

-- The allocated slots of a sparse set or map header (bytes at off), or nil.
local function sparse_slots(bytes, off)
  if #bytes < off + 0x38 then return nil end
  local data, num, max, b0, b1, b2, b3, secondary, numBits, maxBits, _, numFree =
    sunpack('<i8i4i4I4I4I4I4i8i4i4i4i4', bytes, off + 1)
  if num < 0 or max < num or num > MaxElements or numFree < 0 or numFree > num or numBits ~= num or maxBits < numBits or
     (num > 0 and data == 0) or (secondary == 0 and numBits > 128) then
    return nil
  end
  local bits = {b0, b1, b2, b3}
  if secondary ~= 0 and num > 0 then
    local words = (num + 31) // 32
    local ok, raw = pcall(mem.read, secondary, words * 4)
    if not ok then return nil end
    for w = 1, words do bits[w] = sunpack('<I4', raw, (w - 1) * 4 + 1) end
  end
  local slots = {}
  for s = 0, num - 1 do
    if ((bits[s // 32 + 1] or 0) >> (s % 32)) & 1 == 1 then slots[#slots + 1] = s end
  end
  return data, slots
end

-- unreal.route{target, from = {sources}, depth (8, at most 16), budget
-- (objects visited: 50000, at most 65536), outer (follow Outer too)}: a
-- breadth-first walk over reflected object references (object fields,
-- arrays, sets and map values of them or of structs holding them, structs
-- holding any, four structs deep) from each source. Returns {routes =
-- {{source, hops = {{holder, holder_name, field, kind, index?}, ...}}},
-- visited, depth, ended}: the shortest routes only (all the same length, at
-- most 4); ended is found, depth (none within depth hops), budget (none
-- before budget objects) or none (every reachable object visited). A
-- holder whose slot holds another object by the end reads holder = false.
-- Seen slots are a bitset filled in order and the queue stays under 65536
-- entries, so no table grows in one step a yield cannot split (a 200k-entry
-- hash part rehashes in one).
local MaxRoute = 1 << 16
local RouteOptions = {'target', 'from', 'depth', 'budget', 'outer'}
function U.route(args)
  args = check.options(args, RouteOptions, 'unreal.route') or {}
  if args.target == nil or args.from == nil then error('unreal.route: give target and from', 2) end
  P.enter(P.Margin)
  local target = ue.info(U.ref(args.target))
  local depth_max = mmin(args.depth or 8, 16)
  local budget = mmin(args.budget or 50000, MaxRoute)
  local follow_outer = args.outer
  local from = args.from
  if type(from) ~= 'table' or from.ref then from = {from} end
  -- The queue as parallel integer arrays: slot, parent node, hop's edge and element, depth, source.
  local q_slot, q_addr, q_parent, q_edge, q_elem, q_depth, q_source = {}, {}, {}, {}, {}, {}, {}
  local edge_list, edge_ids = {}, {}   -- every edge seen, by id; per class index: its edges' ids
  local seen, memo = {}, {}
  for w = 1, ue.count() // 64 + 1 do
    seen[w] = 0
    if (w & 4095) == 0 then P.breathe() end
  end
  local function mark(index)
    local w, bit = (index >> 6) + 1, 1 << (index & 63)
    local word = seen[w]
    if not word or (word & bit) ~= 0 then return false end  -- past the table's count: treated as seen
    seen[w] = word | bit
    return true
  end
  local sources = {}
  for i, s in ipairs(from) do
    local info = ue.info(U.ref(s))
    sources[i] = info
    if mark(info.index) then
      local n = #q_slot + 1
      q_slot[n], q_addr[n], q_parent[n], q_edge[n], q_elem[n], q_depth[n], q_source[n] = info.index, info.address, 0, 0, 0, 0, i
    end
  end
  -- The object queued at node, when its slot still holds it.
  local function still(node)
    local r = ue.ref(q_slot[node])
    if r and ue.info(r).address == q_addr[node] then return r end
    return nil
  end
  local found, found_depth, deepest = {}, nil, 0
  local head = 1
  local function hit(node, child, address, edge, element)
    local n = #q_slot + 1
    q_slot[n], q_addr[n], q_parent[n], q_edge[n], q_elem[n], q_depth[n], q_source[n] = child, address, node, edge, element,
      q_depth[node] + 1, q_source[node]
    return n
  end
  P.wait_game()
  for _, info in ipairs(sources) do
    if info.index == target.index then return {routes = {{source = info.name, hops = {}}}, visited = #q_slot, depth = 0, ended = 'found'} end
  end
  while head <= #q_slot and #q_slot < budget do
    local node = head
    head = head + 1
    local d = q_depth[node]
    if found_depth and d >= found_depth then break end
    if d >= depth_max then break end
    deepest = mmax(deepest, d)
    local r = still(node)
    local ok, info = pcall(ue.info, r)
    if r and ok then
      local cls = ue.info(info.class).index
      local ids = edge_ids[cls]
      if not ids then
        ids = {}
        for _, e in ipairs(edges_of(info.class, 0, '', 0, {}, memo)) do
          edge_list[#edge_list + 1] = e
          ids[#ids + 1] = #edge_list
        end
        if follow_outer then
          edge_list[#edge_list + 1] = {kind = 'outer', offset = ue.layout().object.outer, name = 'Outer'}
          ids[#ids + 1] = #edge_list
        end
        edge_ids[cls] = ids
      end
      local size = 0
      for _, id in ipairs(ids) do
        local e = edge_list[id]
        local need = (e.kind == 'field' or e.kind == 'outer') and 8 or (e.kind == 'array' and 16 or 0x38)
        size = mmax(size, e.offset + need)
      end
      local fine, bytes = pcall(ue.read, r, 0, size)
      if fine then
        local function visit(pointer, id, element)
          if pointer == 0 or #q_slot >= budget then return end
          local child = ue.object(pointer)
          if not child then return end
          local index = ue.info(child).index
          if index == target.index then
            -- Not marked seen: another holder at this depth is another shortest route.
            if #found < 4 then
              local n = hit(node, index, pointer, id, element)
              found_depth = q_depth[n]
              found[#found + 1] = n
            end
            return
          end
          if not mark(index) then return end
          hit(node, index, pointer, id, element)
        end
        -- The edges' bytes were copied before any yield; after one, the
        -- holder must still be the object queued, or its copied pointers
        -- (array data, elements) are dropped with the rest of its edges.
        local held = true
        local function pause()
          if P.breathe() and not still(node) then held = false end
          return held
        end
        for _, id in ipairs(ids) do
          local e = edge_list[id]
          if e.kind == 'field' or e.kind == 'outer' then
            visit(sunpack('<i8', bytes, e.offset + 1), id, 0)
          elseif e.kind == 'array' then
            local data, n = sunpack('<i8i4', bytes, e.offset + 1)
            n = mmin(n, MaxElements)
            if data ~= 0 and n > 0 and n * e.stride <= (1 << 20) then
              local okr, elems = pcall(mem.read, data, n * e.stride)
              if okr then
                for k = 0, n - 1 do
                  for _, o in ipairs(e.inner) do visit(sunpack('<i8', elems, k * e.stride + o + 1), id, k) end
                  if (k & 15) == 15 and not pause() then break end
                end
              end
            end
          else
            local data, slots = sparse_slots(bytes, e.offset)
            if data and #slots > 0 and (slots[#slots] + 1) * e.stride <= (1 << 20) then
              local okr, elems = pcall(mem.read, data, (slots[#slots] + 1) * e.stride)
              if okr then
                for k, s in ipairs(slots) do
                  for _, o in ipairs(e.inner) do visit(sunpack('<i8', elems, s * e.stride + o + 1), id, s) end
                  if (k & 15) == 15 and not pause() then break end
                end
              end
            end
          end
          if #found >= 4 or not held then break end
        end
      end
    end
    P.breathe()
  end
  -- The routes, each from its source to the target.
  local routes = {}
  for _, last in ipairs(found) do
    local hops, n = {}, last
    while q_parent[n] ~= 0 do
      local parent = q_parent[n]
      local holder = still(parent)
      local e = edge_list[q_edge[n]]
      local hop = {holder = holder or false, holder_name = holder and ue.info(holder).name, field = e.name, kind = e.kind}
      if e.kind ~= 'field' and e.kind ~= 'outer' then hop.index = q_elem[n] end
      table.insert(hops, 1, hop)
      n = parent
    end
    routes[#routes + 1] = {source = sources[q_source[last]].name, hops = hops}
  end
  local ended = #routes > 0 and 'found' or (#q_slot >= budget and 'budget') or
                ((head <= #q_slot) and 'depth') or 'none'
  return {routes = routes, visited = #q_slot, depth = found_depth or deepest, ended = ended}
end

-- unreal.field_find{text, type, class, owner, struct, max (200), after}:
-- text: part of the field's name (any case); type: its property type
-- ('FloatProperty', or 'Float'); class: an object-like field (or an array,
-- set or map of them, or a class field's meta class) holding that class or
-- a subclass; struct: a struct field (or a container of them) of that
-- struct or one deriving from it; owner: only owners that are or derive
-- from that class or struct. Every name is matched in any case, so the
-- type, class and struct filters find fields whose names are obfuscated.
-- Rows are in table order; a page ends at max rows with after, which a
-- next call passes back to go on (the owner's slot << 16 | the fields of
-- it already passed). An owner whose fields do not read is counted in
-- unreadable; an owner whose slot holds another object after a yield is
-- left out.
local function type_name(text)
  local want = slower(text)
  if not sfind(want, 'property$') then want = want .. 'property' end
  return want
end

-- A compact field row: the names of what it holds, not refs.
local function field_row(p, owner)
  P.prop_names(p)
  local row = {owner = owner, name = p.name, type = p.type, offset = p.offset, size = p.size,
               class_name = p.class_name, struct_name = p.struct_name}
  if p.meta_class then row.meta_class_name = ue.info(p.meta_class).name end
  for _, key in ipairs{'inner', 'value'} do
    local q = p[key]
    if q then
      local part = {type = q.type, size = q.size, class_name = q.class_name, struct_name = q.struct_name}
      if q.meta_class then part.meta_class_name = ue.info(q.meta_class).name end
      row[key] = part
    end
  end
  return row
end

local FieldFindOptions = {'text', 'type', 'class', 'owner', 'struct', 'max', 'after'}
function U.field_find(args)
  args = args or {}
  if type(args) ~= 'table' then error('unreal.field_find: give {text, type, class, owner, struct, max, after}', 2) end
  check.options(args, FieldFindOptions, 'unreal.field_find')
  for _, key in ipairs{'text', 'type', 'class', 'owner', 'struct'} do
    if args[key] ~= nil and type(args[key]) ~= 'string' then error('unreal.field_find: ' .. key .. ' is a name (text)', 2) end
  end
  local text, max, after = args.text, args.max or 200, args.after or 0
  local kind = args.type and type_name(args.type)
  local cls, owner, struct = args.class and slower(args.class), args.owner and slower(args.owner),
                             args.struct and slower(args.struct)
  if mtype(max) ~= 'integer' or max < 1 then error('unreal.field_find: max is a whole number of at least 1', 2) end
  if mtype(after) ~= 'integer' or after < 0 then error('unreal.field_find: after is the cursor a page gave', 2) end
  text = text ~= '' and text and slower(text) or nil
  local from, skip = after >> 16, after & 0xFFFF
  -- Per call caches, by slot: classes of classes and structs, owners, held classes, held structs.
  local classes, scripts, owners, held, structs, state = {}, {}, {}, {}, {}, {}
  local function holds(q, key)
    local r = q[key]
    return r and P.class_matches(ue.info(r).index, cls, held, state)
  end
  local function holds_class(q)
    return q and (holds(q, 'class') or holds(q, 'meta_class'))
  end
  local function holds_struct(q)
    return q and q.type == 'StructProperty' and q.struct and P.class_matches(ue.info(q.struct).index, struct, structs, state)
  end
  local function fits(p)
    if text and not sfind(slower(p.name), text, 1, true) then return false end
    if kind and slower(p.type) ~= kind then return false end
    if cls and not (holds_class(p) or holds_class(p.inner) or holds_class(p.value)) then return false end
    if struct and not (holds_struct(p) or holds_struct(p.inner) or holds_struct(p.value)) then return false end
    return true
  end
  local rows, walked, fields, unreadable = {}, 0, 0, 0
  local function page(next_after)
    return {rows = rows, after = next_after, owners = walked, fields = fields,
            unreadable = unreadable > 0 and unreadable or nil, note = state.note}
  end
  P.enter(P.Margin)
  P.wait_game()
  local first, count = from, ue.count()
  while first < count do
    local idx, cl, _, _, _, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local slot, c = idx[i], cl[i]
      local cold = c >= 0 and classes[c] == nil   -- a class new to this call walks its parents (twice)
      if c >= 0 and (P.class_matches(c, 'class', classes, state) or P.class_matches(c, 'scriptstruct', scripts, state))
         and (not owner or P.class_matches(slot, owner, owners, state)) then
        -- The slot must still hold the object the batch saw: a yield lets the game free and reuse it.
        local r = ue.ref(slot)
        local info = r and ue.info(r)
        if info and info.address == at[i] then
          local ok, props = pcall(ue.props, r)
          if ok then
            walked = walked + 1
            for k = (slot == from and skip or 0) + 1, #props do
              local p = props[k]
              fields = fields + 1
              if fits(p) then
                if #rows >= max then return page(slot << 16 | (k - 1)) end
                rows[#rows + 1] = field_row(p, info.name)
              end
              if (k & 31) == 0 then P.breathe() end
            end
          else
            unreadable = unreadable + 1
          end
        end
        P.breathe()
      end
      if cold or (i & 63) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  return page(nil)
end

-- P.layout_field(p): a ue.props descriptor as the layout rows take it
-- (export_layout, the SDK dump): {name, type, offset, size, dim, flags,
-- mask?, struct?, enum?, class? (the meta class when there is one),
-- meta_class?, underlying? (an enum property's integer type), inner?,
-- value? ({type, size, struct?, enum?, class?}), stride?, value_offset?},
-- the types it names by short name.
local function layout_part(q)
  local out = {type = q.type, size = q.elem_size or q.size or 0}
  if q.struct then out.struct = ue.info(q.struct).name end
  if q.enum then out.enum = ue.info(q.enum).name end
  local c = q.meta_class or q.class
  if c then out.class = ue.info(c).name end
  return out
end
function P.layout_field(p)
  local f = {name = p.name, type = p.type, offset = p.offset, size = p.size, dim = p.dim, flags = p.flags}
  if p.mask ~= nil then f.mask = p.mask end
  if p.struct then f.struct = ue.info(p.struct).name end
  if p.enum then f.enum = ue.info(p.enum).name end
  local c = p.meta_class or p.class
  if c then f.class = ue.info(c).name end
  if p.meta_class then f.meta_class = f.class end
  if p.type == 'EnumProperty' then
    if p.inner then f.underlying = p.inner.type end
  else
    if p.inner then f.inner = layout_part(p.inner) end
    if p.value then f.value = layout_part(p.value) end
  end
  if p.stride then
    f.stride = p.stride
    if p.value_offset ~= nil then f.value_offset = p.value_offset end
  end
  return f
end

-- P.sdk_page(after, max, functions): one page of the SDK dump (python
-- export.dump_sdk): every class, script struct and enum object in table
-- order from slot after, until max rows (an owner, each of its fields, an
-- enum; with functions, each function and each of its parameters) are in,
-- whole owners only. Returns {types = {{path, name, package, kind, super?,
-- size, flags, fields, functions?, functions_unreadable?}}, enums = {{path,
-- name, package, flags, entries}}, unreadable = {paths}, after (the next
-- slot; nil at the end)}. With functions, a class's own functions (ue.funcs;
-- script structs have none): {name, flags, parms_size, return_offset (nil
-- when none), exec ({rva, module?} or {addr} when in no module; nil when
-- null), params (P.layout_field each)}; a class whose functions do not read
-- keeps its fields and says functions_unreadable. An owner whose slot holds
-- another object after a yield is left out, as field_find leaves it.
local NoReturn = 0xFFFF   -- UFunction::ReturnValueOffset when it returns nothing
-- Where an address is: {rva, module?} in mods (the first the process image), {addr} in none.
local function placed_in(mods, addr)
  for k, m in ipairs(mods) do
    if addr >= m.base and addr - m.base < m.size then
      return {rva = addr - m.base, module = k > 1 and m.name or nil}
    end
  end
  return {addr = addr}
end
local function function_rows(r, mods)
  local rows, count = {}, 0
  for _, f in ipairs(ue.funcs(r)) do
    local p = ue.params(f.fn)
    local params = {}
    for k = 1, #p.params do params[k] = P.layout_field(p.params[k]) end
    rows[#rows + 1] = {name = f.name, flags = f.flags, parms_size = p.parms_size,
                       return_offset = p.return_offset ~= NoReturn and p.return_offset or nil,
                       exec = p.exec_addr ~= 0 and placed_in(mods, p.exec_addr) or nil, params = params}
    count = count + 1 + #params
    P.breathe()
  end
  return rows, count
end
function P.sdk_page(after, max, functions)
  after, max = after or 0, max or 4000
  if mtype(after) ~= 'integer' or after < 0 then error('sdk_page: after is the slot a page gave', 2) end
  if mtype(max) ~= 'integer' or max < 1 then error('sdk_page: max is a whole number of at least 1', 2) end
  if functions ~= nil and type(functions) ~= 'boolean' then error('sdk_page: functions is true or false', 2) end
  local mods = functions and mem.modules()
  local classes, scripts, enums_of, state = {}, {}, {}, {}
  local types, enums, unreadable, rows = {}, {}, {}, 0
  -- The object's path (P.path's) and its package (the outermost outer's name).
  local function where(info)
    local parts, outer, steps, package = {info.path_name or info.name}, info.outer, 0, nil
    while outer and steps < P.MaxOuterSteps do
      local up = ue.info(outer)
      package = up.path_name or up.name
      table.insert(parts, 1, package)
      outer, steps = up.outer, steps + 1
    end
    return table.concat(parts, '.'), package
  end
  P.enter(P.Margin)
  P.wait_game()
  local first, count = after, ue.count()
  while first < count do
    local idx, cl, _, _, _, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local slot, c = idx[i], cl[i]
      if rows >= max then
        return {types = types, enums = enums, unreadable = unreadable, after = slot}
      end
      local kind
      local cold = c >= 0 and classes[c] == nil   -- a class new to this call walks its parents (up to 3 times)
      if c >= 0 then
        if P.class_matches(c, 'class', classes, state) then kind = 'class'
        elseif P.class_matches(c, 'scriptstruct', scripts, state) then kind = 'struct'
        elseif P.class_matches(c, 'enum', enums_of, state) then kind = 'enum' end
      end
      if kind then
        local r = ue.ref(slot)
        local info = r and ue.info(r)
        if info and info.address == at[i] then
          local path, package = where(info)
          if kind == 'enum' then
            local ok, entries = pcall(ue.enum, r)
            if ok then
              enums[#enums + 1] = {path = path, name = info.name, package = package, flags = info.flags, entries = entries}
              rows = rows + 1
            else
              unreadable[#unreadable + 1] = path
            end
          else
            local ok, up, size = pcall(ue.super, r)
            local okp, props = false, nil
            if ok then okp, props = pcall(ue.props, r) end
            local super = ok and okp and up and ue.info(up).name or nil
            local fields = {}
            -- A ref a field names can go stale across a yield (the game freed it): that owner is unreadable.
            local okf = ok and okp and pcall(function()
              for k = 1, #props do
                fields[k] = P.layout_field(props[k])
                if (k & 31) == 0 then P.breathe() end
              end
            end)
            local funcs, lost, more
            if okf and functions and kind == 'class' then
              local okc
              okc, funcs, more = pcall(function_rows, r, mods)
              if not okc then funcs, lost, more = nil, true, 0 end
            end
            if okf then
              types[#types + 1] = {path = path, name = info.name, package = package, kind = kind, super = super,
                                   size = size or 0, flags = info.flags, fields = fields, functions = funcs,
                                   functions_unreadable = lost}
              rows = rows + 1 + #props + (more or 0)
            else
              unreadable[#unreadable + 1] = path
            end
          end
        end
        P.breathe()
      end
      if cold or (i & 63) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  return {types = types, enums = enums, unreadable = unreadable}
end

-- unreal.engine_version([image]): FEngineVersion::Current() found by its
-- shape, no signature. The branch text it names ("++UE5+Release-5.3") is a
-- literal in the image's read-only data, UTF-16 or narrow; its major.minor
-- (the first "N.N" after the branch's second '+') starts the static in the
-- image's writable data: u16 major, minor, patch at +0, u32 changelist at
-- +8 (bit 31: a licensee build), then the branch FString at +16 ({data,
-- num, max}) whose text is one found. The static is the running build's
-- own answer (a launcher or a patch can change the changelist the
-- literals were built with); a full version literal
-- ("5.3.2-29314046+++UE5+Release-5.3", the version resource's text) is the
-- fallback. status: found (version is FEngineVersion::ToString's text;
-- count statics agreeing on major.minor, the highest patch and changelist
-- kept: CompatibleWith() is the other; from = static or text),
-- branch_only (the text, no static and no full literal), not_found.
-- image ({name, base, size}): the process image by default.
local VersionHits = 4096  -- hits one search returns; a section is searched page by page
local function branch_text(t)
  return t and #t <= 128 and smatch(t, '^%+%+[%w%._%-]+%+[%w%._%-]+$') and t
end
-- Calls fn(hit) for every hit of pattern in [from, to), a search of
-- VersionHits at a time; stops early when fn returns true.
local function each_hit(pattern, from, to, align, fn)
  while from < to do
    local hits, done = mem.search{pattern, from = from, to = to, align = align, max = VersionHits}
    for _, h in ipairs(hits) do
      if fn(h) then return end
    end
    if done or #hits == 0 then return end
    from = hits[#hits] + align
  end
end
function U.engine_version(image)
  image = image or mem.modules()[1]
  local how = "the branch text in " .. image.name .. "'s read-only data, then the FEngineVersion static in its writable data"
  local branches, seen, fulls, rodata, data = {}, {}, {}, {}, {}
  for _, s in ipairs(mem.sections(image.base).sections) do
    if s.size > 0 and not s.executable then
      if s.writable then data[#data + 1] = s elseif s.readable then rodata[#rodata + 1] = s end
    end
  end
  for _, s in ipairs(rodata) do
    for _, wide in ipairs({true, false}) do
      local unit = wide and 2 or 1
      local function char(at) return at >= s.addr and (wide and mem.u16(at) or mem.u8(at)) or 0 end
      each_hit(wide and '+\0+\0' or '++', s.addr, s.addr + s.size, unit, function(h)
        local before = char(h - unit)
        if before == 0 then
          -- A string's start: no character before it ("C++" is not a branch).
          local text = branch_text(wide and mem.wstr(h, 129) or mem.cstr(h, 129))
          if text and not seen[text] then
            seen[text] = true
            branches[#branches + 1] = text
          end
        elseif before == 43 and #fulls < 8 then
          -- "...-CL+" then the branch: back over the version's digits, dots and dash to the string's start.
          local start = h - unit
          for _ = 1, 40 do
            local c = char(start - unit)
            if not (c == 45 or c == 46 or (c >= 48 and c <= 57)) then break end
            start = start - unit
          end
          if char(start - unit) == 0 then
            local text = wide and mem.wstr(start, 200) or mem.cstr(start, 200)
            local ma, mi, pa, cl, br = smatch(text, '^(%d+)%.(%d+)%.(%d+)%-(%d+)%+(.+)$')
            if ma and branch_text(br) then
              fulls[#fulls + 1] = {text = text, at = start, major = tonumber(ma), minor = tonumber(mi),
                                   patch = tonumber(pa), changelist = tonumber(cl), branch = br}
            end
          end
        end
      end)
    end
  end
  for _, f in ipairs(fulls) do
    if not seen[f.branch] then
      seen[f.branch] = true
      branches[#branches + 1] = f.branch
    end
  end
  if #branches == 0 then return {status = 'not_found', how = how .. ': no branch text ("++Branch+Name")'} end
  tsort(branches, function(a, b) return #a < #b or (#a == #b and a < b) end)
  local known, best, count = {}, nil, 0
  for _, b in ipairs(branches) do known[b] = true end
  -- The major.minor pairs to look for: each branch's (when it names one), then each full literal's.
  local wanted = {}
  for _, b in ipairs(branches) do
    local major, minor = smatch(b, '^%+%+[^+]+%+%D-(%d+)%.(%d+)')
    if major then wanted[#wanted + 1] = {tonumber(major), tonumber(minor)} end
  end
  for _, f in ipairs(fulls) do wanted[#wanted + 1] = {f.major, f.minor} end
  local tried = {}
  for _, mm in ipairs(wanted) do
    local major, minor = mm[1], mm[2]
    local key = major and minor and major < 0x10000 and minor < 0x10000 and (major << 16 | minor)
    if key and not tried[key] then
      tried[key] = true
      for _, s in ipairs(data) do
        local to = s.addr + s.size
        each_hit(spack('<I2I2', major, minor), s.addr, to, 8, function(h)
          if h + 32 > to then return end
          local patch, cl = mem.u16(h + 4), mem.u32(h + 8)
          local ptr, num, cap = mem.ptr(h + 16), mem.i32(h + 24), mem.i32(h + 28)
          local text = ptr and num > 1 and num <= 129 and cap >= num and mem.readable(ptr, num * 2) and mem.wstr(ptr, num)
          if text and #text == num - 1 and known[text] then
            count = count + 1
            local rank = (patch << 32) | (cl & 0x7fffffff)
            if not best or rank > best.rank then
              best = {rank = rank, at = h, major = major, minor = minor, patch = patch, cl = cl, branch = text}
            end
          end
        end)
      end
    end
  end
  if best then
    local changelist = best.cl & 0x7fffffff
    return {status = 'found',
            version = sformat('%d.%d.%d-%d+%s', best.major, best.minor, best.patch, changelist, best.branch),
            major = best.major, minor = best.minor, patch = best.patch, changelist = changelist,
            licensee = (best.cl & 0x80000000) ~= 0, branch = best.branch, rva = best.at - image.base,
            count = count, from = 'static', how = how}
  end
  if #fulls > 0 then
    local f = fulls[1]
    return {status = 'found', version = f.text, major = f.major, minor = f.minor, patch = f.patch,
            changelist = f.changelist, branch = f.branch, rva = f.at - image.base, count = #fulls, from = 'text',
            how = "the full version text in " .. image.name .. "'s read-only data (no FEngineVersion static names its branch)"}
  end
  return {status = 'branch_only', branch = branches[1], branches = #branches > 1 and branches or nil,
          how = how .. ': no static names the branch'}
end

-- P.sdk_globals([image]): the engine globals external tools ask for,
-- as offsets (rva) in the module holding them (python export.dump_sdk writes
-- them as the SDK's globals row). Each is {status, what, how} plus, when
-- found, rva (and module when not the process image):
-- GObjects is ue.layout's table: the FChunkedFixedUObjectArray (stock
-- FUObjectArray.ObjObjects, at +0x10 of the FUObjectArray); GNames its
-- pool: the FNamePool (its allocator first). GWorld and GEngine are the
-- static slots in the image's writable, non-executable sections holding
-- unreal.world()'s world and its engine object: one 8-aligned hit is
-- found, several are ambiguous (count, the first few as candidates, more
-- when a search stopped at its cap), none not_found; never a guess.
-- EngineVersion is unreal.engine_version(image)'s answer (status
-- unavailable with its error when it failed). ProcessEvent is
-- Default__Object's vtable entry at ue.layout()'s process_event_slot (slot,
-- check: the call group's verdict on that slot), found only when it lies in
-- an executable section of a module; vtables counts the distinct vtables of
-- every class default object, agree those holding the same entry there,
-- others the entries the rest hold (overrides, as AActor's), most first,
-- the first 8 (others_more: how many more).
-- image ({name, base, size}) is the module searched: the process image by
-- default; tests pass a stand-in (mem.search skips the agent's own image).
local GlobalHits = 8   -- hits a section's search keeps; candidates shown
local DefaultObject = 0x10   -- RF_ClassDefaultObject
local function ptr_at(a)
  local ok, p = pcall(mem.ptr, a)
  return ok and p or nil
end
-- ProcessEvent: {status, rva?, module?, slot, check, vtables?, agree?, others?, others_more?, what, how}.
local function process_event(layout, mods, image, holder)
  local what = 'UObject::ProcessEvent (a UObject vtable entry)'
  local slot = layout.reflection and layout.reflection.process_event_slot
  local check = layout.groups and layout.groups.call
  if mtype(slot) ~= 'integer' then
    return {status = 'unavailable', what = what, how = 'ue.layout() gives no process_event_slot'}
  end
  local how = sformat("Default__Object's vtable entry at ue.layout().reflection.process_event_slot (0x%x)", slot)
  local ok, cdo = pcall(U.ref, 'Default__Object')
  local vt = ok and cdo and ptr_at(ue.info(cdo).address)
  local entry = vt and ptr_at(vt + slot * 8)
  if not entry then
    return {status = 'unavailable', slot = slot, check = check, what = what,
            how = how .. (ok and cdo and ': its vtable or that entry is unreadable' or ': no Default__Object')}
  end
  local m = holder(entry)
  if not m then return {status = 'outside', addr = entry, slot = slot, check = check, what = what, how = how .. '; in no loaded module'} end
  local code = false
  for _, s in ipairs(mem.sections(m.base).sections) do
    if s.executable and entry >= s.addr and entry - s.addr < s.size then code = true end
  end
  if not code then
    return {status = 'unavailable', addr = entry, slot = slot, check = check, what = what,
            how = how .. ': the entry is in no executable section of ' .. m.name}
  end
  local out = {status = 'found', rva = entry - m.base, slot = slot, check = check, what = what, how = how}
  if m.base ~= image.base then out.module = m.name end
  -- Every class default object's vtable, once each: how many hold the same entry at that slot.
  local seen, others, vtables, agree = {}, {}, 0, 0
  local first, count = 0, ue.count()
  while first < count do
    local idx, _, _, _, fl, at = ue.objects(first, Batch)
    for i = 1, #idx do
      if (fl[i] & DefaultObject) ~= 0 then
        local v = ptr_at(at[i])
        if v and not seen[v] and holder(v) then
          seen[v] = true
          local e = ptr_at(v + slot * 8)
          if e then
            vtables = vtables + 1
            if e == entry then agree = agree + 1 else others[e] = (others[e] or 0) + 1 end
          end
        end
      end
      if (i & 255) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  local list = {}
  for e, n in pairs(others) do list[#list + 1] = {e, n} end
  tsort(list, function(a, b) return a[2] > b[2] or (a[2] == b[2] and a[1] < b[1]) end)
  out.vtables, out.agree, out.others = vtables, agree, {}
  for k = 1, mmin(#list, GlobalHits) do
    local o = placed_in(mods, list[k][1])
    o.vtables = list[k][2]
    out.others[k] = o
  end
  out.others_more = #list > GlobalHits and #list - GlobalHits or nil
  return out
end
function P.sdk_globals(image)
  P.enter(P.Margin)
  P.wait_game()
  local mods = mem.modules()
  if image then
    table.insert(mods, 1, image)
  else
    image = mods[1]
  end
  local layout = ue.layout()
  local function holder(addr)
    for _, m in ipairs(mods) do
      if addr >= m.base and addr - m.base < m.size then return m end
    end
  end
  local function placed(addr, what, how)
    local m = holder(addr)
    if not m then return {status = 'outside', addr = addr, what = what, how = how .. '; in no loaded module'} end
    local out = {status = 'found', rva = addr - m.base, what = what, how = how}
    if m.base ~= image.base then out.module = m.name end
    return out
  end
  local out = {
    module = image.name,
    GObjects = placed(layout.table_addr, 'FChunkedFixedUObjectArray (FUObjectArray.ObjObjects; stock FUObjectArray starts 0x10 before)',
                      'ue.layout().table_addr (' .. tostring(layout.table_source) .. ')'),
    GNames = placed(layout.pool_addr, 'FNamePool',
                    'ue.layout().pool_addr (' .. tostring(layout.pool_source) .. ')'),
  }
  out.ProcessEvent = process_event(layout, mods, image, holder)
  local ok, world, extra = pcall(U.world)
  local engine = ok and extra.engine or P.engine_ref
  if engine and not pcall(ue.info, engine) then engine = nil end
  local targets = {}
  if ok then
    targets[#targets + 1] = {'GWorld', ue.info(world).address, 'UWorld* (GWorld, a UWorldProxy)', 'unreal.world()'}
  else
    out.GWorld = {status = 'unavailable', what = 'UWorld* (GWorld, a UWorldProxy)', how = 'unreal.world() failed: ' .. tostring(world)}
  end
  if engine then
    targets[#targets + 1] = {'GEngine', ue.info(engine).address, 'UEngine* (GEngine)', "unreal.world()'s engine object"}
  else
    out.GEngine = {status = 'unavailable', what = 'UEngine* (GEngine)', how = 'no live GameEngine or Engine object'}
  end
  -- The searches run off the tick (posted): every ue read is done by now.
  local okv, version = pcall(U.engine_version, image)
  out.EngineVersion = okv and version or {status = 'unavailable', how = 'unreal.engine_version failed: ' .. tostring(version)}
  local data = {}
  for _, s in ipairs(mem.sections(image.base).sections) do
    if s.writable and not s.executable and s.size > 0 then data[#data + 1] = s end
  end
  for _, t in ipairs(targets) do
    local name, addr, what, source = t[1], t[2], t[3], t[4]
    local how = 'the 8-aligned slot in ' .. image.name .. "'s writable data holding " .. source .. "'s address"
    local hits, more = {}, false
    for _, s in ipairs(data) do
      local got, done = mem.search{spack('<I8', addr), from = s.addr, to = s.addr + s.size, align = 8, max = GlobalHits}
      for _, h in ipairs(got) do hits[#hits + 1] = h - image.base end
      if not done then more = true end
    end
    if #hits == 1 then
      out[name] = {status = 'found', rva = hits[1], what = what, how = how}
    elseif #hits == 0 then
      out[name] = {status = 'not_found', what = what, how = how}
    else
      tsort(hits)
      local shown = {}
      for k = 1, mmin(#hits, GlobalHits) do shown[k] = hits[k] end
      out[name] = {status = 'ambiguous', count = #hits, more = more or nil, candidates = shown, what = what, how = how}
    end
  end
  return out
end
