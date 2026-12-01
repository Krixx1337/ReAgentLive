-- mod_driver.lua: the tick-mod loop mod_start runs in a mod's own session:
-- on_start() once when asked, then on_tick() once a tick while this call's
-- fair share of the tick (rl.budget_us) is at least min_us, else the tick
-- is skipped; it returns when the lap ends and the client runs it again.
-- args: start (run on_start first), min_us (the least budget_us a tick
--   needs), lap_us (the lap's length)
-- returns: {ticks (on_tick ran), skipped}
-- example: lua_write{session = 'm', file = 'lua/mod_driver.lua', args = {true, 500, 1000000}} (mod_start does this)
-- needs: on_tick() (and optional on_start(), on_stop()) defined in the session by the mod
local start, min_us, lap_us = ...
if type(on_tick) ~= 'function' then error('mod: the mod defines no on_tick()', 0) end
if start and on_start ~= nil then
  on_start()
  rl.yield()   -- on_tick starts on a fresh tick
end
local ticks, skipped, stop = 0, 0, rl.time_us() + lap_us
while true do
  if rl.budget_us() < min_us then
    skipped = skipped + 1
  else
    on_tick()
    ticks = ticks + 1
  end
  if rl.time_us() >= stop then return {ticks = ticks, skipped = skipped} end
  rl.yield()
end
