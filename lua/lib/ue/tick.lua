-- tick.lua: the Draw game-thread tick for the ue library (unreal.*): the
-- draw module's find and arm, waited on until they leave 'waiting'.
-- unreal.draw_find{wait_ms}: checks the viewport's Draw entry without
--   writing (draw.find) and returns draw.state() once the check ended or
--   wait_ms (2000) passed;
-- unreal.draw_arm{force, wait_ms}: arms the Draw tick (draw.arm: one
--   vtable pointer in a private table copy; lua_write, and only as the host
--   notes allow, else ask the user first; force = true overrides a failed
--   entry check, only when the user says so) and returns draw.state() as
--   draw_find does. draw.state() reads and draw.off() restores directly.
-- Example: return unreal.draw_arm()   (lua_write)
-- needs: ue, draw
if not ue or not draw then return end
local U = unreal or {}
unreal = U
local check = check
check.namespace(U, 'unreal')

local draw, rl = draw, rl

local function wait(s, opts)
  local stop = rl.time_us() + (opts and opts.wait_ms or 2000) * 1000
  while s.mode == 'waiting' and rl.time_us() < stop do
    rl.yield()
    s = draw.state()
  end
  return s
end

function U.draw_find(opts)
  check.options(opts, {'wait_ms:index'}, 'unreal.draw_find')
  return wait(draw.find(), opts)
end

function U.draw_arm(opts)
  check.options(opts, {'force:boolean', 'wait_ms:index'}, 'unreal.draw_arm')
  return wait(opts and opts.force and draw.arm{force = true} or draw.arm(), opts)
end
