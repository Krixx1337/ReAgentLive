-- values_soft.lua: soft object pointers for the ue library (unreal.*): the
-- FSoftObjectPath layout read from the engine, the decode of an FSoftObjectPtr
-- (unreal.get shows {path, object}) and the check that its weak part names the
-- object its path does. Part of values.lua's decoder: it calls P.soft.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P

local ue, mem, rl = ue, mem, rl
local pcall, ipairs = pcall, ipairs
local sformat, sunpack, ssub, smatch = string.format, string.unpack, string.sub, string.match

-- From values.lua, which loads first.
local read, weak, utf8_of, NeedSoft = P.read, P.weak, P.utf8_of, P.NeedSoft

-- FSoftObjectPath's layout, read from its own script struct once a session:
-- the asset as a TopLevelAssetPath (PackageName, AssetName, UE 5.1 on) or one
-- FName (AssetPathName, UE 5.0), then SubPathString; nil when it cannot be
-- read (the field groups off, no such struct).
local function soft_path_layout()
  local cached = P.soft_path
  if cached ~= nil then
    if cached == false or pcall(ue.info, cached.ref) then return cached or nil end
  end
  local layout = false
  local ok, found = pcall(U.find, {name = 'SoftObjectPath', exact = true, max = 8})
  for _, hit in ipairs(ok and found or {}) do
    local okm, members = pcall(P.members, hit.ref)
    local sized, _, size = pcall(ue.super, hit.ref)
    if okm and sized and size then
      local l = {ref = hit.ref, size = size}
      for _, m in ipairs(members) do
        if m.name == 'AssetPath' and m.struct then
          for _, inner in ipairs(P.members(m.struct)) do
            if inner.name == 'PackageName' then l.package = m.offset + inner.offset end
            if inner.name == 'AssetName' then l.asset = m.offset + inner.offset end
          end
        elseif m.name == 'AssetPathName' then
          l.package = m.offset
        elseif m.name == 'SubPathString' then
          l.sub = m.offset
        end
      end
      if l.package and l.sub then
        layout = l
        break
      end
    end
  end
  P.soft_path = layout
  return layout or nil
end
-- The first lookup walks the object table, so it runs between values,
-- never inside one: before a proxy's P.atomic, or in P.one_value.
P.soft_layout = soft_path_layout

-- The layout for a decode: inside P.one_value only one already looked up
-- (NeedSoft while none was, or its struct is gone), elsewhere looked up
-- where it is met.
local function known_layout()
  if not P.deferring() then return soft_path_layout() end
  local cached = P.soft_path
  if cached == false then return nil end
  if cached == nil or not pcall(ue.info, cached.ref) then error(NeedSoft, 0) end
  return cached
end

-- FSoftObjectPtr: a weak pointer, then (after a tag on some engines) the
-- FSoftObjectPath at the end of the value. Its member offsets come from the
-- engine's own SoftObjectPath struct; without it, the 5.1 layout (40 bytes,
-- or 48 with a tag) is assumed.
function P.soft(bytes, ctx, prop)
  local function text(offset)
    local index, number = sunpack('<i4i4', bytes, offset + 1)
    local n = ue.name(index, number)
    return (n and n ~= 'None') and n or ''
  end
  local l = known_layout()
  local path_at, package, asset, sub
  if l and l.size <= #bytes - 8 then
    path_at = #bytes - l.size
    package, asset, sub = path_at + l.package, l.asset and path_at + l.asset, path_at + l.sub
  else
    path_at = #bytes == 48 and 16 or 8
    package, asset, sub = path_at, path_at + 8, path_at + 16
  end
  local path = text(package)
  local a = asset and text(asset) or ''
  if a ~= '' then path = path == '' and a or (path .. '.' .. a) end
  local subpath
  local data, count = sunpack('<i8i4', bytes, sub + 1)
  if data ~= 0 and count > 1 and count <= 1024 then
    local raw = read(ctx, data, (count - 1) * 2)
    if raw then
      subpath = utf8_of(raw)
      path = path .. ':' .. subpath
    end
  end
  if path == '' then return false end
  local index, serial = sunpack('<i4i4', bytes)
  local object = weak(index, serial)
  if not object or object.gone then return {path = path} end
  local why = P.soft_mismatch(object.ref, path, subpath, prop)
  if why then return {path = path, mismatch = why} end
  return {path = path, object = object}
end

-- Why a soft pointer's resolved object is not the one its path names (its
-- weak part is a cache: a stale or reused index can name another object),
-- or nil: the object's name is the path's last name, its outermost outer
-- the package, and its class the property's (a soft object property).
local function last_name(text)
  return smatch(text, '([^%.:]+)$') or text
end
function P.soft_mismatch(r, path, subpath, prop)
  local info = ue.info(r)
  local main = subpath and ssub(path, 1, #path - #subpath - 1) or path
  local want = last_name(subpath or main)
  local package = smatch(main, '^([^%.]+)%.') or main
  local function says(what)
    return sformat('its weak part names %s (%s), not %s: %s; find the loaded one by path (unreal.find{name = %q, '
                   .. 'exact = true}) or treat it as not loaded', info.name, info.class_name or '?', path, what, want)
  end
  if info.name ~= want then return says('another name') end
  local up, outermost = info.outer, nil
  for _ = 1, 32 do
    if not up then break end
    outermost = up
    up = ue.info(up).outer
  end
  if not subpath and outermost and ssub(package, 1, 1) == '/' then
    -- A package's name is its whole path, or its last part with path_name beside it.
    local top = ue.info(outermost)
    if top.name ~= package and top.path_name ~= package and
       not (top.path_name == nil and top.name == smatch(package, '([^/]+)$')) then
      return says('another package')
    end
  end
  if prop and prop.type == 'SoftObjectProperty' and prop.class and not U.derives(r, ue.info(prop.class).name) then
    return says('not a ' .. ue.info(prop.class).name)
  end
end
