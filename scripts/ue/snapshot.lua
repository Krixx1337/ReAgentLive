-- snapshot.lua: an object's fields before and after some ticks, and what
-- changed between them: what a game action does to an object, read across
-- frames (the chunk spans ticks).
-- args: x (the object: a ref, its text, an address or an exact name), ticks
--   (to wait, default 30), paths (optional: the fields to compare; default
--   every field)
-- returns: {ticks, changed = {{path, before, after}}, same (fields that did
--   not change)}
-- example: lua_read{file = 'reagentlive/scripts/ue/snapshot.lua', args = {'ue:Pawn@0x1d2c3b4a5960#123', 60, {'Health', 'Ammo'}}}
-- needs: ue
local x, ticks, paths = ...
ticks = ticks or 30
local r = unreal.ref(x)

-- A value flattened to path = scalar text, so two reads compare field by field.
local function flatten(value, prefix, out, depth)
  if type(value) == 'table' and depth < 6 then
    local any = false
    for k, v in pairs(value) do
      any = true
      flatten(v, prefix == '' and tostring(k) or (prefix .. '.' .. tostring(k)), out, depth + 1)
    end
    if not any then out[prefix] = '{}' end
  elseif type(value) == 'userdata' then
    out[prefix] = tostring(ue.info(value).address)
  else
    out[prefix] = tostring(value)
  end
end
local function read()
  local value = paths and unreal.get(r, paths) or unreal.get(r)
  local out = {}
  flatten(value, '', out, 0)
  return out
end

local before = read()
local first = rl.tick()
while rl.tick() - first < ticks do rl.yield() end
local after = read()
local changed, same = {}, 0
for path, v in pairs(before) do
  if after[path] ~= v then changed[#changed + 1] = {path = path, before = v, after = after[path] or false}
  else same = same + 1 end
end
for path, v in pairs(after) do
  if before[path] == nil then changed[#changed + 1] = {path = path, before = false, after = v} end
end
table.sort(changed, function(a, b) return a.path < b.path end)
return {ticks = rl.tick() - first, changed = changed, same = same}
