-- name_find.lua: pooled names holding a text (any case), in pool order:
-- names no object carries too (gameplay tags, row names); with the host's
-- display names, the raw names whose display name holds it.
-- args: text, max (rows, default 64), exact (whole names only; a display
--   name's raw name too), cursor (where a page stopped; default 0)
-- returns: {rows = {{index, name}}, cursor (pass it back to go on; nil at the end)}
-- example: lua_read{file = 'lua/ue/name_find.lua', args = {'Attribute.', 64}}
-- needs: ue
local text, max, exact, cursor = ...
if type(text) ~= 'string' or text == '' then error('name_find: text is the text to look for', 0) end
if max ~= nil and (math.type(max) ~= 'integer' or max < 1) then error('name_find: max is a whole number of at least 1', 0) end
local P = unreal._
max, cursor = max or 64, cursor or 0
local want = text:lower()
local raw = exact and unreal.raw(text)
local shown = not exact and P.names_holding(text)
local rows = {}
P.enter(P.Margin)
P.wait_game()
while cursor do
  local idx, txt, nxt = ue.names(cursor, 4096)
  for i = 1, #txt do
    local t = txt[i]
    if (exact and (t == text or t == raw)) or (not exact and (t:lower():find(want, 1, true) or (shown and shown[t]))) then
      if #rows >= max then return {rows = rows, cursor = idx[i]} end
      rows[#rows + 1] = {index = idx[i], name = t}
    end
    if (i & 255) == 0 then P.breathe() end
  end
  cursor = nxt
  P.breathe()
end
return {rows = rows}
