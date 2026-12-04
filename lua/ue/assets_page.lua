-- assets_page.lua: objects' nonzero reflected values for the assets_export
-- tool, one page of refs; a DataTable or CurveTable says so (its rows are
-- read apart, by assets_rows.lua or curve_table.lua).
-- args: refs (a list), elements (an array's, set's or map's elements shown)
-- returns: a list in the order asked, each {values, table? ('DataTable' or
--   'CurveTable')} or {error}
-- example: lua_read{file = 'lua/ue/assets_page.lua', args = {{ref}, 256}} (assets_export runs it)
-- needs: ue
local refs, elements = ...
local out = {}
for i, r in ipairs(refs) do
  local ok, v = pcall(unreal.get, r, nil, {nonzero = true, elements = elements})
  if ok then
    local table_kind
    for _, kind in ipairs{'DataTable', 'CurveTable'} do
      if not table_kind and pcall(unreal.derives, r, kind) and unreal.derives(r, kind) then table_kind = kind end
    end
    if table_kind then v.RowMap = nil end   -- get's note on the rows, which the file holds itself
    out[i] = {values = v, table = table_kind}
  else
    out[i] = {error = tostring(v)}
  end
  unreal._.breathe()
end
return out
