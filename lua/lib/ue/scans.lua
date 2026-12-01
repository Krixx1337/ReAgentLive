-- scans.lua: whole-table and whole-pool scans for the ue library (unreal.*),
-- the census, name-find, name-refs, owner and exec-entries as loops
-- over ue.objects, ue.names and mem.*. Each compares integers per slot and
-- builds refs for hits only; each yields through the library's breathe, so
-- it spans ticks, waits out ticks off the game thread (a loading screen) and
-- finishes. Each takes one options table and returns its rows (a list)
-- first, then more (true when max cut them) or the cursor to go on from
-- (nil at the end), then a summary when it has one.
-- unreal.census{class, max, samples}: live instances per exact class, most
--   first: rows {class, name, count, samples}, more, {classes, objects,
--   gone, unsampled};
-- unreal.name_find{text, max, exact, cursor}: pooled names holding text
--   (any case), names no object carries too (tags, rows): rows {index,
--   name} and the cursor to go on from (nil at the end);
-- unreal.refs{name or index, max}: the functions whose bytecode uses that
--   name (EX_NameConst): rows {fn, name, owner, offset, count}, more,
--   {functions, with_bytecode, note?} (note: what no rows means);
-- unreal.owner{addresses}: per address, the object whose memory holds it:
--   rows {address, ref, name, class, offset, size, outer?} or {address,
--   owner = false};
-- unreal.exec_entries{max}: every native function with its exec entry:
--   rows {exec, name, owner}, more;
-- unreal.peek(a [, {n, regions, owner}]): native.peek with Unreal kinds: a
--   pointer to a live object is kind object (object {ref, name, class}); a
--   value row whose low half is a pooled name index gets name_hint (a hint
--   only: most small numbers decode to some name); owner: each heap row
--   also gets owner, unreal.owner's row for it (one table walk);
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue, mem = ue, mem
local type, ipairs, error, pcall, tostring = type, ipairs, error, pcall, tostring
local mtype, mmin, mmax = math.type, math.min, math.max
local slower, sfind, spack, smatch = string.lower, string.find, string.pack, string.match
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
local CensusOptions = {'class:string', 'max:count', 'samples:index'}
function U.census(args)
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

-- unreal.name_find{text, max (64), exact, cursor}: pooled names, in pool
-- order; the second value is the cursor to pass to go on.
local NameFindOptions = {'text:string', 'max:count', 'exact:boolean', 'cursor:index'}
function U.name_find(args)
  args = check.options(args, NameFindOptions, 'unreal.name_find') or {}
  local text = args.text
  if not text or text == '' then error('unreal.name_find: give {text = ...}, the text to look for', 2) end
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

-- unreal.refs{name or index, max (512)}: functions whose bytecode holds
-- the name (its text, or its pooled index: a name_find row's) as an
-- EX_NameConst operand.
local RefsOptions = {'name:string', 'index:index', 'max:count'}
function U.refs(args)
  args = check.options(args, RefsOptions, 'unreal.refs') or {}
  local index = args.index
  if (args.name == nil) == (index == nil) then error('unreal.refs: give {name = ...} or {index = ...}, one of them', 2) end
  if args.name then
    local found = U.name_index(args.name)
    if not found then error('unreal.refs: the name pool has no name ' .. args.name, 2) end
    index = found.index
  end
  local pattern = NameConst .. spack('<i4', index)
  local max = args.max or 512
  local name_of, classes, rows = namer(), {}, {}
  local outer_name = header_namer(name_of)
  local outer_at = ue.layout().object.outer
  local functions, scripted = 0, 0
  local function summary()
    local s = {functions = functions, with_bytecode = scripted}
    if #rows == 0 then
      s.note = 'searched only script bytecode (EX_NameConst operands in ' .. scripted .. ' Blueprint/script functions); '
               .. 'native C++ code, values stored in objects (defaults, assets, data table rows), config and names built at '
               .. 'run time are not seen, so no rows means no '
               .. 'script function names it, not that the name is unused'
    end
    return s
  end
  P.enter(P.Margin)
  P.wait_game()
  local first, count = 0, ue.count()
  while first < count do
    local idx, cl, nm, _, _, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local cold = cl[i] >= 0 and classes[cl[i]] == nil
      if cl[i] >= 0 and function_class(cl[i], classes) then
        functions = functions + 1
        -- The slot must still hold the object the batch saw: a yield lets the game free and reuse it.
        local r = ue.ref(idx[i])
        if r and ue.info(r).address ~= at[i] then r = nil end
        local ok, code = false, nil
        if r then ok, code = pcall(ue.script, r) end
        if r and ok and #code > 0 then
          scripted = scripted + 1
          local hit, hits = sfind(code, pattern, 1, true), 0
          local offset = hit
          while hit do
            hits = hits + 1
            hit = sfind(code, pattern, hit + 1, true)
          end
          if hits > 0 then
            if #rows >= max then return rows, true, summary() end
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
  return rows, false, summary()
end

-- unreal.exec_entries{max (100000)}: every native function (FUNC_Native: a
-- native exec thunk of its own) with its exec entry, for labelling code.
local ExecOptions = {'max:count'}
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

-- unreal.owner{addresses}: the object whose memory holds each address (the
-- nearest object at or below it, when the address is inside its class's
-- size). Addresses in heap buffers (an array's elements) have no owner.
local OwnerOptions = {'addresses'}
function U.owner(args)
  args = check.options(args, OwnerOptions, 'unreal.owner') or {}
  local list = args.addresses
  if mtype(list) == 'integer' then list = {list} end
  if type(list) ~= 'table' or #list == 0 or #list > 1024 then
    error('unreal.owner: give {addresses = ...}, an address or a list of 1 to 1024 addresses', 2)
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

-- peek: native.peek's rows, objects and name hints added on a game-thread
-- tick before its region lookups (each waits a tick, off the game thread).
local PeekOptions = {'n:count', 'regions:boolean', 'owner:boolean'}
function U.peek(a, opts)
  opts = check.options(opts, PeekOptions, 'unreal.peek') or {}
  P.enter(P.Margin)
  local note
  local function classify(rows, values)
    local ok, why = pcall(P.wait_game)
    if not ok then
      note = 'no objects or name hints: ' .. tostring(why)
      return
    end
    local name = namer()
    for i, row in ipairs(rows) do
      local v = values[i]
      if row.kind == 'heap' and v & 7 == 0 then
        local found, r = pcall(ue.object, v)
        if found and r then
          local info = ue.info(r)
          row.kind, row.object = 'object', {ref = r, name = info.name, class = info.class_name}
        end
      elseif row.kind == 'value' and v ~= 0 then
        local lo, hi = v & 0xffffffff, (v >> 32) & 0xffffffff
        if lo > 0 and lo < 0x80000000 and hi < 0x10000 then
          local found, text
          if hi == 0 then found, text = pcall(name, lo)
          else found, text = pcall(ue.name, lo, hi) end
          if found and text then row.name_hint = text end
        end
      end
      if (i & 7) == 0 then P.breathe() end
    end
  end
  local out = native.peek(a, {n = opts.n, regions = opts.regions, classify = classify})
  if opts.owner then
    local list, at = {}, {}
    for _, row in ipairs(out.rows) do
      if row.kind == 'heap' or row.kind == 'mapped' then
        local k = #list + 1
        list[k], at[k] = row.ptr, row
      end
    end
    if #list > 0 then
      for i, found in ipairs(U.owner{addresses = list}) do
        found.address = nil
        at[i].owner = found.owner == false and false or found
      end
    end
  end
  if note then out.note = out.note and (out.note .. '; ' .. note) or note end
  return out
end
