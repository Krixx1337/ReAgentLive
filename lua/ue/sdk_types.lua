-- sdk_types.lua: named classes, structs and enums as the SDK dump's page
-- gives them (unreal._.sdk_page), the sdk_dump tool's types mode: each name
-- an exact short name, looked up as a class or struct, as an enum, or both.
-- args: names (a list), look ('type', 'enum' or 'any': type first),
--   functions (true: each class's own functions with their parameters)
-- returns: a list in the order asked, each {found = 'type', path, name,
--   package, kind, super?, size, flags, fields, functions?,
--   functions_unreadable?}, {found = 'enum', path, name, package, flags,
--   entries}, {found = false, name} or {found = false, name, error} (it
--   did not read)
-- example: lua_read{file = 'lua/ue/sdk_types.lua', args = {{'Actor', 'ENetRole'}, 'any', false}}
-- needs: ue
local names, look, functions = ...
local P = unreal._
local mods = functions and mem.modules()

-- The object's path and its package (the outermost outer's name), as sdk_page writes them.
local function where(info)
  local parts, outer, steps, package = {info.path_name or info.name}, info.outer, 0, nil
  while outer and steps < P.MaxOuterSteps do
    local up = ue.info(outer)
    package = up.path_name or up.name
    table.insert(parts, 1, package)
    outer, steps = up.outer, steps + 1
  end
  return table.concat(parts, '.'), package
end

local function as_type(name)
  local ok, r = pcall(unreal.struct, name)
  if not ok or not r then return nil end
  local info = ue.info(r)
  local up, size = ue.super(r)
  local props = P.sliced(ue.props, r)
  local fields = {}
  for k = 1, #props do
    fields[k] = P.layout_field(props[k])
    if (k & 31) == 0 then P.breathe() end
  end
  local path, package = where(info)
  local kind = string.sub(info.class_name or '', -5) == 'Class' and 'class' or 'struct'
  local row = {found = 'type', path = path, name = info.name, package = package, kind = kind,
               super = up and ue.info(up).name or nil, size = (size and size > 0) and size or 0,
               flags = info.flags, fields = fields}
  if functions and kind == 'class' then
    local okf, rows = pcall(function()
      local out = {}
      for _, f in ipairs(P.sliced(ue.funcs, r)) do
        out[#out + 1] = P.function_row(f.fn, f.name, f.flags, mods)
        P.breathe()
      end
      return out
    end)
    if okf then row.functions = rows else row.functions_unreadable = true end
  end
  return row
end

local function as_enum(name)
  local r = P.by_name(name, 'enum', function(e) return (pcall(ue.enum, e)) end)
  if not r then return nil end
  local info = ue.info(r)
  local path, package = where(info)
  return {found = 'enum', path = path, name = info.name, package = package, flags = info.flags, entries = ue.enum(r)}
end

local out = {}
P.enter(P.Margin)
P.wait_game()
for i, name in ipairs(names) do
  local ok, row = pcall(function()
    return (look ~= 'enum' and as_type(name)) or (look ~= 'type' and as_enum(name)) or nil
  end)
  if not ok then
    out[i] = {found = false, name = name, error = tostring(row)}
  else
    out[i] = row or {found = false, name = name}
  end
  P.breathe()
end
return out
