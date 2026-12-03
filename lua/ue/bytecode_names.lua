-- bytecode_names.lua: names for a decoded Blueprint script's operands, the
-- second half of the bytecode tool: properties are named by pairing each
-- struct's property chain (ChildProperties, then each FField's Next) with
-- ue.props, which lists the same chain in order, over the function, its
-- class chain, the called functions and the types the named properties hold.
-- args: fn (the function's ref), objects, properties, names (address and
--   name-index lists)
-- returns: {names, objects = {{name, owner, ref}}, properties = {{name,
--   type}}}, each list in the order asked, false where unresolved
-- example: lua_read{file = 'lua/ue/bytecode_names.lua', args = {fn, {}, {}, {}}} (the bytecode tool runs it)
-- needs: ue
local fn, objects, properties, names = ...
local P, refl = unreal._, ue.layout().reflection
local out = {names = {}, objects = {}, properties = {}}
for i, index in ipairs(names) do out.names[i] = ue.name(index) or false end
local seen, queue = {}, {}
local function want(r)
  local key = r and tostring(r)
  if key and not seen[key] and #queue < 256 then seen[key] = true queue[#queue + 1] = r end
end
local function chain(r)
  for _ = 1, 64 do
    if not r then return end
    local ok, up = pcall(ue.super, r)
    if not ok then return end
    want(r)
    r = up
  end
end
fn = ue.ref(fn)
chain(fn)
local info = ue.info(fn)
if info.outer then chain(info.outer) end
for i, a in ipairs(objects) do
  local r = ue.object(a)
  out.objects[i] = false
  if r then
    local o = ue.info(r)
    out.objects[i] = {name = o.name, owner = o.outer and ue.info(o.outer).name or nil, ref = r}
    chain(r)
  end
  P.breathe()
end
local pending, left = {}, 0
for _, a in ipairs(properties) do
  if not pending[a] then pending[a], left = true, left + 1 end
end
local found = {}
local function ptr_at(a) return mem.readable(a, 8) and mem.ptr(a) or nil end
local function holds(d)
  if not d then return end
  chain(d.struct)
  chain(d.class)
  chain(d.meta_class)
  holds(d.inner)
  holds(d.value)
end
local walked = 1
while left > 0 and walked <= #queue do
  local t = queue[walked]
  walked = walked + 1
  local ok, props = pcall(ue.props, t)
  if ok then
    local p, i = ptr_at(ue.info(t).address + refl.child_properties), 1
    while p and props[i] do
      if pending[p] then
        found[p], pending[p], left = {name = props[i].name, type = props[i].type}, nil, left - 1
        holds(props[i])
      end
      p, i = ptr_at(p + refl.field_next), i + 1
      if i % 64 == 0 then P.breathe() end
    end
  end
  P.breathe()
end
for i, a in ipairs(properties) do out.properties[i] = found[a] or false end
return out
