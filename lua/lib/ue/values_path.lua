-- values_path.lua: path resolution for the ue library (unreal.*): the steps of
-- a path ('A.B[2].C'), where it leads (P.resolve, P.resolve_at: the property,
-- the address of its value, the object holding it) and the refusal of a class
-- or struct object (P.instance). A Blueprint object's UberGraphFrame steps
-- into its uber graph's frame: 'UberGraphFrame.Temp_bool_IsClosed_Variable'
-- reads that local (a DoOnce's flag) by the ExecuteUbergraph function's
-- own properties. unreal.get and unreal.entries (values.lua) read
-- the value there.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check

local ue, mem = ue, mem
local type, ipairs, pairs, error, pcall, tonumber = type, ipairs, pairs, error, pcall, tonumber
local mmax = math.max
local sformat, sunpack, smatch, sgmatch, ssub = string.format, string.unpack, string.match, string.gmatch, string.sub

-- From values.lua, which loads first.
local keep_ref, keep_source, weak, Pointers, live_object =
  P.keep_ref, P.keep_source, P.weak, P.Pointers, P.live_object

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
      local graph = P.ubergraph_step(t, prop)
      if graph then
        -- A Blueprint's UberGraphFrame: on into the frame its uber graph function's locals live in.
        local bytes = mem.read(at, 8)
        if ctx then keep_source(ctx, at, bytes) end
        local frame = sunpack('<i8', bytes)
        if frame == 0 then error(sformat('unreal.get: %s holds no frame (null)', step.name), 3) end
        base, t, holder = frame, graph, nil
      elseif prop.type == 'StructProperty' and prop.struct then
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

-- The uber graph function whose locals a PointerToUberGraphFrame member of t (prop) points at: the
-- ExecuteUbergraph function of the class declaring it; nil for any other member.
function P.ubergraph_step(t, prop)
  if prop.type ~= 'StructProperty' or not prop.struct or ue.info(prop.struct).name ~= 'PointerToUberGraphFrame' then
    return nil
  end
  for _ = 1, 64 do
    if not t then break end
    if ue.info(t).name == prop.owner then
      for _, f in ipairs(ue.funcs(t)) do
        if ssub(f.name, 1, 16) == 'ExecuteUbergraph' then return f.fn end
      end
      break
    end
    t = ue.super(t)
  end
  error(sformat('unreal.get: %s.%s has no ExecuteUbergraph function for its frame', tostring(prop.owner), prop.name), 4)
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
