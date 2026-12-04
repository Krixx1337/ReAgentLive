-- sdk.lua: the SDK dump walker, engine version and engine globals of the ue library
-- (unreal.*), loops over ue.objects and the image that yield through the
-- library's breathe.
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

local ue, mem = ue, mem
local type, ipairs, pairs, error, pcall, tostring = type, ipairs, pairs, error, pcall, tostring
local mtype, mmin = math.type, math.min
local sformat, spack, smatch =
  string.format, string.pack, string.match
local tsort = table.sort

local Batch = 1024

-- P.sdk_page(after, max, functions): one page of the SDK dump (python
-- export.dump_sdk): every class, script struct and enum object in table
-- order from slot after, until max rows (an owner, each of its fields, an
-- enum; with functions, each function and each of its parameters) are in,
-- whole owners only. Returns {types = {{path, name, package, kind, super?,
-- size, flags, fields, functions?, functions_unreadable?}}, enums = {{path,
-- name, package, flags, entries}}, unreadable = {paths}, after (the next
-- slot; nil at the end)}. With functions, a class's own functions (ue.funcs;
-- script structs have none): {name, flags, parms_size, return_offset (nil
-- when none), exec ({rva, module?} or {address} when in no module; nil when
-- null), params (P.layout_field each)}; a class whose functions do not read
-- keeps its fields and says functions_unreadable. An owner whose slot holds
-- another object after a yield is left out, as field_find leaves it.
local NoReturn = 0xFFFF   -- UFunction::ReturnValueOffset when it returns nothing
-- Where an address is: {rva, module?} in mods (the first the process image), {address} in none.
local function placed_in(mods, addr)
  for k, m in ipairs(mods) do
    if addr >= m.base and addr - m.base < m.size then
      return {rva = addr - m.base, module = k > 1 and m.name or nil}
    end
  end
  return {address = addr}
end
-- One function's row (the dump's and get's): {name, flags, parms_size, return_offset?, exec?, params}.
function P.function_row(fn, name, flags, mods)
  local p = ue.params(fn)
  local params = {}
  for k = 1, #p.params do params[k] = P.layout_field(p.params[k]) end
  return {name = name, flags = flags or p.flags, parms_size = p.parms_size,
          return_offset = p.return_offset ~= NoReturn and p.return_offset or nil,
          exec = p.exec_addr ~= 0 and placed_in(mods or mem.modules(), p.exec_addr) or nil, params = params}
end
local function function_rows(r, mods)
  local rows, count = {}, 0
  for _, f in ipairs(P.sliced(ue.funcs, r)) do
    local row = P.function_row(f.fn, f.name, f.flags, mods)
    rows[#rows + 1] = row
    count = count + 1 + #row.params
    P.breathe()
  end
  return rows, count
end
function P.sdk_page(after, max, functions)
  after, max = after or 0, max or 1000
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
            if ok then okp, props = pcall(P.sliced, ue.props, r) end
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
    local r = mem.search{pattern, from = from, to = to, align = align, max = VersionHits}
    for _, h in ipairs(r.hits) do
      if fn(h) then return end
    end
    if r.done then return end
    from = r.next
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
  if not m then return {status = 'outside', address = entry, slot = slot, check = check, what = what, how = how .. '; in no loaded module'} end
  local code = false
  for _, s in ipairs(mem.sections(m.base).sections) do
    if s.executable and entry >= s.addr and entry - s.addr < s.size then code = true end
  end
  if not code then
    return {status = 'unavailable', address = entry, slot = slot, check = check, what = what,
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
    if not m then return {status = 'outside', address = addr, what = what, how = how .. '; in no loaded module'} end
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
      local got = mem.search{spack('<I8', addr), from = s.addr, to = s.addr + s.size, align = 8, max = GlobalHits}
      for _, h in ipairs(got.hits) do hits[#hits + 1] = h - image.base end
      if not got.done then more = true end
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
