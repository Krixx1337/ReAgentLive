-- assets_list.lua: the live objects of one class (and its subclasses; no
-- default objects or archetypes) for the assets_export tool, or why it
-- has none.
-- args: class (a class name or path name), match (only names holding it;
--   nil: all), max (rows at most)
-- returns: {rows = {{ref, name, class, path}}, more, why?}
-- example: lua_read{file = 'lua/ue/assets_list.lua', args = {'DataTable', nil, 100}} (assets_export runs it)
-- needs: ue
local class, match, max = ...
local rows, more = unreal.find{class = class, name = match, live = true, max = max}
local out = {}
for i, row in ipairs(rows) do
  local info = ue.info(row.ref)
  out[i] = {ref = row.ref, name = row.name, class = row.class, path = unreal._.path(info)}
  if i % 32 == 0 then unreal._.breathe() end
end
local why
if #out == 0 then
  local ok, t = pcall(unreal.struct, class)
  if not ok then
    why = 'no class or struct named ' .. class .. ' is loaded'
  elseif ue.info(t).class_name ~= 'Class' and not string.find(ue.info(t).class_name, 'Class$') then
    why = class .. ' is a ' .. ue.info(t).class_name .. ', not an object class: its values live inside the '
          .. 'objects holding it (export those, or get the field)'
  elseif match then
    why = 'no live object of ' .. class .. ' has a name holding ' .. match
  else
    local defaults = unreal.find{class = class, live = false, max = 1}
    if #defaults > 0 then
      why = 'only default objects (' .. defaults[1].name .. ') and archetypes of ' .. class .. ' exist, and they '
            .. 'are left out: get reads one; or the objects are not loaded now'
    else
      why = 'no object of ' .. class .. ' is loaded now'
    end
  end
end
return {rows = out, more = more == true, why = why}
