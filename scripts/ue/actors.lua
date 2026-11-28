-- actors.lua: the live instances of a class (actors or any objects) with the
-- fields asked, zero values left out, optionally only rows whose fields
-- equal the values given.
-- args: class (a class name; its subclasses count), fields (a list of paths
--   such as 'Health' or 'RootComponent.RelativeLocation'), match (optional:
--   {path = value} every row must equal), max (rows, default 50)
-- returns: {rows = {{ref, name, <path> = value}}, more, note}
-- example: lua_read{file = 'reagentlive/scripts/ue/actors.lua', args = {'Pawn', {'Health', 'Controller'}, nil, 20}}
-- needs: ue
local class, fields, match, max = ...
if type(class) ~= 'string' then error('actors: class is a class name', 0) end
local where
if type(match) == 'table' then
  where = function(row)
    for k, v in pairs(match) do if row[k] ~= v then return false end end
    return true
  end
  local seen = {}
  for _, f in ipairs(fields or {}) do seen[f] = true end
  fields = fields or {}
  for k in pairs(match) do if not seen[k] then fields[#fields + 1] = k end end
end
local rows, more, note = unreal.each{class = class, fields = fields or {}, max = max or 50, where = where}
return {rows = shape.nonzero(rows), more = more or nil, note = note}
