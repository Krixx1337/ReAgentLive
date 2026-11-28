-- selftest.lua: one read-only check per op group, so a host's build proves
-- what its agent can do: core reads, the game-free library, and with the ue
-- module its reads, scans, calls and text. Nothing is written; the engine
-- calls are a pure one (KismetMathLibrary.Add_IntInt) and one text
-- conversion of the first live text field found.
-- args: none
-- returns: {<group> = {ok = true, ...} or {ok = false, error}} for groups core,
--   library, and with ue: ue_reads, ue_scans, ue_calls, ue_text
-- example: lua_read{file = 'reagentlive/scripts/selftest.lua'}
-- needs: (none; the ue groups need ue)
local out = {}

local function check(group, fn)
  local ok, value = pcall(fn)
  if ok then
    value = value or {}
    value.ok = true
    out[group] = value
  else
    out[group] = {ok = false, error = tostring(value)}
  end
end

check('core', function()
  local m = mem.modules()[1]
  local e = mem.u32(m.base + 0x3c)
  if mem.u32(m.base + e) ~= 0x4550 then error('the image has no PE header') end
  local sections = mem.sections(m.base).sections
  if #sections == 0 or not mem.readable(m.base, 64) then error('the image reads no sections') end
  return {module = m.name, sections = #sections}
end)

check('library', function()
  local rows = shape.where({{a = 1}, {a = 2}}, {a = 2})
  if #rows ~= 1 or not shape.limit({1, 2, 3}, 2)[2] then error('shape helpers disagree') end
  local m = native.module(mem.modules()[1].base + 0x1000)
  if not m then error('native.module finds no module at the image') end
  return {native = m.name}
end)

if ue then
  check('ue_reads', function()
    local hits = unreal.find{name = 'Object', exact = true}
    if #hits ~= 1 then error('unreal.find found ' .. #hits .. ' objects named Object') end
    local d = unreal.describe(hits[1].ref)
    local fields = #unreal.fields('Actor')
    unreal.get('Default__Object')
    return {count = ue.count(), object = d.path, actor_fields = fields}
  end)
  check('ue_scans', function()
    local rows = unreal.census{max = 3}
    local names = unreal.name_find('Object', {max = 3})
    if #rows == 0 or #names == 0 then error('census or name_find found nothing') end
    return {top_class = rows[1].class, top_count = rows[1].count, names = #names}
  end)
  check('ue_calls', function()
    local r = unreal.call_pure('Default__KismetMathLibrary', 'Add_IntInt', {2, 3})
    if r.ReturnValue ~= 5 then error('Add_IntInt(2, 3) returned ' .. tostring(r.ReturnValue)) end
    return {add = r.ReturnValue}
  end)
  check('ue_text', function()
    -- The FText layout is the converter's own InText size (24 bytes before UE 5.4, 16 from 5.4).
    local size
    for _, f in ipairs(unreal.functions('KismetTextLibrary')) do
      if f.name == 'Conv_TextToString' then
        for _, p in ipairs(ue.params(f.fn).params) do
          if p.type == 'TextProperty' then size = p.size end
        end
      end
    end
    if not size then error('KismetTextLibrary.Conv_TextToString has no FText parameter') end
    -- An actual conversion: the first live object whose class has its own TextProperty.
    local scanned = 0
    for _, c in ipairs(unreal.find{class = 'Class', max = 4000}) do
      scanned = scanned + 1
      local ok, props = pcall(ue.props, c.ref)
      for _, p in ipairs(ok and props or {}) do
        if p.type == 'TextProperty' then
          local hit = unreal.find{class = c.name, live = true, max = 1}[1]
          if hit then
            local text = ue.text(hit.ref, p.offset)
            return {text_bytes = size, converted = text, from = hit.name .. '.' .. p.name}
          end
          break
        end
      end
      if scanned % 32 == 0 and rl.budget_us() < 1500 then rl.yield() end
    end
    -- None found: the converter was found and its layout read, nothing converted.
    return {text_bytes = size, converted = false, note = 'no live object with a text field found: only the converter was checked'}
  end)
end
return out
