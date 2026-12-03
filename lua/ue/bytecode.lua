-- bytecode.lua: a Blueprint function and its bytecode, the first half of
-- the bytecode tool (which decodes the bytes in the client, then names the
-- operands with bytecode_names.lua).
-- args: target (the function, or an object or class), name (a function on
--   it, Owner:Name picks one; nil: target is the function), decode (true:
--   add vector_size), events (true: an uber graph's other scripts)
-- returns: {fn, address, name, owner, code (bytes), vector_size?, others =
--   {{name, code}}?, events_note?}
-- example: lua_read{file = 'lua/ue/bytecode.lua', args = {'MyFunction'}} (the bytecode tool runs it)
-- needs: ue
local target, name, decode, events = ...
local fn
if name then
  local want, hit, loose = string.lower(name)
  for _, f in ipairs(unreal.functions(target)) do
    local full = f.owner .. ':' .. f.name
    if f.name == name or full == name then hit = f break end
    if not loose and (string.lower(f.name) == want or string.lower(full) == want) then loose = f end
  end
  hit = hit or loose
  if not hit then error('bytecode: no function ' .. name .. ' on ' .. unreal.describe(target).name, 0) end
  fn = hit.fn
else
  fn = unreal.ref(target)
end
local info = ue.info(fn)
local owner = info.outer and ue.info(info.outer)
local out = {fn = fn, address = info.address, name = info.name, owner = owner and owner.name or nil,
             code = rl.bin(ue.script(fn))}
if decode then
  local ok, size = pcall(function() return select(2, ue.super(unreal.struct('Vector'))) end)
  if ok then out.vector_size = size end
end
if events and owner and string.sub(info.name, 1, 16) == 'ExecuteUbergraph' then
  local ok_f, funcs = pcall(ue.funcs, info.outer)
  if ok_f then
    local others = {}
    for _, f in ipairs(funcs) do
      if f.name ~= info.name then
        local ok, code = pcall(ue.script, f.fn)
        if ok and #code > 0 then others[#others + 1] = {name = f.name, code = rl.bin(code)} end
        unreal._.breathe()
      end
    end
    out.others = others
  else
    out.events_note = 'uber graph events unavailable: ' .. tostring(funcs)
  end
end
return out
