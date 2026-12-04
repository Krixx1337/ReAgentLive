-- class.lua: a class's or struct's fields and functions in one answer: what
-- it is, every field of its chain (most derived first, with offsets) and every
-- function (with the native interfaces' ones).
-- args: x (a class or struct name, a ref, or an object: its class), filter
--   (optional: names holding this text, any case)
-- returns: {type, super, size, fields = {{name, type, offset, size, owner}},
--   functions = {{name, owner, flags, interface}}}
-- example: lua_read{file = 'lua/ue/class.lua', args = {'PlayerController', 'aim'}}
-- needs: ue
local x, filter = ...
local t = unreal.struct(x)
local want = filter and filter:lower()
local function keep(name) return not want or name:lower():find(want, 1, true) ~= nil end
local d = unreal.describe(t)
local out = {type = d.name, class = d.class, super = d.super, size = d.size, fields = {}, functions = {}}
for _, p in ipairs(unreal.fields(t)) do
  if keep(p.name) then
    out.fields[#out.fields + 1] = {name = p.name, type = p.type, offset = p.offset, size = p.size, owner = p.owner}
  end
end
if (ue.info(t).class_cast & 0x20) ~= 0 then  -- CASTCLASS_UClass: any class kind, blueprint ones too
  for _, f in ipairs(unreal.functions(t)) do
    if keep(f.name) then
      out.functions[#out.functions + 1] = {name = f.name, owner = f.owner, flags = f.flags, interface = f.interface}
    end
  end
end
return out
