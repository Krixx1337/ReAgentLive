-- check.lua: argument checks with "did you mean" for the library and
-- scripts (game-free; any host).
-- check.options(opts, allowed, where [, level]): raises when the options
--   table opts has a text key the list allowed lacks, naming the closest
--   ones and every allowed key; returns opts;
-- check.near(name, names [, n]): up to n (3) of the texts in names closest
--   to name (edit distance, any case; a text holding name counts), best
--   first; looks at most 4096 and stops early when the tick's budget runs
--   low, so it never yields;
-- check.hint(name, names): '; did you mean A or B?' from check.near, or '';
-- check.namespace(t, name): reading a missing key of the library table t
--   raises with the closest names; test an optional member with rawget.
-- Example: check.options(opts, {'max', 'cursor'}, 'my.scan')
-- needs: (none)
local C = type(check) == 'table' and check or {}
check = C

local rl = rl
local type, pairs, ipairs, error, tostring, setmetatable, getmetatable =
  type, pairs, ipairs, error, tostring, setmetatable, getmetatable
local sbyte, slower, sfind, ssub = string.byte, string.lower, string.find, string.sub
local tconcat, tsort = table.concat, table.sort

local MaxNames = 4096   -- candidates looked at, at most
local Step = 64         -- candidates between budget checks
local LowBudget = 500   -- us: below it the search stops with what it has

-- The most edits a suggestion may need: more for longer names.
local function reach(n)
  if n <= 3 then return 1 end
  if n <= 6 then return 2 end
  return 3
end

-- The optimal string alignment distance of a and b (a swap of neighbours is
-- one edit), or k + 1 once it must exceed k. Rows are reused across calls.
local r0, r1, r2 = {}, {}, {}
local function distance(a, b, k)
  local la, lb = #a, #b
  local two, one, row = r0, r1, r2
  for j = 0, lb do one[j] = j end
  for i = 1, la do
    row[0] = i
    local ai, ap = sbyte(a, i), i > 1 and sbyte(a, i - 1)
    local best = i
    for j = 1, lb do
      local bj = sbyte(b, j)
      local v = one[j - 1] + (ai == bj and 0 or 1)
      local x = one[j] + 1
      if x < v then v = x end
      x = row[j - 1] + 1
      if x < v then v = x end
      if ap and j > 1 and ai == sbyte(b, j - 1) and ap == bj then
        x = two[j - 2] + 1
        if x < v then v = x end
      end
      row[j] = v
      if v < best then best = v end
    end
    if best > k then return k + 1 end
    two, one, row = one, row, two
  end
  return one[lb]
end

function C.near(name, names, n)
  n = n or 3
  if type(name) ~= 'string' or name == '' or type(names) ~= 'table' then return {} end
  local want = slower(name)
  local k, lw = reach(#want), #want
  local hits = {}
  for i, text in ipairs(names) do
    if i > MaxNames then break end
    if (i % Step) == 0 and rl and rl.budget_us() < LowBudget then break end
    if type(text) == 'string' and text ~= name then
      local lower = slower(text)
      local gap = #lower - lw
      if gap < 0 then gap = -gap end
      local score
      if gap <= k then
        local d = distance(want, lower, k)
        if d <= k then score = d end
      end
      if not score and lw >= 4 and sfind(lower, want, 1, true) then score = k end
      if score then hits[#hits + 1] = {text = text, score = score, gap = gap, at = i} end
    end
  end
  tsort(hits, function(a, b)
    if a.score ~= b.score then return a.score < b.score end
    if a.gap ~= b.gap then return a.gap < b.gap end
    return a.at < b.at
  end)
  local out, seen = {}, {}
  for _, h in ipairs(hits) do
    if #out >= n then break end
    if not seen[h.text] then
      seen[h.text] = true
      out[#out + 1] = h.text
    end
  end
  return out
end

-- 'A', 'A or B', 'A, B or C'.
local function either(list)
  if #list == 1 then return list[1] end
  return tconcat(list, ', ', 1, #list - 1) .. ' or ' .. list[#list]
end

function C.hint(name, names)
  local list = C.near(name, names)
  if #list == 0 then return '' end
  return '; did you mean ' .. either(list) .. '?'
end

-- The allowed lists as sets, built on first use.
local sets = setmetatable({}, {__mode = 'k'})

function C.options(opts, allowed, where, level)
  if type(opts) ~= 'table' then return opts end
  local set = sets[allowed]
  if not set then
    set = {}
    for _, key in ipairs(allowed) do set[key] = true end
    sets[allowed] = set
  end
  for key in pairs(opts) do
    if type(key) == 'string' and not set[key] then
      error(where .. ': no option ' .. key .. C.hint(key, allowed) .. ' (options: ' .. tconcat(allowed, ', ') .. ')',
            level or 3)
    end
  end
  return opts
end

-- The public names of a library table, sorted.
local function members(t)
  local out = {}
  for key in pairs(t) do
    if type(key) == 'string' and ssub(key, 1, 1) ~= '_' then out[#out + 1] = key end
  end
  tsort(out)
  return out
end

function C.namespace(t, name)
  local meta = getmetatable(t)
  if meta and meta.__library == name then return t end
  setmetatable(t, {__library = name, __index = function(self, key)
    if type(key) ~= 'string' then return nil end
    local list = members(self)
    local hint = C.hint(key, list)
    if hint == '' then hint = "; describe('" .. name .. "') lists them" end
    error(name .. ' has no ' .. tostring(key) .. hint, 2)
  end})
  return t
end
