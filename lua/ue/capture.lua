-- capture.lua: the memory ranges the ue module reads, for a test fixture.
-- The object table (its header, chunk pointers and chunks), the name pool
-- (its header, block pointers and blocks), a sample of objects with their
-- classes and super structs, and for every class reached (and the objects
-- the layout checks read: Vector, Guid, Actor, KismetMathLibrary, ENetRole,
-- Default__Object) its reflection: the property chain with each
-- property's class and the structs, inners and enums it points to, the
-- functions with their parameters and bytecode, and enum name arrays. Two
-- pages around each, deduplicated. Only what the target can read is kept: a
-- slot that holds no pointer (an integer, a stale address) leads nowhere a
-- test could read, and its address may be one every process keeps for its
-- own structures, which the image host could not map. The client copies the
-- ranges with mem.copy and saves them (python -m reagentlive.ue.capture).
-- args: sample (objects to sample across the table, default 2000)
-- returns: {layout = ue.layout(), count, ranges = {{a, n, what}, ...}}
-- example: lua_read{file = 'lua/ue/capture.lua', args = {2000}}
-- needs: ue (ready: on an engine tick)
local sample = ... or 2000
local layout = ue.layout()
local shape, object, names = layout.shape, layout.object, layout.names
local PAGE = 4096
local ranges, pages = {}, {}

local function add(a, n, what)
  if a and n and n > 0 and mem.readable(a, 1) then ranges[#ranges + 1] = {a, n, what} end
end

local function two_pages(a, what)
  if not a or not mem.readable(a, 1) then return end
  local base = a - a % PAGE
  if not pages[base] then
    pages[base] = true
    add(base, 2 * PAGE, what)
  end
end

-- The ue library's yield (unreal._.breathe): it yields before a step could
-- outrun the tick's budget and waits for the game thread; a stand-in run with
-- no library (a test's fake engine) yields on a plain margin.
local breathe = unreal and unreal._ and unreal._.breathe or function()
  if rl.budget_us() < 1500 then rl.yield() end
end

-- The object table.
local tbl = layout.table_addr
add(tbl, math.max(shape.header_size or 0, shape.num_chunks + 4), 'table')
local chunks = mem.ptr(tbl + shape.objects)
local num = mem.i32(tbl + shape.num)
local num_chunks = mem.i32(tbl + shape.num_chunks)
local chunk_bytes = shape.per_chunk * shape.item_size
add(chunks, num_chunks * 8, 'chunk pointers')
local chunk_at = {}
for i = 0, num_chunks - 1 do
  local chunk = mem.ptr(chunks + 8 * i)
  chunk_at[i] = chunk
  add(chunk, chunk_bytes, 'chunk')
end

-- The name pool: blocks until the first empty pointer.
local pool = layout.pool_addr
local blocks = pool + names.blocks
local block_count = 0
for i = 0, 8191 do
  local block = mem.ptr(blocks + 8 * i)
  if not block then break end
  add(block, names.block_bytes, 'name block')
  block_count = i + 1
  if i % 32 == 0 then breathe() end
end
add(pool, names.blocks + 8 * math.max(block_count, 1), 'pool')

-- A sample of objects, their classes and their classes' super structs.
local refl = layout.reflection
local structs, queue = {}, {}
local function want(t)
  if t and not structs[t] and #queue < 20000 then
    structs[t] = true
    queue[#queue + 1] = t
  end
end
local function ptr_at(a)
  return mem.readable(a, 8) and mem.ptr(a)
end
local step = math.max(1, num // sample)
for index = 0, num - 1, step do
  local chunk = chunk_at[index // shape.per_chunk]
  if chunk then
    local item = chunk + (index % shape.per_chunk) * shape.item_size
    local obj = ptr_at(item + shape.item_object)
    if obj and mem.readable(obj, object.class + 8) then
      two_pages(obj, 'object')
      local class = mem.ptr(obj + object.class)
      if class then
        two_pages(class, 'class')
        want(class)
        local super = ptr_at(class + layout.super)
        if super then two_pages(super, 'super') end
      end
    end
  end
  breathe()
end

-- The reflection pass needs ue.layout().reflection and ue.object; a layout
-- without them (an older agent, a test's stand-in) captures the above only.
local walked = 1
if refl and ue.object and ue.info then
  -- The objects the layout checks read.
  if unreal and pcall and ipairs then
    for _, name in ipairs{'Object', 'Struct', 'Field', 'Class', 'Vector', 'Guid', 'Actor', 'KismetMathLibrary', 'ENetRole',
                          'Default__Object'} do
      local ok, hits = pcall(unreal.find, {name = name, exact = true, max = 8})
      for _, hit in ipairs(ok and hits or {}) do
        local a = ue.info(hit.ref).address
        two_pages(a, 'known')
        want(a)
        local vtable = ptr_at(a)
        if vtable then two_pages(vtable, 'vtable') end
      end
    end
  end

  -- An enum's name arrays: the stock TArray of {FName, int64} pairs, or two arrays and a count.
  local function enum_names(t)
    local data = ptr_at(t + refl.enum_names)
    local count = mem.readable(t + refl.enum_names + 8, 4) and mem.i32(t + refl.enum_names + 8)
    if data and count and count > 0 and count < 65536 then add(data, count * 16, 'enum names') end
    local names = ptr_at(t + refl.enum_names - 8)
    local n2 = mem.readable(t + refl.enum_names + 8, 4) and mem.i32(t + refl.enum_names + 8)
    if names and n2 and n2 > 0 and n2 < 65536 then add(names & ~1, n2 * 8, 'enum names') end
  end

  -- A property's typed slots (0x70 to 0x80: its struct, class, enum, inner,
  -- key or value): an object is queued; a property (an array's inner, a
  -- map's value) has its class and its own slots captured, three levels deep.
  local function typed_slots(p, depth)
    for off = 0x70, 0x80, 8 do
      local q = ptr_at(p + off)
      if q and mem.readable(q, 8) then
        two_pages(q, 'typed')
        if ue.object(q) then
          want(q)  -- a struct, a class or an enum it points to
        elseif depth < 3 then
          local qc = ptr_at(q + refl.field_class)
          if qc and mem.readable(qc, 8) then
            add(qc, 0x40, 'field class')
            typed_slots(q, depth + 1)
          end
        end
      end
    end
  end

  -- A property chain: each property, its class, and what its typed slots point to.
  local function properties(first)
    local p, n = first, 0
    while p and n < 4096 do
      two_pages(p, 'property')
      local fc = ptr_at(p + refl.field_class)
      if fc then add(fc, 0x40, 'field class') end
      typed_slots(p, 1)
      p = ptr_at(p + refl.field_next)
      n = n + 1
      if n % 8 == 0 then breathe() end
    end
  end

  -- Every struct reached: its chain up, its properties, functions and enums.
  local budget = 20000
  while walked <= #queue and walked <= budget do
    local t = queue[walked]
    walked = walked + 1
    if mem.readable(t, 0x70) then
      two_pages(t, 'struct')
      local up = ptr_at(t + layout.super)
      if up then want(up) end
      properties(ptr_at(t + refl.child_properties))
      local r = ue.object(t)
      local kind = r and ue.info(r).class_name
      if kind and kind:find('Enum$') then enum_names(t) end
      local fn, k = ptr_at(t + refl.children), 0
      while fn and k < 4096 do
        two_pages(fn, 'function')
        properties(ptr_at(fn + refl.child_properties))
        local code = ptr_at(fn + refl.script)
        local length = mem.readable(fn + refl.script + 8, 4) and mem.i32(fn + refl.script + 8)
        if code and length and length > 0 and length < (16 << 20) then add(code, length, 'script') end
        fn = ptr_at(fn + refl.ufield_next)
        k = k + 1
        if k % 8 == 0 then breathe() end
      end
    end
    breathe()
  end
end

return {layout = layout, count = num, ranges = ranges, structs = walked - 1}
