-- snapshot.lua: an object's fields before and after some ticks, and what
-- changed between them: what a game action does to an object, read across
-- frames (the chunk spans ticks).
-- args: x (the object: a ref, its text, an address or an exact name), ticks
--   (to wait, default 30), paths (optional: the fields to compare; default
--   every field)
-- returns: {ticks, changed = {{path, before, after}} (diff.values' rows),
--   more (more fields changed than the rows hold)}
-- example: lua_read{file = 'lua/ue/snapshot.lua', args = {'ue:Pawn@0x1d2c3b4a5960#123', 60, {'Health', 'Ammo'}}}
-- needs: ue
local x, ticks, paths = ...
ticks = ticks or 30
local r = unreal.ref(x)
local function read() return paths and unreal.get(r, paths) or unreal.get(r) end

local before = read()
local first = rl.tick()
while rl.tick() - first < ticks do rl.yield() end
local changed, more = diff.values(before, read())
return {ticks = rl.tick() - first, changed = changed, more = more}
