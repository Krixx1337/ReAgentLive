-- fields.lua: the field search and layout rows of the ue library (unreal.*), a loop
-- over ue.objects that yields through the library's breathe.
-- unreal.field_find{text, type, class, owner, struct, max, after}: the fields
--   classes and structs declare, matching all filters: {rows {owner, name,
--   type, offset, size, class_name?, struct_name?, inner?, value?}, after
--   (pass back for the next page), owners, fields}.
-- needs: ue
if not ue then return end
local U = unreal or {}
unreal = U
local P = U._ or {}
U._ = P
local check = check
check.namespace(U, 'unreal')

local ue = ue
local type, ipairs, error, pcall = type, ipairs, error, pcall
local mtype = math.type
local slower, sfind =
  string.lower, string.find

local Batch = 1024

-- unreal.field_find{text, type, class, owner, struct, max (200), after}:
-- text: part of the field's name (any case); type: its property type
-- ('FloatProperty', or 'Float'); class: an object-like field (or an array,
-- set or map of them, or a class field's meta class) holding that class or
-- a subclass; struct: a struct field (or a container of them) of that
-- struct or one deriving from it; owner: only owners that are or derive
-- from that class or struct. Every name is matched in any case, so the
-- type, class and struct filters find fields whose names are obfuscated.
-- Rows are in table order; a page ends at max rows with after, which a
-- next call passes back to go on (the owner's slot << 16 | the fields of
-- it already passed). An owner whose fields do not read is counted in
-- unreadable; an owner whose slot holds another object after a yield is
-- left out.
local function type_name(text)
  local want = slower(text)
  if not sfind(want, 'property$') then want = want .. 'property' end
  return want
end

-- A compact field row: the names of what it holds, not refs.
local function field_row(p, owner)
  P.prop_names(p)
  local row = {owner = owner, name = p.name, type = p.type, offset = p.offset, size = p.size,
               class_name = p.class_name, struct_name = p.struct_name}
  if p.meta_class then row.meta_class_name = ue.info(p.meta_class).name end
  for _, key in ipairs{'inner', 'value'} do
    local q = p[key]
    if q then
      local part = {type = q.type, size = q.size, class_name = q.class_name, struct_name = q.struct_name}
      if q.meta_class then part.meta_class_name = ue.info(q.meta_class).name end
      row[key] = part
    end
  end
  return row
end

local FieldFindOptions = {'text', 'type', 'class', 'owner', 'struct', 'max', 'after'}
function U.field_find(args)
  args = args or {}
  if type(args) ~= 'table' then error('unreal.field_find: give {text, type, class, owner, struct, max, after}', 2) end
  check.options(args, FieldFindOptions, 'unreal.field_find')
  for _, key in ipairs{'text', 'type', 'class', 'owner', 'struct'} do
    if args[key] ~= nil and type(args[key]) ~= 'string' then error('unreal.field_find: ' .. key .. ' is a name (text)', 2) end
  end
  local text, max, after = args.text, args.max or 200, args.after or 0
  local kind = args.type and type_name(args.type)
  local cls, owner, struct = args.class and slower(args.class), args.owner and slower(args.owner),
                             args.struct and slower(args.struct)
  if mtype(max) ~= 'integer' or max < 1 then error('unreal.field_find: max is a whole number of at least 1', 2) end
  if mtype(after) ~= 'integer' or after < 0 then error('unreal.field_find: after is the cursor a page gave', 2) end
  text = text ~= '' and text and slower(text) or nil
  local from, skip = after >> 16, after & 0xFFFF
  -- Per call caches, by slot: classes of classes and structs, owners, held classes, held structs.
  local classes, scripts, owners, held, structs, state = {}, {}, {}, {}, {}, {}
  local function holds(q, key)
    local r = q[key]
    return r and P.class_matches(ue.info(r).index, cls, held, state)
  end
  local function holds_class(q)
    return q and (holds(q, 'class') or holds(q, 'meta_class'))
  end
  local function holds_struct(q)
    return q and q.type == 'StructProperty' and q.struct and P.class_matches(ue.info(q.struct).index, struct, structs, state)
  end
  local function fits(p)
    if text and not sfind(slower(p.name), text, 1, true) then return false end
    if kind and slower(p.type) ~= kind then return false end
    if cls and not (holds_class(p) or holds_class(p.inner) or holds_class(p.value)) then return false end
    if struct and not (holds_struct(p) or holds_struct(p.inner) or holds_struct(p.value)) then return false end
    return true
  end
  local rows, walked, fields, unreadable = {}, 0, 0, 0
  local function page(next_after)
    return {rows = rows, after = next_after, owners = walked, fields = fields,
            unreadable = unreadable > 0 and unreadable or nil, note = state.note}
  end
  P.enter(P.Margin)
  P.wait_game()
  local first, count = from, ue.count()
  while first < count do
    local idx, cl, _, _, _, at = ue.objects(first, Batch)
    for i = 1, #idx do
      local slot, c = idx[i], cl[i]
      local cold = c >= 0 and classes[c] == nil   -- a class new to this call walks its parents (twice)
      if c >= 0 and (P.class_matches(c, 'class', classes, state) or P.class_matches(c, 'scriptstruct', scripts, state))
         and (not owner or P.class_matches(slot, owner, owners, state)) then
        -- The slot must still hold the object the batch saw: a yield lets the game free and reuse it.
        local r = ue.ref(slot)
        local info = r and ue.info(r)
        if info and info.address == at[i] then
          local ok, props = pcall(ue.props, r)
          if ok then
            walked = walked + 1
            for k = (slot == from and skip or 0) + 1, #props do
              local p = props[k]
              fields = fields + 1
              if fits(p) then
                if #rows >= max then return page(slot << 16 | (k - 1)) end
                rows[#rows + 1] = field_row(p, info.name)
              end
              if (k & 31) == 0 then P.breathe() end
            end
          else
            unreadable = unreadable + 1
          end
        end
        P.breathe()
      end
      if cold or (i & 63) == 0 then P.breathe() end
    end
    first = first + Batch
    P.breathe()
  end
  return page(nil)
end

-- P.layout_field(p): a ue.props descriptor as the layout rows take it
-- (export_layout, the SDK dump): {name, type, offset, size, dim, flags,
-- mask?, struct?, enum?, class? (the meta class when there is one),
-- meta_class?, underlying? (an enum property's integer type), inner?,
-- value? ({type, size, struct?, enum?, class?}), stride?, value_offset?},
-- the types it names by short name.
local function layout_part(q)
  local out = {type = q.type, size = q.elem_size or q.size or 0}
  if q.struct then out.struct = ue.info(q.struct).name end
  if q.enum then out.enum = ue.info(q.enum).name end
  local c = q.meta_class or q.class
  if c then out.class = ue.info(c).name end
  return out
end
function P.layout_field(p)
  local f = {name = p.name, type = p.type, offset = p.offset, size = p.size, dim = p.dim, flags = p.flags}
  if p.mask ~= nil then f.mask = p.mask end
  if p.struct then f.struct = ue.info(p.struct).name end
  if p.enum then f.enum = ue.info(p.enum).name end
  local c = p.meta_class or p.class
  if c then f.class = ue.info(c).name end
  if p.meta_class then f.meta_class = f.class end
  if p.type == 'EnumProperty' then
    if p.inner then f.underlying = p.inner.type end
  else
    if p.inner then f.inner = layout_part(p.inner) end
    if p.value then f.value = layout_part(p.value) end
  end
  if p.stride then
    f.stride = p.stride
    if p.value_offset ~= nil then f.value_offset = p.value_offset end
  end
  return f
end
