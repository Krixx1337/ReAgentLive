-- route.lua: the reachability route search of the ue library (unreal.*), a breadth-first
-- walk over reflected object references that yields through the library's breathe.
-- unreal.route{target, from, depth, budget, outer}: the shortest chains of
--   reflected object references from the sources to the target;
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem = ue, mem
local type, ipairs, error, pcall = type, ipairs, error, pcall
local mmin, mmax = math.min, math.max
local sunpack = string.unpack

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
