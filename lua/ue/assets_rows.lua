-- assets_rows.lua: one page of a DataTable's or CurveTable's rows (unreal.rows),
-- for the assets_export tool.
-- args: r (the table), first (the first row), n (rows at most), elements
-- returns: unreal.rows' info with rows and next (the next first; nil at the end)
-- example: lua_read{file = 'lua/ue/assets_rows.lua', args = {ref, 0, 256, 256}} (assets_export runs it)
-- needs: ue
local r, first, n, elements = ...
local rows, next_first, info = unreal.rows(r, {first = first, n = n, nonzero = true, elements = elements})
info.rows, info.next = rows, next_first
return info
