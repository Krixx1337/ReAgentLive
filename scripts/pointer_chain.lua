-- pointer_chain.lua: follows a pointer chain and reads the value at its end,
-- as a cheat table's pointer path does: base, then for each offset the
-- pointer read there plus that offset.
-- args: base (an address), offsets (a list of integers), kind (optional: the
--   value to read at the end: 'u8' ... 'u64', 'i8' ... 'i64', 'f32', 'f64',
--   'ptr', 'cstr' or 'wstr'; none reads nothing)
-- returns: {addr, value, module (where the end lies, with its rva)}, or
--   {broken = {at, addr, why}} for the hop that could not be read
-- example: lua_read{file = 'reagentlive/scripts/pointer_chain.lua', args = {'0x7ff6a1b2c3d0', {0x30, 0x2a8}, 'f32'}}
-- needs: (none)
local base, offsets, kind = ...
if type(base) == 'string' then base = tonumber(base:gsub('^0[xX]', ''), 16) end
if math.type(base) ~= 'integer' then error('pointer_chain: base is an address', 0) end
local addr, broken = native.chain(base, offsets or {})
if not addr then return {broken = broken} end
local out = {addr = addr}
local m = native.module(addr)
if m then out.module = {name = m.name, rva = m.rva} end
if kind then
  local read = mem[kind]
  if kind == 'cstr' or kind == 'wstr' then out.value = (read(addr))
  elseif type(read) ~= 'function' or kind == 'read' or kind == 'write' then error('pointer_chain: no value kind ' .. tostring(kind), 0)
  else out.value = read(addr) end
end
return out
