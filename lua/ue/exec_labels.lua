-- exec_labels.lua: the native UFunction exec thunks in one module as label
-- pairs, the export_labels tool's `exec` kind.
-- args: base, size (the module's)
-- returns: {{rva, 'Owner::execName'}}
-- example: lua_read{file = 'lua/ue/exec_labels.lua', args = {base, size}} (export_labels runs it)
-- needs: ue
local base, size = ...
local rows = unreal.exec_entries{max = 100000}
local out, n = {}, 0
for i = 1, #rows do
  local r = rows[i]
  local a = r.exec
  if a and a >= base and a - base < size and r.owner and r.owner ~= '' and r.name and r.name ~= '' then
    n = n + 1
    out[n] = {a - base, r.owner .. '::exec' .. r.name}
  end
  if (i & 255) == 0 then unreal._.breathe() end
end
return out
