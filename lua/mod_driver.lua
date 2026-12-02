-- mod_driver.lua: the tick-mod loop mod_start runs in a mod's own session,
-- after on_start() ran in a call of its own: on_tick() once a tick while
-- this call's fair share of the tick (rl.budget_us) is at least min_us and
-- at least the last on_tick's cost, else the tick is skipped, so a costly
-- mod gives way while other calls wait; it returns when the lap ends and
-- the client runs it again, or at once when on_tick() returns 'not_ready'.
-- It notes the lap's counts on the board once a second (rl.note). The
-- client sends it with a short deadline_us (a tick's limit, fresh on each
-- tick), so a longer on_tick is killed.
-- args: min_us (the least budget_us a tick needs), lap_us (the lap's length)
-- returns: {ticks (on_tick ran), skipped, not_ready = on_tick's reason or true, when it said so}
-- example: lua_write{session = 'm', file = 'lua/mod_driver.lua', args = {500, 1000000}, deadline_us = 2000} (mod_start does this)
-- needs: on_tick() (and optional on_start(), on_stop()) defined in the session by the mod
local min_us, lap_us = ...
if type(on_tick) ~= 'function' then error('mod: the mod defines no on_tick()', 0) end
local ticks, skipped, cost, stop, note_at = 0, 0, 0, rl.time_us() + lap_us, 0
while true do
  if rl.budget_us() < math.max(min_us, cost) then
    skipped = skipped + 1
  else
    local tick, began = rl.tick(), rl.time_us()
    local said, why = on_tick()
    if rl.tick() == tick then cost = rl.time_us() - began end   -- one that yielded keeps the last cost
    ticks = ticks + 1
    if said == 'not_ready' then
      return {ticks = ticks, skipped = skipped, not_ready = why ~= nil and tostring(why) or true}
    end
  end
  local now = rl.time_us()
  if now >= note_at then
    rl.note(('ticks=%d skipped=%d'):format(ticks, skipped))
    note_at = now + 1000000
  end
  if now >= stop then return {ticks = ticks, skipped = skipped} end
  rl.yield()
end
