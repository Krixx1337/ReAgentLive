-- shape.lua: shaping a value inside the chunk, so what was not asked never
-- crosses the wire (game-free; any host). Each returns a new table and
-- leaves its argument alone.
-- shape.fields(x, names): x with only the keys named (a list, or text
--   'A,B'); a list of tables: each row so;
-- shape.nonzero(x): x without its zero, false, empty-text and empty-table
--   values, at every depth (a list keeps its positions: only maps drop);
-- shape.elements(x, n): every list inside x past n entries as {count,
--   rows (the first n), truncated = true}, as the Unreal decoder cuts arrays;
-- shape.limit(list, n): the first n entries, and true when there were more;
-- shape.where(list, test): the entries test passes: a function of the entry,
--   or a table of key = value pairs that must all be equal;
-- shape.is_list(t): whether table t is a list (keys 1..#t and nothing else;
--   an empty table is one).
-- Example: return shape.limit(shape.where(rows, {class = 'Pawn'}), 20)
-- needs: (none)
local S = shape or {}
shape = S
local check = check
check.namespace(S, 'shape')

local type, pairs, ipairs, next, error, tostring = type, pairs, ipairs, next, error, tostring
local mtype, sgmatch = math.type, string.gmatch

local MaxDepth = 32

function S.is_list(t)
  if type(t) ~= 'table' then return false end
  local n = #t
  if n == 0 then return next(t) == nil end
  local count = 0
  for k in pairs(t) do
    if mtype(k) ~= 'integer' or k < 1 or k > n then return false end
    count = count + 1
  end
  return count == n
end
local is_list = S.is_list

local function name_set(names)
  local set = {}
  if type(names) == 'string' then
    for name in sgmatch(names, '[^,%s]+') do set[name] = true end
  elseif type(names) == 'table' then
    for _, name in ipairs(names) do set[name] = true end
  else
    error('shape.fields: names is a list or text such as "A,B"', 3)
  end
  return set
end

function S.fields(x, names)
  if type(x) ~= 'table' then error('shape.fields: x is a table or a list of tables', 2) end
  local set = name_set(names)
  local function pick(row)
    if type(row) ~= 'table' then return row end
    local out = {}
    for k in pairs(set) do out[k] = row[k] end
    return out
  end
  if #x > 0 and is_list(x) then
    local out = {}
    for i, row in ipairs(x) do out[i] = pick(row) end
    return out
  end
  return pick(x)
end

local function zero(v)
  return v == 0 or v == false or v == '' or (type(v) == 'table' and next(v) == nil)
end

local function nonzero(v, depth)
  if type(v) ~= 'table' then return v end
  if depth >= MaxDepth then return v end
  local out = {}
  if is_list(v) then
    for i, item in ipairs(v) do out[i] = nonzero(item, depth + 1) end
    return out
  end
  for k, item in pairs(v) do
    local kept = nonzero(item, depth + 1)
    if not zero(kept) then out[k] = kept end
  end
  return out
end
function S.nonzero(x) return nonzero(x, 0) end

local function elements(v, n, depth)
  if type(v) ~= 'table' or depth >= MaxDepth then return v end
  local out = {}
  if #v > 0 and is_list(v) then
    local count = #v
    for i = 1, count < n and count or n do out[i] = elements(v[i], n, depth + 1) end
    if count > n then return {count = count, rows = out, truncated = true} end
    return out
  end
  for k, item in pairs(v) do out[k] = elements(item, n, depth + 1) end
  return out
end
function S.elements(x, n)
  if mtype(n) ~= 'integer' or n < 0 then error('shape.elements: n is an integer of 0 or more', 2) end
  return elements(x, n, 0)
end

function S.limit(list, n)
  if type(list) ~= 'table' then error('shape.limit: list is a table', 2) end
  if mtype(n) ~= 'integer' or n < 0 then error('shape.limit: n is an integer of 0 or more', 2) end
  local out = {}
  for i = 1, n do
    if list[i] == nil then return out, false end
    out[i] = list[i]
  end
  return out, list[n + 1] ~= nil
end

function S.where(list, test)
  if type(list) ~= 'table' then error('shape.where: list is a table', 2) end
  local pass = test
  if type(test) == 'table' then
    pass = function(row)
      if type(row) ~= 'table' then return false end
      for k, want in pairs(test) do
        if row[k] ~= want then return false end
      end
      return true
    end
  elseif type(test) ~= 'function' then
    error('shape.where: test is a function or a table of key = value pairs, not ' .. tostring(test), 2)
  end
  local out = {}
  for _, row in ipairs(list) do
    if pass(row) then out[#out + 1] = row end
  end
  return out
end
