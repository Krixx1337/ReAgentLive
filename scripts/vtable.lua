-- vtable.lua: a native object's virtual table with each entry's module and
-- RVA, its MSVC class name and bases, and the other tables inside the object.
-- args: x (an object, or the table itself), n (entries at most, default 64)
-- returns: {class, bases, table_addr, entries = {{slot, addr, module, rva}},
--   stop, parts = {{offsets, table_addr, name}}}
-- example: lua_read{file = 'reagentlive/scripts/vtable.lua', args = {'0x1d2c3b4a5960', 16}}
-- needs: (none)
local x, n = ...
if type(x) == 'string' then x = tonumber(x:gsub('^0[xX]', ''), 16) end
local t = native.vtable(x, {n = n or 64})
if t.error then error('vtable: ' .. t.error, 0) end
local out = {table_addr = t.table_addr, entries = t.entries, stop = t.stop}
local info, why = native.rtti(x)
if info then
  out.class = info.name
  local bases = {}
  for i, b in ipairs(info.bases) do bases[i] = b.name end
  out.bases = bases
else
  out.class_error = why
end
if t.table_addr ~= x then out.parts = native.parts(x) end
return out
