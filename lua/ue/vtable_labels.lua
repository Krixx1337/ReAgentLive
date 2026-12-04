-- vtable_labels.lua: each class default object's virtual table in one
-- module as a label pair, the export_labels tool's `vtable` kind; a table
-- two classes share keeps the native class's name over a Blueprint's (_C).
-- args: base, size (the module's)
-- returns: {{rva, 'vtbl_Class'}}
-- example: lua_read{file = 'lua/ue/vtable_labels.lua', args = {base, size}} (export_labels runs it)
-- needs: ue
local base, size = ...
local P = unreal._
local Batch, DefaultFlag = 1024, 0x10
local cache, cached = {}, 0
local function name_of(index)
  local t = cache[index]
  if t == nil then
    if cached >= 4096 then cache, cached = {}, 0 end
    t = ue.name(index) or false
    cache[index], cached = t, cached + 1
  end
  return t or nil
end
local function is_bp(s) return string.sub(s, -2) == '_C' end
local by_rva, order = {}, {}
P.enter(P.Margin)
P.wait_game()
local first, count = 0, ue.count()
while first < count do
  local idx, _, nm, _, fl, at = ue.objects(first, Batch)
  local moved = false
  for i = 1, #idx do
    if (fl[i] & DefaultFlag) ~= 0 then
      local a = at[i]
      if moved then
        local r = ue.ref(idx[i])
        if not r or ue.info(r).address ~= a then a = nil end
      end
      if a then
        local n = name_of(nm[i])
        if n and string.sub(n, 1, 9) == 'Default__' and #n > 9 and mem.readable(a, 8) then
          local vt = mem.ptr(a)
          if vt and vt >= base and vt - base < size then
            local rva = vt - base
            local cls = string.sub(n, 10)
            local prev = by_rva[rva]
            if not prev then
              by_rva[rva] = cls
              order[#order + 1] = rva
            elseif is_bp(prev) and not is_bp(cls) then
              by_rva[rva] = cls
            end
          end
        end
      end
    end
    if (i & 63) == 0 and P.breathe() then moved = true end
  end
  first = first + Batch
  P.breathe()
end
local out = {}
for i = 1, #order do
  local rva = order[i]
  out[i] = {rva, 'vtbl_' .. by_rva[rva]}
end
return out
